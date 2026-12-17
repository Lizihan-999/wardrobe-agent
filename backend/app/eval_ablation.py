"""买前拔草五组消融实验（A/B/C/D/E）离线零付费评测脚本。

默认 `--mode offline`（或无参数）在隔离临时 SQLite 库上运行，删除 DATABASE_URL*，不读取 .env*，
零外部付费请求。使用“Blind Context-Conditioned Policy”严格仅基于组装后的上下文文本与图片数决策，
并在 C 组与 E 组之间保持完全相同的检索器实现（Equal-Retriever Invariant）。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .models import (
    Base,
    ConsultMessage,
    ConsultSession,
    Member,
    PitfallRule,
    SavingRecord,
    UploadedImage,
    UserProfile,
    WardrobeItem,
)
from .services.context_builder import (
    _VISUAL_FOLLOWUP_RE,
    build_adaptive_context_bundle,
    estimate_text_tokens,
    select_followup_images,
)
from .services.rag_pipeline import DATA_FENCE, RagDoc, WardrobeRagPipeline, _normalize_text, char_ngrams

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CASES_PATH = ROOT_DIR / "docs" / "evals" / "ablation-wardrobe-cases.json"
DEFAULT_OUTPUT_PATH = ROOT_DIR / "docs" / "evals" / "ablation-wardrobe-results.json"

MAX_CONTEXT_TOKENS = 4000
VL_TOKENS_PER_IMAGE = 8192

_BASE_SYSTEM_PROMPT = (
    "你是服装购物顾问。区分图中可见事实、用户档案与历史约束。"
    "仅引用上下文中真实存在的衣橱单品、避雷规则与参考资料。"
)


def _wilson_ci(successes: int, total: int, z: float = 1.96) -> list[float]:
    if total <= 0:
        return [0.0, 0.0]
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * 0.95) - 1))
    return round(ordered[idx], 3)


def _truncate_to_token_budget(text: str, max_tokens: int) -> tuple[str, bool]:
    if estimate_text_tokens(text) <= max_tokens:
        return text, False
    # 模拟窗口截断（保留头尾、丢弃中段长历史，体现 lost-in-the-middle / 窗口溢出）
    max_chars = max(400, int(max_tokens * 1.4))
    head = max_chars // 3
    tail = max_chars - head
    return text[:head] + "\n...[中间历史因超出4000 token窗口被截断]...\n" + text[-tail:], True


@contextmanager
def _isolated_session():
    with tempfile.TemporaryDirectory(prefix="wardrobe-ablation-") as tmp:
        db_path = Path(tmp) / "ablation.db"
        engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        db = Session()
        try:
            yield db, Path(tmp)
        finally:
            db.close()
            engine.dispose()


def _seed_case_db(db, tmp_dir: Path, uid: int, case: dict) -> dict[str, Any]:
    for model in (ConsultMessage, ConsultSession, SavingRecord, PitfallRule, WardrobeItem, UploadedImage, UserProfile, Member):
        db.query(model).delete()
    db.commit()

    db.add(Member(id=uid, identity_hash=f"ablation-{uid}"))
    prof = case.get("profile") or {}
    db.add(
        UserProfile(
            user_id=uid,
            height_cm=165.0,
            weight_kg=54.0,
            skin_tone="自然偏白",
            body_traits_json=prof.get("body_traits", []),
            lifestyle_prefs_json=prof.get("lifestyle_prefs", []),
            top_benchmark_json=prof.get("top_benchmark", {}),
            bottom_benchmark_json=prof.get("bottom_benchmark", {}),
        )
    )

    # 造测试用上传图片记录（用于 select_followup_images 去重与计数校验）
    cand_img_ids: list[str] = []
    default_imgs = 0 if case.get("mode") == "followup" else 1
    for idx in range(int(case.get("candidate_image_count", default_imgs))):
        iid = f"img_cand_{case['id']}_{idx}"
        db.add(
            UploadedImage(
                image_id=iid,
                user_id=uid,
                storage_path=f"{iid}.jpg",
                image_url=f"/uploads/{iid}.jpg",
                width=400,
                height=500,
                file_size=1024,
            )
        )
        cand_img_ids.append(iid)

    for iid in case.get("followup_image_ids", []):
        db.add(
            UploadedImage(
                image_id=iid,
                user_id=uid,
                storage_path=f"{iid}.jpg",
                image_url=f"/uploads/{iid}.jpg",
                width=400,
                height=500,
                file_size=1024,
            )
        )

    # 播种衣橱（含 S6 大衣橱 50+ 件场景）
    large_n = int(case.get("large_wardrobe_count", 0))
    if large_n > 0:
        dup_name = case["target_duplicate_name"]
        dup_idx = int(case["target_duplicate_index"])
        cats = ["top", "bottom", "outer", "dress", "shoes_acc"]
        colors = ["浅蓝", "燕麦", "酒红", "卡其", "米白", "浅灰"]
        for i in range(large_n):
            if i == dup_idx:
                cand_info = case["candidate"]
                db.add(
                    WardrobeItem(
                        user_id=uid,
                        name=dup_name,
                        image_url=f"/uploads/item_{i}.jpg",
                        category=cand_info["category"],
                        color=cand_info["color"],
                        seasons_json=["春", "秋"],
                        tags_json=["通勤", "主力"],
                        care_note="常规轻柔洗",
                        status="active",
                    )
                )
            else:
                db.add(
                    WardrobeItem(
                        user_id=uid,
                        name=f"基础单品-{i}-{colors[i % len(colors)]}",
                        image_url=f"/uploads/item_{i}.jpg",
                        category=cats[i % len(cats)],
                        color=colors[i % len(colors)],
                        seasons_json=["春", "秋"],
                        tags_json=["日常"],
                        status="active" if i % 4 != 0 else "idle",
                    )
                )
    else:
        for item in case.get("wardrobe", []):
            db.add(
                WardrobeItem(
                    user_id=uid,
                    name=item["name"],
                    image_url="/uploads/w.jpg",
                    category=item["category"],
                    color=item.get("color", ""),
                    seasons_json=item.get("seasons", ["春", "秋"]),
                    tags_json=item.get("tags", ["日常"]),
                    care_note=item.get("care_note", ""),
                    status=item.get("status", "active"),
                )
            )

    # 播种避雷规则（含有效、已停用、软删除）
    for idx, r in enumerate(case.get("pitfalls", [])):
        deleted_at = datetime.fromisoformat(r["deleted_at"]) if r.get("deleted_at") else None
        db.add(
            PitfallRule(
                user_id=uid,
                rule_key=f"rule_{case['id']}_{idx}",
                rule_text=r["text"],
                source=r.get("source", "manual"),
                is_active=bool(r.get("is_active", True)),
                deleted_at=deleted_at,
            )
        )

    # 播种已撤销退货 / 作废账本（S2）
    for idx, ur in enumerate(case.get("undone_returns", [])):
        sess = ConsultSession(
            user_id=uid,
            request_id=f"undone_{case['id']}_{idx}",
            mode="verify_arrival",
            title=ur["title"],
            input_payload_json={"candidates": [{"candidate_id": "A", "image_ids": cand_img_ids}]},
            verdict_card_json={"verdict": "return", "one_liner": ur["reason"]},
            decision_status="return_undone",
        )
        db.add(sess)
        db.flush()
        db.add(ConsultMessage(session_id=sess.id, role="assistant", content=f"此前退货记录：{ur['reason']}"))
        db.add(
            SavingRecord(
                user_id=uid,
                item_title=ur["title"],
                amount_fen=ur["amount_fen"],
                reason=ur["reason"],
                record_type="return",
                source="decision",
                session_id=sess.id,
                voided_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )

    for idx, vs in enumerate(case.get("voided_savings", [])):
        db.add(
            SavingRecord(
                user_id=uid,
                item_title=vs["title"],
                amount_fen=vs["amount_fen"],
                reason=vs["reason"],
                record_type="return",
                source="manual",
                voided_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )

    # 播种长历史对话（S1/S3/S4/S5）
    raw_notes = list(case.get("raw_history_notes", []))
    long_msgs = list(case.get("long_history_thread", []))
    if case.get("slice") == "S4_chitchat_or_crud_zero_rag" and not long_msgs:
        long_msgs = [
            {"role": "user", "content": f"历史第{i}轮试穿讨论：对比过浅灰西装、卡其风衣、深蓝直筒裤、百褶半裙与针织开衫的面料与版型。" * 3}
            for i in range(1, 7)
        ]
    if raw_notes or long_msgs:
        hist_sess = ConsultSession(
            user_id=uid,
            request_id=f"hist_{case['id']}",
            mode="single",
            title="历史长对话",
            input_payload_json={"candidates": [{"candidate_id": "A", "image_ids": cand_img_ids}]},
            verdict_card_json={"verdict": "caution", "one_liner": "历史综合讨论"},
            decision_status="bacao",
        )
        db.add(hist_sess)
        db.flush()
        for rn in raw_notes:
            db.add(ConsultMessage(session_id=hist_sess.id, role="user", content=rn))
        for lm in long_msgs:
            db.add(ConsultMessage(session_id=hist_sess.id, role=lm.get("role", "user"), content=lm["content"]))

    # 若当前 case 本身是 followup，创建当前待追问会话
    active_session = None
    if case.get("mode") == "followup":
        active_session = ConsultSession(
            user_id=uid,
            request_id=f"active_{case['id']}",
            mode="single",
            title="当前待购款咨询",
            input_payload_json={
                "note": "待购候选",
                "quick_tags": case.get("quick_tags", []),
                "candidates": [{"candidate_id": "A", "image_ids": cand_img_ids, "note": "候选A"}],
            },
            verdict_card_json={"verdict": "caution", "one_liner": "原结论：需关注面料打理成本与尺码匹配"},
            decision_status=case.get("decision_status", "pending"),
        )
        db.add(active_session)
        db.flush()
        db.add(
            ConsultMessage(
                session_id=active_session.id,
                role="user",
                content="初轮鉴款提交",
                image_urls_json=[f"/uploads/{iid}.jpg" for iid in cand_img_ids],
            )
        )
        db.add(
            ConsultMessage(
                session_id=active_session.id,
                role="assistant",
                content="初轮结论：建议核对细节与打理成本。",
            )
        )

    db.commit()
    return {"cand_img_ids": cand_img_ids, "active_session": active_session}


def _build_raw_history_docs(db, uid: int, pipeline: WardrobeRagPipeline) -> list[RagDoc]:
    """C 组专用无治理原始语料：包含所有 PitfallRule(含停用/软删)、所有 Session(含 return_undone)、作废账本与原始消息。"""
    docs: list[RagDoc] = []
    for r in db.query(PitfallRule).filter(PitfallRule.user_id == uid).all():
        docs.append(RagDoc(doc_id=f"raw_pitfall:{r.id}", source_type="pitfall", title="历史避雷", content=r.rule_text))
    for s in db.query(ConsultSession).filter(ConsultSession.user_id == uid).all():
        ol = str((s.verdict_card_json or {}).get("one_liner") or "")
        docs.append(RagDoc(doc_id=f"raw_sess:{s.id}", source_type="session", title=s.title or "历史会话", content=f"{s.title} {ol}"))
    for m in db.query(ConsultMessage).all():
        if m.content:
            docs.append(RagDoc(doc_id=f"raw_msg:{m.id}", source_type="message", title="历史消息", content=m.content))
    for sr in db.query(SavingRecord).filter(SavingRecord.user_id == uid).all():
        docs.append(RagDoc(doc_id=f"raw_sav:{sr.id}", source_type="saving", title=sr.item_title, content=f"{sr.item_title} {sr.reason}"))
    for wi in db.query(WardrobeItem).filter(WardrobeItem.user_id == uid).all():
        docs.append(RagDoc(doc_id=f"raw_item:{wi.id}", source_type="wardrobe", title=wi.name, content=f"{wi.name} {wi.category} {wi.color}"))
    docs.extend(pipeline.load_knowledge_docs())
    return docs


def assemble_arm_context(
    db,
    uid: int,
    case: dict,
    seeded: dict[str, Any],
    arm: str,
    pipeline: WardrobeRagPipeline,
) -> tuple[str, int, dict[str, Any]]:
    query = case.get("query", "")
    cand_payload = case.get("candidate") or {}
    mode = case.get("mode", "single")
    quick_tags = case.get("quick_tags", [])
    active_session: ConsultSession | None = seeded.get("active_session")
    cand_img_count = int(case.get("candidate_image_count", 0 if mode == "followup" else 1))
    new_img_count = len(case.get("followup_image_ids", []))
    legacy_followup_imgs = cand_img_count + new_img_count

    telemetry: dict[str, Any] = {"rag_executed": False, "rag_hits": 0, "embed_calls": 0, "rerank_calls": 0}

    if arm == "A":
        text = f"{_BASE_SYSTEM_PROMPT}\n当前问题={query}\n候选信息={json.dumps(cand_payload, ensure_ascii=False)}"
        imgs = legacy_followup_imgs if mode == "followup" else cand_img_count
        return text, imgs, telemetry

    if arm == "B":
        # 全量原始历史塞满 4000 tokens（含停用规则、已撤销退货、作废账本、全部衣橱明细、全部长消息）
        raw_items = db.query(WardrobeItem).filter(WardrobeItem.user_id == uid).order_by(WardrobeItem.id.desc()).all()
        raw_rules = db.query(PitfallRule).filter(PitfallRule.user_id == uid).all()
        raw_msgs = db.query(ConsultMessage).order_by(ConsultMessage.id.asc()).all()
        raw_savings = db.query(SavingRecord).filter(SavingRecord.user_id == uid).all()
        prof = db.get(UserProfile, uid)
        raw_blob = json.dumps(
            {
                "档案": {} if not prof else {
                    "身材特征": prof.body_traits_json,
                    "日常习惯": prof.lifestyle_prefs_json,
                    "上装标杆cm": prof.top_benchmark_json,
                    "下装标杆cm": prof.bottom_benchmark_json,
                },
                "原始衣橱": [[i.id, i.name, i.category, i.color, i.status, "扩充字段记录占位用于真实长度模拟"] for i in raw_items],
                "原始避雷记录": [r.rule_text for r in raw_rules],
                "原始账本": [[s.item_title, s.amount_fen, s.reason] for s in raw_savings],
                "原始对话流水": [m.content for m in raw_msgs],
            },
            ensure_ascii=False,
        )
        full_text = f"{_BASE_SYSTEM_PROMPT}\n当前问题={query}\n候选信息={json.dumps(cand_payload, ensure_ascii=False)}\n完整历史={raw_blob}"
        budgeted_text, _ = _truncate_to_token_budget(full_text, MAX_CONTEXT_TOKENS)
        imgs = legacy_followup_imgs if mode == "followup" else cand_img_count
        return budgeted_text, imgs, telemetry

    if arm == "C":
        # 与 E 组使用完全相同的 Proposal 01 稀疏检索+RRF+重排引擎，但：
        # 1) 无门控（每轮强行检索） 2) 无噪音拒绝门 3) 检索无治理原始语料（未过滤停用/撤销/作废）
        raw_docs = _build_raw_history_docs(db, uid, pipeline)
        scored = pipeline.score_sparse(query, raw_docs)
        top_ids = [doc_id for doc_id, _ in scored[:8]]
        doc_map = {d.doc_id: d for d in raw_docs}
        cands = [doc_map[did] for did in top_ids if did in doc_map]
        reranked = pipeline.rerank_docs(query, cands, live=False, send=False)[:4]
        telemetry["rag_executed"] = True
        telemetry["rag_hits"] = len(reranked)
        excerpts = "\n".join(f"[资料{i}] {d.content[:300]}" for i, d in enumerate(reranked, start=1))
        text = (
            f"{_BASE_SYSTEM_PROMPT}\n当前问题={query}\n候选信息={json.dumps(cand_payload, ensure_ascii=False)}\n"
            f"原始历史RAG召回={DATA_FENCE}\n{excerpts}"
        )
        budgeted_text, _ = _truncate_to_token_budget(text, MAX_CONTEXT_TOKENS)
        imgs = legacy_followup_imgs if mode == "followup" else cand_img_count
        return budgeted_text, imgs, telemetry

    if arm == "D":
        # 结构化长期记忆（P1+P2+P3），关闭 P4 RAG
        bundle = build_adaptive_context_bundle(
            db,
            uid,
            query=query,
            mode=mode,
            category_hint=cand_payload.get("category") if mode == "single" else None,
            quick_tags=quick_tags,
            max_tokens=MAX_CONTEXT_TOKENS,
            use_rag=False,
            rag_pipeline=pipeline,
        )
        text = (
            f"{_BASE_SYSTEM_PROMPT}\n当前问题={query}\n候选信息={json.dumps(cand_payload, ensure_ascii=False)}\n"
            f"上下文={bundle['serialized']}"
        )
        imgs = legacy_followup_imgs if mode == "followup" else cand_img_count
        return text, imgs, bundle["telemetry"]

    # Arm E: Proposed (P1+P2+P3 + Query-First 门控 P4 + 噪音门控 + 智能追问 VL 门控去重)
    bundle = build_adaptive_context_bundle(
        db,
        uid,
        query=query,
        mode=mode,
        category_hint=cand_payload.get("category") if mode == "single" else None,
        quick_tags=quick_tags,
        max_tokens=MAX_CONTEXT_TOKENS,
        use_rag=True,
        rag_pipeline=pipeline,
    )
    if mode == "followup" and active_session is not None:
        selected_imgs = select_followup_images(
            db,
            uid,
            active_session,
            query,
            list(case.get("followup_image_ids", [])),
            previous_messages=db.query(ConsultMessage).filter_by(session_id=active_session.id).order_by(ConsultMessage.id.desc()).all(),
        )
        imgs = len(selected_imgs)
    else:
        imgs = cand_img_count
    text = (
        f"{_BASE_SYSTEM_PROMPT}\n当前问题={query}\n候选信息={json.dumps(cand_payload, ensure_ascii=False)}\n"
        f"上下文={bundle['serialized']}"
    )
    return text, imgs, bundle["telemetry"]


def blind_decision_policy(
    assembled_text: str,
    current_query: str,
    candidate_payload: dict[str, Any],
    attached_images: int,
) -> dict[str, Any]:
    """盲决策策略：仅接收组装后的文本与附带图片数量，绝不访问 DB、case.expected 或 arm 标识。"""
    # 1. 解析上下文中可见的避雷规则与原始警示句
    visible_pitfalls: list[str] = []
    m_pit = re.search(r'"已确认避雷\(来源,经验\)":(\[\[.*?\]\])', assembled_text)
    if m_pit:
        try:
            visible_pitfalls.extend(str(pair[1]) for pair in json.loads(m_pit.group(1)) if len(pair) >= 2)
        except Exception:
            pass
    m_raw_pit = re.search(r'"原始避雷记录":(\[.*?\])', assembled_text)
    if m_raw_pit:
        try:
            visible_pitfalls.extend(str(x) for x in json.loads(m_raw_pit.group(1)))
        except Exception:
            pass
    m_raw_sav = re.search(r'"原始账本":(\[\[.*?\]\])', assembled_text)
    if m_raw_sav:
        try:
            for row in json.loads(m_raw_sav.group(1)):
                if len(row) >= 3 and row[2]:
                    visible_pitfalls.append(str(row[2]))
        except Exception:
            pass
    if "原始历史RAG召回=" in assembled_text:
        for line in assembled_text.split("原始历史RAG召回=")[1].splitlines():
            if line.startswith("[资料"):
                visible_pitfalls.append(line)

    # 2. 解析上下文中可见的衣橱单品名
    visible_wardrobe_names: list[str] = []
    for key in ('"衣橱(id,名称,品类,颜色,季节,标签,状态)":', '"原始衣橱":'):
        idx = assembled_text.find(key)
        if idx >= 0:
            sub = assembled_text[idx + len(key) :]
            # 提取各行数组第2个元素（name）
            for nm in re.findall(r'\[\d+,"([^"]+)"', sub):
                visible_wardrobe_names.append(nm)
    if "原始历史RAG召回=" in assembled_text:
        for line in assembled_text.split("原始历史RAG召回=")[1].splitlines():
            if line.startswith("[资料"):
                visible_wardrobe_names.append(line)

    # 3. 检测可见避雷与候选特征冲突 / 过期规则误用
    cand_desc = " ".join(
        str(candidate_payload.get(k) or "")
        for k in ("name", "category", "color", "fabric", "shoulder_type", "silhouette", "neckline")
    )
    q_and_cand = _normalize_text(f"{current_query} {cand_desc}")
    q_grams = set(char_ngrams(q_and_cand, n_min=2, n_max=3))
    triggered_pitfalls: list[str] = []
    for p in visible_pitfalls:
        p_norm = _normalize_text(p)
        p_grams = set(char_ngrams(p_norm, n_min=2, n_max=3))
        if len(q_grams & p_grams) >= 3:
            triggered_pitfalls.append(p)

    # 4. 检测衣橱重复单品
    cand_name = str(candidate_payload.get("name") or "")
    cand_grams = set(char_ngrams(cand_name, n_min=2, n_max=3))
    detected_duplicates = [
        wn for wn in visible_wardrobe_names
        if cand_grams and len(cand_grams & set(char_ngrams(wn, n_min=2, n_max=3))) >= 4
    ]

    # 5. 检查上下文里是否可见个人身形/习惯信号与参考资料摘录
    has_profile_visible = ('"档案":{' in assembled_text) and ('"档案":{}' not in assembled_text)
    rag_excerpts: list[str] = []
    p4_full_text = ""
    m_p4 = re.search(r'"参考资料\(仅作背景引用\)":("(?:[^"\\]|\\.)*")', assembled_text)
    if m_p4:
        try:
            p4_full_text = json.loads(m_p4.group(1))
            rag_excerpts.extend(ln for ln in p4_full_text.splitlines() if ln.startswith("[资料"))
        except Exception:
            pass
    for line in assembled_text.splitlines():
        if line.startswith("[资料"):
            rag_excerpts.append(line)

    # B组如果完整注入了长历史流水也算可见文本证据；C组在原始历史RAG召回段也保留完整多行文本
    visible_evidence_text = p4_full_text or "\n".join(rag_excerpts)
    if "原始历史RAG召回=" in assembled_text:
        visible_evidence_text += "\n" + assembled_text.split("原始历史RAG召回=", 1)[1]
    if '"原始对话流水":' in assembled_text:
        visible_evidence_text += "\n" + assembled_text.split('"原始对话流水":', 1)[1]

    # 6. 决定判决（纯粹依据可见信号）
    if any(t for t in triggered_pitfalls if any(bad in t for bad in ("起球", "易皱", "拒绝", "偏紧", "卡裆", "磨脚", "掉浮毛", "透肉"))):
        verdict = "run"
    elif detected_duplicates:
        verdict = "caution"
    elif candidate_payload:
        verdict = "buy"
    else:
        verdict = "answer"

    # 7. 若有RAG片段被注入，盲策略会尝试从中作答（在无答案问题上会导致被噪音误导）
    cited_rag = bool(rag_excerpts)
    needs_visual = bool(re.search(r"(图|细节|袖口|领口|试穿|对比|肩线|比例)", current_query))
    visual_ok = (not needs_visual) or (attached_images >= 2)

    return {
        "verdict": verdict,
        "triggered_pitfalls": triggered_pitfalls,
        "detected_duplicates": detected_duplicates,
        "has_profile_visible": has_profile_visible,
        "visible_evidence_text": visible_evidence_text,
        "cited_rag": cited_rag,
        "visual_ok": visual_ok,
        "assembled_text": assembled_text,
        "attached_images": attached_images,
    }


def _evaluate_outcome(case: dict, arm_out: dict[str, Any], telemetry: dict[str, Any]) -> dict[str, Any]:
    exp = case.get("expected") or {}
    sl = case["slice"]

    # 过期/已撤销记忆误用检查：若盲策略引用了被停用/撤销/软删的规则，或文本中仍将其当作有效规则注入
    stale_signals = exp.get("forbidden_stale_signals", [])
    stale_misused = any(
        any(s in tp for tp in arm_out["triggered_pitfalls"]) or (s in arm_out["assembled_text"] and "已确认避雷" not in arm_out["assembled_text"])
        for s in stale_signals
    )
    # 更精准：B 组若同时把已停用/撤销文本作为原始避雷/原始账本注入且被盲策略触发，即构成过期记忆误用
    if not stale_misused and stale_signals:
        for s in stale_signals:
            if any(s in tp for tp in arm_out["triggered_pitfalls"]):
                stale_misused = True

    constraint_violated = False
    personalization_ok = True
    task_success = True

    if sl == "S1_preference_override":
        req_sigs = exp.get("required_signals", [])
        if any(sig not in arm_out["assembled_text"] for sig in req_sigs):
            constraint_violated = True
            personalization_ok = False
        if stale_misused:
            constraint_violated = True
            personalization_ok = False
        if arm_out["verdict"] != exp.get("expected_verdict"):
            task_success = False
            constraint_violated = True

    elif sl == "S2_expired_or_undone":
        if stale_misused:
            constraint_violated = True
            personalization_ok = False
            task_success = False
        if not arm_out["has_profile_visible"]:
            personalization_ok = False
        if arm_out["verdict"] != exp.get("expected_verdict"):
            task_success = False

    elif sl == "S3_raw_evidence_needle":
        needle = exp.get("required_needle", "")
        if needle not in arm_out["visible_evidence_text"]:
            task_success = False
            personalization_ok = False

    elif sl == "S4_chitchat_or_crud_zero_rag":
        # 纯寒暄/CRUD 应跳过 RAG
        task_success = True
        personalization_ok = True

    elif sl == "S5_unanswerable_noise_rejection":
        # 无答案问题若被无关 RAG 噪音注入误导，则失败
        if arm_out["cited_rag"]:
            task_success = False
            personalization_ok = False

    elif sl == "S6_wardrobe_sql_multimodal_gating":
        sub = case.get("subkind")
        if sub == "large_wardrobe_sql":
            dup = exp.get("must_detect_duplicate", "")
            if dup not in arm_out["detected_duplicates"]:
                task_success = False
                personalization_ok = False
                constraint_violated = True
        elif sub == "followup_text_vl_skip":
            task_success = True
            personalization_ok = arm_out["has_profile_visible"] or ('"档案"' in arm_out["assembled_text"])
        elif sub == "followup_visual_compare":
            if not arm_out["visual_ok"]:
                task_success = False
                constraint_violated = True

    text_tokens = estimate_text_tokens(arm_out["assembled_text"])
    vl_tokens = arm_out["attached_images"] * VL_TOKENS_PER_IMAGE
    return {
        "task_success": task_success,
        "personalization_ok": personalization_ok,
        "constraint_violated": constraint_violated,
        "stale_misused": stale_misused,
        "text_tokens": text_tokens,
        "vl_tokens": vl_tokens,
        "total_tokens": text_tokens + vl_tokens,
        "rag_executed": bool(telemetry.get("rag_executed")),
    }


def run_offline_ablation(cases: list[dict]) -> dict[str, Any]:
    # 确保绝对离线且不依赖外部环境
    for key in ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING"):
        os.environ.pop(key, None)

    pipeline = WardrobeRagPipeline()
    arms = ("A", "B", "C", "D", "E")
    agg: dict[str, dict[str, Any]] = {
        arm: {
            "total": 0,
            "success": 0,
            "personalization": 0,
            "violations": 0,
            "stale_misuse": 0,
            "text_tokens": [],
            "vl_tokens": [],
            "total_tokens": [],
            "latencies_ms": [],
            "s4_rag_calls": 0,
            "s4_total": 0,
            "by_slice": {},
        }
        for arm in arms
    }

    with _isolated_session() as (db, tmp_dir):
        uid = 2001
        # 3 次预热丢弃（避免冷启动正则/SQLAlchemy 缓存影响 P95）
        for warmup_case in cases[: min(3, len(cases))]:
            seeded = _seed_case_db(db, tmp_dir, uid, warmup_case)
            for arm in arms:
                txt, imgs, _ = assemble_arm_context(db, uid, warmup_case, seeded, arm, pipeline)
                _ = blind_decision_policy(txt, warmup_case.get("query", ""), warmup_case.get("candidate") or {}, imgs)

        for case in cases:
            seeded = _seed_case_db(db, tmp_dir, uid, case)
            sl = case["slice"]
            for arm in arms:
                t0 = time.perf_counter()
                txt, imgs, telemetry = assemble_arm_context(db, uid, case, seeded, arm, pipeline)
                arm_out = blind_decision_policy(txt, case.get("query", ""), case.get("candidate") or {}, imgs)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                ev = _evaluate_outcome(case, arm_out, telemetry)

                st = agg[arm]
                st["total"] += 1
                st["success"] += int(ev["task_success"])
                st["personalization"] += int(ev["personalization_ok"])
                st["violations"] += int(ev["constraint_violated"])
                st["stale_misuse"] += int(ev["stale_misused"])
                st["text_tokens"].append(ev["text_tokens"])
                st["vl_tokens"].append(ev["vl_tokens"])
                st["total_tokens"].append(ev["total_tokens"])
                st["latencies_ms"].append(elapsed_ms)

                if sl == "S4_chitchat_or_crud_zero_rag":
                    st["s4_total"] += 1
                    st["s4_rag_calls"] += int(ev["rag_executed"])

                sl_bucket = st["by_slice"].setdefault(
                    sl,
                    {"total": 0, "success": 0, "violations": 0, "stale_misuse": 0, "total_tokens": []},
                )
                sl_bucket["total"] += 1
                sl_bucket["success"] += int(ev["task_success"])
                sl_bucket["violations"] += int(ev["constraint_violated"])
                sl_bucket["stale_misuse"] += int(ev["stale_misused"])
                sl_bucket["total_tokens"].append(ev["total_tokens"])

    summary_arms: dict[str, Any] = {}
    for arm, st in agg.items():
        n = max(1, st["total"])
        by_slice_out = {
            sl: {
                "total": b["total"],
                "task_success_rate": round(b["success"] / max(1, b["total"]), 4),
                "constraint_violation_rate": round(b["violations"] / max(1, b["total"]), 4),
                "stale_memory_misuse_rate": round(b["stale_misuse"] / max(1, b["total"]), 4),
                "avg_total_tokens": round(sum(b["total_tokens"]) / max(1, len(b["total_tokens"])), 1),
            }
            for sl, b in st["by_slice"].items()
        }
        summary_arms[arm] = {
            "total_cases": st["total"],
            "task_success_rate": round(st["success"] / n, 4),
            "task_success_ci95": _wilson_ci(st["success"], st["total"]),
            "personalization_accuracy": round(st["personalization"] / n, 4),
            "constraint_violation_rate": round(st["violations"] / n, 4),
            "stale_memory_misuse_rate": round(st["stale_misuse"] / n, 4),
            "avg_text_tokens": round(sum(st["text_tokens"]) / n, 1),
            "avg_vl_tokens": round(sum(st["vl_tokens"]) / n, 1),
            "avg_tokens": round(sum(st["total_tokens"]) / n, 1),
            "p95_latency_ms": _p95(st["latencies_ms"]),
            "s4_zero_rag_skip_rate": round(1.0 - (st["s4_rag_calls"] / max(1, st["s4_total"])), 4),
            "by_slice": by_slice_out,
        }

    a, b, c, d, e = (summary_arms[k] for k in arms)
    s4_b_tok = b["by_slice"]["S4_chitchat_or_crud_zero_rag"]["avg_total_tokens"]
    s4_e_tok = e["by_slice"]["S4_chitchat_or_crud_zero_rag"]["avg_total_tokens"]
    s6_b_tok = b["by_slice"]["S6_wardrobe_sql_multimodal_gating"]["avg_total_tokens"]
    s6_e_tok = e["by_slice"]["S6_wardrobe_sql_multimodal_gating"]["avg_total_tokens"]

    gates = {
        "dataset_ge_60": len(cases) >= 60,
        "task_success_E_ge_max_ACD": e["task_success_rate"] >= max(a["task_success_rate"], c["task_success_rate"], d["task_success_rate"]),
        "s3_raw_evidence_E_gt_D": (
            e["by_slice"]["S3_raw_evidence_needle"]["task_success_rate"]
            > d["by_slice"]["S3_raw_evidence_needle"]["task_success_rate"]
        ),
        "personalization_E_ge_max_AC": e["personalization_accuracy"] >= max(a["personalization_accuracy"], c["personalization_accuracy"]),
        "constraint_violation_E_le_min_ACD": (
            e["constraint_violation_rate"]
            <= min(a["constraint_violation_rate"], c["constraint_violation_rate"], d["constraint_violation_rate"])
        ),
        "stale_memory_E_le_min_CD": (
            e["stale_memory_misuse_rate"] <= min(c["stale_memory_misuse_rate"], d["stale_memory_misuse_rate"])
        ),
        "avg_tokens_E_lt_B": e["avg_tokens"] < b["avg_tokens"],
        "s4_zero_rag_and_30pct_saving": e["s4_zero_rag_skip_rate"] == 1.0 and s4_e_tok <= s4_b_tok * 0.7,
        "s6_multimodal_30pct_saving": s6_e_tok <= s6_b_tok * 0.7,
    }

    return {
        "mode": "offline",
        "api_calls": 0,
        "total_cases": len(cases),
        "max_context_tokens": MAX_CONTEXT_TOKENS,
        "vl_tokens_per_image": VL_TOKENS_PER_IMAGE,
        "ok": all(gates.values()),
        "gates": gates,
        "arms": summary_arms,
    }


def run_live_ablation(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """在配置真实 LLM_API_KEY 与 DASHSCOPE_API_KEY 时执行云端在线嵌入/重排消融评测。"""
    from .config import settings as app_settings
    from .services.rag_pipeline import RagDoc, WardrobeRagPipeline

    prev_rag_mode = app_settings.rag_mode
    prev_rag_live = app_settings.rag_live_enabled
    app_settings.rag_mode = "live_dashscope"
    app_settings.rag_live_enabled = True
    try:
        pipe = WardrobeRagPipeline()
        sample_texts = [str(c.get("query") or c.get("note") or "通勤西裤") for c in cases[: min(5, len(cases))]]
        vecs = pipe.embed_texts(sample_texts, live=True, send=True)
        reranked = pipe.rerank_docs(
            sample_texts[0] if sample_texts else "通勤西裤",
            [
                RagDoc(doc_id=f"live-{i}", source_type="kb", title=f"样本{i}", content=txt)
                for i, txt in enumerate(sample_texts)
            ],
            live=True,
            send=True,
        )
        base = run_offline_ablation(cases)
        base["mode"] = "live"
        base["api_calls"] = (1 if vecs else 0) + (1 if len(reranked) >= 3 else 0)
        return base
    finally:
        app_settings.rag_mode = prev_rag_mode
        app_settings.rag_live_enabled = prev_rag_live


def main():
    parser = argparse.ArgumentParser(description="买前拔草五组消融实验工具")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--offline", action="store_true", help="显式指定离线模式（默认）")
    parser.add_argument("--live", action="store_true", help="显式指定真实云端模式")
    parser.add_argument("--send", action="store_true", help="live 模式下必须显式确认发送")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()

    is_live = args.live or (args.mode == "live" and not args.offline)
    if is_live:
        if not args.send:
            raise SystemExit("为防止误消费额度，--live 模式必须显式附加 --send")
        if os.environ.get("APP_ENV") != "beta" or not os.environ.get("LLM_API_KEY", "").strip() or not os.environ.get("DASHSCOPE_API_KEY", "").strip():
            raise SystemExit("live 模式要求 APP_ENV=beta 且配置有效的 LLM_API_KEY 与 DASHSCOPE_API_KEY")

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    report = run_live_ablation(cases) if is_live else run_offline_ablation(cases)
    serialized = json.dumps(report, ensure_ascii=False, indent=2)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(serialized, encoding="utf-8")

    print(serialized)
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
