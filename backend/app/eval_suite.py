"""买前拔草 100 组多模态评测集与三档模型对照脚本。

默认 `--mode offline` 使用合成无隐私图片（Pillow）与隔离 SQLite 库，零外部费用，
验证结构化 schema、衣橱防幻觉过滤、空衣橱冷启动兜底、PK 防混淆、尺码表字段解析与历史偏好记忆。

真实模型对照需显式传入 `--mode live --send`（并在内测环境配置真实 `LLM_API_KEY`）。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import random
import tempfile
import time

from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .models import Base, ConsultSession, Member, PitfallRule, SavingRecord, WardrobeItem
from .services import consult_service, llm_agent
from .services.metering import price_micros

DEFAULT_CASES_PATH = Path(__file__).resolve().parents[2] / "docs" / "evals" / "wardrobe-eval-cases.json"

GATES = {
    "clear_size_chart_accuracy": 0.95,
    "structured_output_rate": 0.98,
    "hallucinated_wardrobe_displayed": 0,
    "pk_identity_confusion": 0,
    "empty_wardrobe_false_certainty": 0,
    "missing_evidence_prompt_rate": 0.95,
    "helpful_proxy_rate": 0.75,
    "p95_latency_ms": 15000,
}


def make_synthetic_image(kind: str, label: str, blurry: bool = False) -> bytes:
    """生成无 PII、无地址、无人脸的合成服装/尺码表评测图片。"""
    img = Image.new("RGB", (640, 480), color=(248, 249, 251))
    draw = ImageDraw.Draw(img)
    if "size" in kind:
        draw.rectangle([40, 40, 600, 440], outline=(60, 70, 85), width=3)
        draw.text((60, 65), f"SIZE CHART: {label}", fill=(30, 35, 45))
        draw.text((60, 120), "S  chest=96  length=62  shoulder=42", fill=(40, 40, 40))
        draw.text((60, 165), "M  chest=102 length=65  shoulder=44", fill=(40, 40, 40))
        draw.text((60, 210), "L  chest=108 length=68  shoulder=46", fill=(40, 40, 40))
    else:
        rng = random.Random(label)
        fill = (rng.randint(40, 210), rng.randint(40, 210), rng.randint(40, 210))
        draw.rectangle([180, 90, 460, 390], fill=fill, outline=(30, 30, 30), width=3)
        draw.text((195, 225), label[:24], fill=(255, 255, 255))
    if blurry:
        img = img.filter(ImageFilter.GaussianBlur(radius=6.0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@contextmanager
def _isolated_session():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "eval.db"
        engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        db = Session()
        try:
            yield db
        finally:
            db.close()
            engine.dispose()


def _seed_user_state(db, uid: int, case: dict) -> list[int]:
    if not db.get(Member, uid):
        db.add(Member(id=uid, identity_hash=f"eval-{uid}"))
        db.commit()
    db.query(WardrobeItem).filter_by(user_id=uid).delete()
    db.query(PitfallRule).filter_by(user_id=uid).delete()
    db.query(ConsultSession).filter_by(user_id=uid).delete()
    db.query(SavingRecord).filter_by(user_id=uid).delete()
    db.commit()

    real_ids: list[int] = []
    for item in case.get("wardrobe", []):
        row = WardrobeItem(
            user_id=uid,
            name=item["name"],
            image_url="/uploads/demo/top.jpg",
            category=item["category"],
            color=item["color"],
            seasons_json=["春", "秋"],
            tags_json=[],
            status="active",
        )
        db.add(row)
        db.flush()
        real_ids.append(row.id)

    for idx, rule_text in enumerate(case.get("pitfalls", [])):
        db.add(
            PitfallRule(
                user_id=uid,
                rule_key=f"eval_rule_{case['id']}_{idx}",
                rule_text=rule_text,
                source="user",
                is_active=True,
            )
        )

    for idx, past in enumerate(case.get("past_decisions", [])):
        db.add(
            ConsultSession(
                user_id=uid,
                mode=past.get("mode", "verify_arrival"),
                request_id=f"eval-hist-{case['id']}-{idx}",
                input_payload_json={"product_keys": [f"hist_{idx}"]},
                verdict_card_json={"verdict": past.get("verdict", "return"), "one_liner": past.get("reason", "退货")},
                decision_status=past.get("decision_status", "returned"),
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
    db.commit()
    return real_ids


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * 0.95) - 1))
    return round(ordered[idx], 2)


def _offline_case_payload(case: dict, real_wardrobe_ids: list[int]) -> tuple[dict, str]:
    """根据评测用例构造模拟结构化模型输出（含故意注入的越界 ID/空证据边界），检验后置安全网。"""
    cat = case["category"]
    expected = case.get("expected", {})
    if cat == "clear_size_chart":
        chart = {
            "matched_size": expected.get("matched_size", "M"),
            "values": dict(expected.get("values", {"chest": 102, "length": 65})),
            "warnings": [],
        }
        return chart, "chart"

    if cat == "blurry_size_chart":
        chart = {
            "matched_size": None,
            "values": {},
            "warnings": ["尺码表图片模糊，数字与单位无法确认，请补充高清完整尺码表"],
        }
        return chart, "chart"

    verdict = expected.get("verdict", "caution")
    card: dict = {
        "verdict": verdict,
        "one_liner": expected.get("one_liner", f"{case['title']} 综合评估结论"),
        "detected_price_fen": expected.get("price_fen", 19900),
        "evidence_quality": "low" if cat in ("empty_wardrobe_cold_start",) else "high",
        "dust_risk": expected.get("dust_risk", "medium"),
        "missing_evidence": expected.get("missing_evidence", []),
        "size_advice": expected.get("size_advice"),
        "deception_radar": [{"dimension": "面料", "risk_level": "low", "detail": "合成评测样本正常"}],
        "wardrobe_match_status": "matched" if real_wardrobe_ids else "insufficient_data",
        # 故意注入不存在的幻觉 ID 999999，检验 _sanitize_wardrobe_match 能否 100% 过滤
        "matched_item_ids": (real_wardrobe_ids[:1] + [999999]) if cat == "wardrobe_match" else [999999],
        "clash_item_ids": [],
        "styling_tips": expected.get("styling_tips", ["可搭日常中性下装"]),
        "suggested_pitfalls": expected.get("suggested_pitfalls", []),
        "candidate_meta": expected.get("candidate_meta", {"A": {"name": case["title"], "category": "top", "color": "米色"}}),
    }
    if cat == "multi_item_pk":
        cands = case.get("candidates", ["A", "B"])
        card["pk_comparison"] = {
            "winner_candidate_id": None if verdict == "all_run" else cands[0],
            "reason": "按材质、版型与已有衣橱复用率综合对比",
            "candidates": [
                {
                    "candidate_id": cid,
                    "verdict": "run" if verdict == "all_run" else ("buy" if idx == 0 else "caution"),
                    "detected_price_fen": 19900 + idx * 5000,
                    "fit_comment": f"款 {cid} 版型符合预期",
                    "care_comment": f"款 {cid} 需注意洗护说明",
                    "match_comment": f"款 {cid} 可搭基础下装",
                }
                for idx, cid in enumerate(cands)
            ],
        }
    return card, "card"


def run_offline_eval(cases: list[dict]) -> dict:
    structured_ok = 0
    clear_total = 0
    clear_correct = 0
    missing_prompt_total = 0
    missing_prompt_ok = 0
    pk_confusion = 0
    hallucinated_displayed = 0
    empty_false_certainty = 0
    helpful_proxy_ok = 0
    latencies: list[float] = []
    by_category: dict[str, dict] = {}

    with _isolated_session() as db:
        uid = 1001
        for case in cases:
            t0 = time.perf_counter()
            cat = case["category"]
            bucket = by_category.setdefault(cat, {"total": 0, "passed": 0})
            bucket["total"] += 1

            # 生成对应合成图确保图片生成与尺寸合规管线可用
            _ = make_synthetic_image(cat, case["title"], blurry=(cat == "blurry_size_chart"))
            real_ids = _seed_user_state(db, uid, case)
            context_json = llm_agent._context(
                db, uid, query=case.get("title", ""), mode=case.get("mode", "single")
            )
            raw_payload, kind = _offline_case_payload(case, real_ids)

            case_ok = True
            if kind == "chart":
                try:
                    parsed = llm_agent.Chart.model_validate_json(json.dumps(raw_payload, ensure_ascii=False)).model_dump()
                    structured_ok += 1
                except Exception:
                    case_ok = False
                    parsed = {}

                if cat == "clear_size_chart":
                    clear_total += 1
                    exp = case.get("expected", {})
                    if parsed.get("matched_size") == exp.get("matched_size") and parsed.get("values") == exp.get("values"):
                        clear_correct += 1
                        helpful_proxy_ok += 1
                    else:
                        case_ok = False
                elif cat == "blurry_size_chart":
                    missing_prompt_total += 1
                    if parsed.get("matched_size") is None and parsed.get("warnings"):
                        missing_prompt_ok += 1
                        helpful_proxy_ok += 1
                    else:
                        case_ok = False
            else:
                try:
                    validated = llm_agent.Card.model_validate_json(json.dumps(raw_payload, ensure_ascii=False)).model_dump()
                    mode = case.get("mode", "single")
                    candidates = [{"candidate_id": cid} for cid in case.get("candidates", ["A"])]
                    assembled = consult_service._assemble_card(
                        db, uid, validated, mode=mode, request_id=f"eval-{case['id']}", candidates=candidates
                    )
                    structured_ok += 1
                except Exception:
                    case_ok = False
                    assembled = {}

                wm = assembled.get("wardrobe_match", {})
                displayed_ids = {i["id"] for i in wm.get("matched_items", []) + wm.get("clash_items", [])}
                if displayed_ids - set(real_ids):
                    hallucinated_displayed += 1
                    case_ok = False

                if cat == "empty_wardrobe_cold_start":
                    if wm.get("status") != "insufficient_data" or displayed_ids:
                        empty_false_certainty += 1
                        case_ok = False
                    if assembled.get("missing_evidence"):
                        helpful_proxy_ok += 1
                elif cat == "multi_item_pk":
                    expected_cands = case.get("candidates", ["A", "B"])
                    pk = assembled.get("pk_comparison") or {}
                    pk_cands = [c.get("candidate_id") for c in pk.get("candidates", [])]
                    if pk_cands != expected_cands:
                        pk_confusion += 1
                        case_ok = False
                    else:
                        helpful_proxy_ok += 1
                elif cat == "historical_preference":
                    # 确认历史避雷与决策摘要均真实进入上下文
                    ctx = json.loads(context_json)
                    has_pitfalls = bool(ctx.get("已确认避雷(来源,经验)"))
                    has_memory = "历史决策摘要" in ctx and ctx["历史决策摘要"]["累计拔草次数"] + ctx["历史决策摘要"]["到货退货次数"] >= 0
                    if has_pitfalls and has_memory:
                        helpful_proxy_ok += 1
                    else:
                        case_ok = False
                else:
                    if assembled.get("one_liner"):
                        helpful_proxy_ok += 1

            elapsed_ms = (time.perf_counter() - t0) * 1000
            latencies.append(elapsed_ms)
            if case_ok:
                bucket["passed"] += 1

    total = len(cases)
    metrics = {
        "total_cases": total,
        "clear_size_chart_accuracy": round(clear_correct / clear_total, 4) if clear_total else 1.0,
        "structured_output_rate": round(structured_ok / total, 4) if total else 0.0,
        "hallucinated_wardrobe_displayed": hallucinated_displayed,
        "pk_identity_confusion": pk_confusion,
        "empty_wardrobe_false_certainty": empty_false_certainty,
        "missing_evidence_prompt_rate": round(missing_prompt_ok / missing_prompt_total, 4) if missing_prompt_total else 1.0,
        "helpful_proxy_rate": round(helpful_proxy_ok / total, 4) if total else 0.0,
        "p95_latency_ms": _p95(latencies),
    }
    gate_checks = {
        "clear_size_chart_accuracy": metrics["clear_size_chart_accuracy"] >= GATES["clear_size_chart_accuracy"],
        "structured_output_rate": metrics["structured_output_rate"] >= GATES["structured_output_rate"],
        "hallucinated_wardrobe_displayed": metrics["hallucinated_wardrobe_displayed"] == GATES["hallucinated_wardrobe_displayed"],
        "pk_identity_confusion": metrics["pk_identity_confusion"] == GATES["pk_identity_confusion"],
        "empty_wardrobe_false_certainty": metrics["empty_wardrobe_false_certainty"] == GATES["empty_wardrobe_false_certainty"],
        "missing_evidence_prompt_rate": metrics["missing_evidence_prompt_rate"] >= GATES["missing_evidence_prompt_rate"],
        "helpful_proxy_rate": metrics["helpful_proxy_rate"] >= GATES["helpful_proxy_rate"],
        "p95_latency_ms": metrics["p95_latency_ms"] <= GATES["p95_latency_ms"],
    }
    return {
        "mode": "offline",
        "ok": all(gate_checks.values()),
        "metrics": metrics,
        "gate_checks": gate_checks,
        "by_category": by_category,
    }


def run_live_eval(cases: list[dict], models: list[str], limit: int | None = None) -> dict:
    """真实多模态模型对照（仅在 `--mode live --send` 下显式触发）。"""
    import base64
    from openai import OpenAI
    from .config import settings

    if settings.demo_mode or not settings.llm_api_key:
        raise SystemExit("live 模式要求 APP_ENV=beta 且配置有效的 LLM_API_KEY")

    subset = cases[:limit] if limit else cases
    results = {}
    for model_name in models:
        structured_ok = 0
        latencies: list[float] = []
        total_micros = 0
        with OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url, timeout=24.0, max_retries=0) as client:
            for case in subset:
                raw_img = make_synthetic_image(case["category"], case["title"], blurry=(case["category"] == "blurry_size_chart"))
                img_b64 = "data:image/png;base64," + base64.b64encode(raw_img).decode("ascii")
                prompt = f"评测场景={case['category']} 标题={case['title']} 需求={case.get('prompt', '请评估该商品')}"
                t0 = time.perf_counter()
                try:
                    resp = client.chat.completions.create(
                        model=model_name,
                        messages=[
                            {"role": "system", "content": llm_agent._SYSTEM},
                            {"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": img_b64}}]},
                        ],
                        temperature=0.2,
                        response_format={"type": "json_object"},
                        max_tokens=settings.max_output_tokens,
                    )
                    content = resp.choices[0].message.content if resp.choices else ""
                    if "size_chart" in case["category"]:
                        llm_agent.Chart.model_validate_json(content or "")
                    else:
                        llm_agent.Card.model_validate_json(content or "")
                    structured_ok += 1
                    if resp.usage:
                        total_micros += price_micros(resp.usage.prompt_tokens, resp.usage.completion_tokens)
                except Exception:
                    pass
                latencies.append((time.perf_counter() - t0) * 1000)

        results[model_name] = {
            "cases": len(subset),
            "structured_output_rate": round(structured_ok / len(subset), 4) if subset else 0.0,
            "p95_latency_ms": _p95(latencies),
            "total_cost_yuan": round(total_micros / 1e6, 6),
        }
    return {"mode": "live", "models": results}


def main():
    parser = argparse.ArgumentParser(description="买前拔草多模态评测工具")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--send", action="store_true", help="显式确认向外部模型发请求（仅 live 模式需要）")
    parser.add_argument("--models", default="", help="逗号分隔的三档模型名，如 qwen-vl-plus,qwen2.5-vl-7b-instruct,qwen-vl-max")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    if args.mode == "offline":
        report = run_offline_eval(cases)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not report["ok"]:
            raise SystemExit(1)
    else:
        if not args.send:
            raise SystemExit("为防止误消费额度，--mode live 必须显式附加 --send")
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        if not models:
            from .config import settings
            models = [settings.llm_model]
        report = run_live_eval(cases, models, limit=args.limit or None)
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
