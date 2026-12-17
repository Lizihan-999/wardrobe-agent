"""自适应多模态上下文构建器（P1-P4 分区预算 + 精确 SQL 聚合 + 追问视觉门控与去重）。"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    ConsultMessage,
    ConsultSession,
    PitfallRule,
    SavingRecord,
    UploadedImage,
    UserProfile,
    WardrobeItem,
)
from .rag_pipeline import (
    WardrobeRagPipeline,
    filter_return_lesson_for_era as _filter_return_lesson_for_era,
    rag_pipeline as default_rag_pipeline,
)

_UPPER = {"top", "outer"}
_LOWER = {"bottom"}
_VISUAL_FOLLOWUP_RE = re.compile(
    r"(图|细节|袖口|领口|颜色|材质|版型|试穿|对比|哪件|显胖|显瘦|显壮|肩线|长度|肩|腰|胯|腿|衣长|裤长|比例|实拍|原款|色差)"
)


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    # 估算中英混排 token 数：UTF-8 字节约 1.8~2.2 字节/token，保守按字符+字节均值估算
    utf8_len = len(text.encode("utf-8"))
    return max(1, (len(text) + utf8_len) // 3)


def _stratify_wardrobe(
    items: list[WardrobeItem],
    *,
    category_hint: str | None = None,
    limit: int = 80,
) -> list[WardrobeItem]:
    if len(items) <= limit:
        return items
    # 超出 80 件时按品类分层保底，优先保留同品类查重项与上下装互补项，且 active 优先于 idle
    if category_hint in ("top", "outer"):
        priority_cats = [category_hint, "bottom", "dress", "outer", "top", "shoes_acc"]
    elif category_hint == "bottom":
        priority_cats = ["bottom", "top", "outer", "dress", "shoes_acc"]
    else:
        priority_cats = ["top", "bottom", "outer", "dress", "shoes_acc"]

    buckets: dict[str, list[WardrobeItem]] = {c: [] for c in priority_cats}
    others: list[WardrobeItem] = []
    sorted_items = sorted(items, key=lambda x: (0 if x.status == "active" else 1, -x.id))
    for item in sorted_items:
        if item.category in buckets:
            buckets[item.category].append(item)
        else:
            others.append(item)

    selected: list[WardrobeItem] = []
    seen_ids: set[int] = set()
    # 轮询各品类，保证每个品类都有代表，避免跨品类匹配失明
    while len(selected) < limit:
        added_round = False
        for cat in priority_cats:
            if buckets[cat] and len(selected) < limit:
                it = buckets[cat].pop(0)
                if it.id not in seen_ids:
                    seen_ids.add(it.id)
                    selected.append(it)
                    added_round = True
        if not added_round:
            break
    for it in others:
        if len(selected) >= limit:
            break
        if it.id not in seen_ids:
            seen_ids.add(it.id)
            selected.append(it)
    return selected


def _project_wardrobe_row(item: WardrobeItem) -> list[Any]:
    row: list[Any] = [
        item.id,
        item.name,
        item.category,
        item.color,
        item.seasons_json or [],
        item.tags_json or [],
        item.status,
    ]
    if item.care_note:
        row.append(item.care_note)
    return row


def _profile_payload(profile: UserProfile | None, *, mode: str | None, category_hint: str | None) -> dict[str, Any]:
    if not profile:
        return {}
    data: dict[str, Any] = {}
    if mode == "pk" or category_hint is None or category_hint in ("dress", "shoes_acc"):
        data["上装标杆cm"] = profile.top_benchmark_json
        data["下装标杆cm"] = profile.bottom_benchmark_json
    elif category_hint in _UPPER:
        data["上装标杆cm"] = profile.top_benchmark_json
    elif category_hint in _LOWER:
        data["下装标杆cm"] = profile.bottom_benchmark_json
    else:
        data["上装标杆cm"] = profile.top_benchmark_json
        data["下装标杆cm"] = profile.bottom_benchmark_json
    data["身高cm"] = profile.height_cm
    data["体重kg"] = profile.weight_kg
    data["肤色"] = profile.skin_tone
    data["身材特征"] = profile.body_traits_json
    data["日常习惯"] = profile.lifestyle_prefs_json
    return data


def build_adaptive_context_bundle(
    db: Session,
    uid: int,
    *,
    query: str | None = None,
    mode: str | None = None,
    category_hint: str | None = None,
    required_context: tuple[str, ...] | None = None,
    quick_tags: list[str] | None = None,
    max_tokens: int = 4000,
    use_rag: bool = True,
    rag_pipeline: WardrobeRagPipeline | None = None,
    has_images: bool = False,
    session_pending: bool = False,
) -> dict[str, Any]:
    """构建 P1-P4 自适应上下文并返回结构化 payload 与遥测元数据。"""
    req_set = set(required_context) if required_context is not None else None
    need_wardrobe = req_set is None or "wardrobe" in req_set
    need_pitfalls = req_set is None or "pitfalls" in req_set
    need_benchmarks = req_set is None or "benchmarks" in req_set
    need_history = req_set is None or "history_summary" in req_set
    need_rag = req_set is None or "rag_kb" in req_set

    ctx: dict[str, Any] = {}
    telemetry: dict[str, Any] = {
        "wardrobe_total": 0,
        "wardrobe_injected": 0,
        "pitfalls_injected": 0,
        "stale_size_lessons_filtered": 0,
        "rag_executed": False,
        "rag_hits": 0,
        "embed_calls": 0,
        "rerank_calls": 0,
        "mode": mode or "legacy",
        "has_images": bool(has_images),
    }

    pipeline = rag_pipeline or default_rag_pipeline
    skip_p4_rag = False
    if use_rag and settings.adaptive_context_enabled and mode == "followup":
        q_clean = (query or "").strip()
        if not q_clean:
            if not has_images:
                lite_ctx: dict[str, Any] = {"会话模式": "followup", "意图": "skip_chitchat"}
                if session_pending and need_benchmarks:
                    prof = db.get(UserProfile, uid)
                    if prof:
                        lite_ctx["档案"] = _profile_payload(prof, mode=mode, category_hint=category_hint)
                serialized_lite = json.dumps(lite_ctx, ensure_ascii=False, separators=(",", ":"))
                telemetry["estimated_text_tokens"] = estimate_text_tokens(serialized_lite)
                return {"context": lite_ctx, "telemetry": telemetry, "serialized": serialized_lite}
            skip_p4_rag = True
        else:
            # 追问寒暄跳过判定仅依据本轮用户输入文本本身，避免父会话 quick_tags（如“通勤”）把纯“好的谢谢”误唤醒全量衣橱+RAG
            plan_preview = pipeline.route_query("followup", q_clean, [])
            if plan_preview.should_skip_rag:
                if not has_images and not re.search(r"\d", q_clean):
                    lite_ctx = {"会话模式": "followup", "意图": plan_preview.intent}
                    if session_pending and need_benchmarks:
                        prof = db.get(UserProfile, uid)
                        if prof:
                            lite_ctx["档案"] = _profile_payload(prof, mode=mode, category_hint=category_hint)
                    serialized_lite = json.dumps(lite_ctx, ensure_ascii=False, separators=(",", ":"))
                    telemetry["estimated_text_tokens"] = estimate_text_tokens(serialized_lite)
                    return {"context": lite_ctx, "telemetry": telemetry, "serialized": serialized_lite}
                skip_p4_rag = True

    # --- P1: 数据库真实衣橱全量投影（<=80 全保留，>80 分层保底）---
    if need_wardrobe:
        all_items = (
            db.query(WardrobeItem)
            .filter(WardrobeItem.user_id == uid, WardrobeItem.status.in_(["active", "idle"]))
            .order_by(WardrobeItem.id.desc())
            .all()
        )
        telemetry["wardrobe_total"] = len(all_items)
        selected_items = _stratify_wardrobe(all_items, category_hint=category_hint, limit=80)
        telemetry["wardrobe_injected"] = len(selected_items)
        ctx["衣橱(id,名称,品类,颜色,季节,标签,状态)"] = [_project_wardrobe_row(i) for i in selected_items]

    # --- P2: 有效避雷规则（<=30 全量注入，严禁激活已禁用或软删规则）+ 品类标杆 ---
    overflow_rules: list[PitfallRule] = []
    if need_pitfalls:
        active_rules = (
            db.query(PitfallRule)
            .filter(PitfallRule.user_id == uid, PitfallRule.is_active.is_(True), PitfallRule.deleted_at.is_(None))
            .order_by(PitfallRule.id.desc())
            .all()
        )
        core_rules = active_rules[:30]
        overflow_rules = active_rules[30:]
        telemetry["pitfalls_injected"] = len(core_rules)
        ctx["已确认避雷(来源,经验)"] = [[r.source, r.rule_text] for r in core_rules]

    profile: UserProfile | None = None
    if need_benchmarks or need_history:
        profile = db.get(UserProfile, uid)
    if need_benchmarks:
        ctx["档案"] = _profile_payload(profile, mode=mode, category_hint=category_hint)

    # --- P1/P3: 精确 SQL 聚合（绝不用 limit(30/50) 截断）+ 轨迹校准信号 ---
    if need_history:
        bacao_cnt = (
            db.query(func.count(ConsultSession.id))
            .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "bacao")
            .scalar()
            or 0
        )
        buy_cnt = (
            db.query(func.count(ConsultSession.id))
            .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "bought")
            .scalar()
            or 0
        )
        return_cnt = (
            db.query(func.count(ConsultSession.id))
            .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "returned")
            .scalar()
            or 0
        )
        undone_sids = {
            sid
            for (sid,) in db.query(ConsultSession.id)
            .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "return_undone")
            .all()
        }
        saving_q = db.query(func.coalesce(func.sum(SavingRecord.amount_fen), 0)).filter(
            SavingRecord.user_id == uid,
            SavingRecord.voided_at.is_(None),
            SavingRecord.record_type.in_(["bacao", "return"]),
        )
        if undone_sids:
            saving_q = saving_q.filter(
                (SavingRecord.session_id.is_(None)) | (~SavingRecord.session_id.in_(undone_sids))
            )
        saved_fen = int(saving_q.scalar() or 0)

        # 近期退货教训：严格排除 voided_at 及 return_undone 会话
        ret_rec_q = (
            db.query(SavingRecord)
            .filter(
                SavingRecord.user_id == uid,
                SavingRecord.voided_at.is_(None),
                SavingRecord.record_type == "return",
                SavingRecord.reason != "",
            )
            .order_by(SavingRecord.id.desc())
        )
        if undone_sids:
            ret_rec_q = ret_rec_q.filter(
                (SavingRecord.session_id.is_(None)) | (~SavingRecord.session_id.in_(undone_sids))
            )
        ret_records = ret_rec_q.limit(20).all()
        ret_sessions = (
            db.query(ConsultSession)
            .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "returned")
            .order_by(ConsultSession.id.desc())
            .limit(20)
            .all()
        )
        sizing_cutoff = getattr(profile, "sizing_updated_at", None) if profile else None
        lesson_candidates: list[str] = []
        seen_lessons: set[str] = set()
        raw_lesson_entries: list[tuple[str, Any]] = [
            (r.reason.strip(), r.created_at)
            for r in ret_records
            if (r.reason or "").strip()
        ] + [
            (
                str((s.verdict_card_json or {}).get("one_liner", "")).strip()[:80],
                s.decided_at or s.updated_at or s.created_at,
            )
            for s in ret_sessions
            if s.id not in undone_sids and str((s.verdict_card_json or {}).get("one_liner", "")).strip()
        ]
        stale_filtered_count = 0
        for raw_txt, entry_ts in raw_lesson_entries:
            kept_txt, was_filtered = _filter_return_lesson_for_era(raw_txt, entry_ts, sizing_cutoff)
            if was_filtered:
                stale_filtered_count += 1
            if kept_txt and kept_txt not in seen_lessons:
                seen_lessons.add(kept_txt)
                lesson_candidates.append(kept_txt)
        telemetry["stale_size_lessons_filtered"] = stale_filtered_count

        # 若存在 query，按稀疏相关性 + 时效重排退货教训（保留 top 5）
        if query and len(lesson_candidates) > 1:
            from .rag_pipeline import RagDoc

            ldocs = [
                RagDoc(doc_id=str(idx), source_type="saving", title="退货教训", content=txt)
                for idx, txt in enumerate(lesson_candidates)
            ]
            rel_map = dict(pipeline.score_sparse(query, ldocs))
            scored_lessons = sorted(
                enumerate(lesson_candidates),
                key=lambda pair: (rel_map.get(str(pair[0]), 0.0), -pair[0]),
                reverse=True,
            )
            return_lessons = [txt for _, txt in scored_lessons[:5]]
        else:
            return_lessons = lesson_candidates[:5]

        total_decided = bacao_cnt + buy_cnt + return_cnt
        ctx["历史决策摘要"] = {
            "累计拔草次数": int(bacao_cnt),
            "累计入手次数": int(buy_cnt),
            "到货退货次数": int(return_cnt),
            "累计省钱元": round(saved_fen / 100, 2),
            "近期退货教训": return_lessons,
            "退货率校准": round(return_cnt / max(1, buy_cnt + return_cnt), 3) if total_decided else 0.0,
        }

    # --- P4: 按需门控 RAG（领域知识 + 历史会话长尾 + >30 避雷长尾）---
    if use_rag and settings.adaptive_context_enabled and need_rag and not skip_p4_rag and (query or quick_tags):
        rag_res = pipeline.retrieve(
            db,
            uid,
            mode=mode or "single",
            note=query or "",
            quick_tags=quick_tags or [],
            has_past_reference=False,
            top_k=4,
            include_kb=True,
            include_history=True,
        )
        telemetry["rag_executed"] = rag_res["rag_executed"]
        telemetry["rag_hits"] = len(rag_res["hits"])
        telemetry["embed_calls"] = rag_res["embed_calls"]
        telemetry["rerank_calls"] = rag_res["rerank_calls"]
        if rag_res["fenced_context"]:
            # 预算控制：若 P1-P3 已接近上限，压缩 P4 摘录条数
            base_tokens = estimate_text_tokens(json.dumps(ctx, ensure_ascii=False, separators=(",", ":")))
            if base_tokens < max_tokens - 120:
                budget_chars = max(240, (max_tokens - base_tokens) * 2)
                fenced = rag_res["fenced_context"]
                if len(fenced) > budget_chars:
                    fenced = fenced[:budget_chars].rstrip() + "..."
                ctx["参考资料(仅作背景引用)"] = fenced

    if overflow_rules and use_rag and settings.adaptive_context_enabled and (query or quick_tags):
        existing_texts = {row[1] for row in ctx.get("已确认避雷(来源,经验)", []) if len(row) >= 2}
        from .rag_pipeline import RagDoc

        p_docs = [
            RagDoc(doc_id=str(i), source_type="pitfall", title=f"避雷({r.source})", content=r.rule_text)
            for i, r in enumerate(overflow_rules)
            if r.rule_text and r.rule_text not in existing_texts
        ]
        if p_docs:
            p_query = query or " ".join(quick_tags or [])
            rel_p = pipeline.score_sparse(p_query, p_docs)
            recalled = [
                overflow_rules[int(idx_str)]
                for idx_str, sc in rel_p[:3]
                if sc >= 0.08
            ]
            if recalled:
                base_list = ctx.setdefault("已确认避雷(来源,经验)", [])
                for r in recalled:
                    if r.rule_text not in existing_texts:
                        existing_texts.add(r.rule_text)
                        base_list.append([r.source, r.rule_text])
                telemetry["pitfalls_injected"] = len(base_list)

    serialized = json.dumps(ctx, ensure_ascii=False, separators=(",", ":"))
    telemetry["estimated_text_tokens"] = estimate_text_tokens(serialized)
    return {"context": ctx, "telemetry": telemetry, "serialized": serialized}


def build_adaptive_context(
    db: Session,
    uid: int,
    *,
    query: str | None = None,
    mode: str | None = None,
    category_hint: str | None = None,
    required_context: tuple[str, ...] | None = None,
    quick_tags: list[str] | None = None,
    max_tokens: int = 4000,
    use_rag: bool = True,
    rag_pipeline: WardrobeRagPipeline | None = None,
    has_images: bool = False,
    session_pending: bool = False,
) -> str:
    return build_adaptive_context_bundle(
        db,
        uid,
        query=query,
        mode=mode,
        category_hint=category_hint,
        required_context=required_context,
        quick_tags=quick_tags,
        max_tokens=max_tokens,
        use_rag=use_rag,
        rag_pipeline=rag_pipeline,
        has_images=has_images,
        session_pending=session_pending,
    )["serialized"]


def select_followup_images(
    db: Session,
    user_id: int,
    session: ConsultSession,
    content: str,
    image_ids: list[str],
    previous_messages: list[ConsultMessage] | None = None,
) -> list[str]:
    """追问视觉门控与严格 (image_id, image_url) 去重。

    规则：
    1. 仅在 session.decision_status == 'pending' 且（本次新传了图片 len(image_ids) > 0 或文本命中视觉/版型对比意图）时，
       才挂载原候选图与近轮追问实拍图用于并排对比；
    2. 纯原理解释/洗护/价格追问（image_ids=[] 且无视觉意图）及已决策会话（decision_status != 'pending'），
       返回 0 张历史/候选图片（仅保留用户本次新上传的 image_ids，如有），避免重复 base64 编码浪费 8192 VL tokens。
    3. 同一图片绝不按 image_id 或 image_url 重复挂载。
    """
    inp = session.input_payload_json or {}
    is_pending = session.decision_status == "pending"
    has_new_images = len(image_ids) > 0
    has_visual_intent = bool(_VISUAL_FOLLOWUP_RE.search(content or ""))

    selected_ids: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    def _add_by_id(iid: str) -> None:
        if not iid or iid in seen_ids:
            return
        row = db.query(UploadedImage).filter_by(image_id=iid, user_id=user_id).first()
        url = row.image_url if row else ""
        if url and url in seen_urls:
            return
        pair = (iid, url)
        if pair in seen_pairs:
            return
        seen_pairs.add(pair)
        seen_ids.add(iid)
        if url:
            seen_urls.add(url)
        selected_ids.append(iid)

    def _add_by_url(url: str) -> None:
        if not url or url in seen_urls:
            return
        row = db.query(UploadedImage).filter_by(user_id=user_id, image_url=url).first()
        if not row:
            return
        pair = (row.image_id, row.image_url)
        if pair in seen_pairs or row.image_id in seen_ids:
            return
        seen_pairs.add(pair)
        seen_ids.add(row.image_id)
        seen_urls.add(row.image_url)
        selected_ids.append(row.image_id)

    if is_pending and (has_new_images or has_visual_intent):
        for cand in inp.get("candidates", []):
            for iid in cand.get("image_ids") or []:
                _add_by_id(iid)
        msgs = sorted(previous_messages or [], key=lambda m: (getattr(m, "id", 0) or 0))
        recent_user_msgs = [m for m in msgs[-4:] if m.role == "user"]
        for msg in reversed(recent_user_msgs):
            for url in msg.image_urls_json or []:
                _add_by_url(url)

    for iid in image_ids:
        _add_by_id(iid)

    return selected_ids
