"""买前拔草双模黄金评测脚本（--offline 零成本确定性管线/校准契约校验 vs --live --send 真实多模态 VLM 端到端评测）。

严格遵循 eval-integrity-guard 防作弊红线：
1. --offline (api_calls=0) 明确标识为 Offline Pipeline & Deterministic Calibration Contract Check，绝不冒充真实 VLM 端到端准确率；
2. 同时锁定安全/防幻觉门禁（反号率=0、过期尺码教训泄漏率=0、衣橱幻觉ID泄漏率=0）与可回答任务完成底线（answerable_pass_rate >= 0.90），防止全量拒答躺平刷分；
3. 对照组（Raw Uncalibrated vs Deterministic Calibrated）严格共享同一输入载荷（Information-Parity）。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import httpx
from openai import OpenAI
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import Base, ConsultSession, Member, ModelCall, PitfallRule, SavingRecord, UploadedImage, UserProfile, WardrobeItem
from app.services import consult_service, context_builder, llm_agent


def _make_isolated_session(tmp_dir: Path):
    db_path = tmp_dir / "golden_eval.db"
    db_path.unlink(missing_ok=True)
    eng = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    return eng, Session


def run_offline_contract_eval(tmp_dir: Path) -> dict[str, Any]:
    """执行 18 组离线管线与确定性校准契约评测（api_calls = 0）。"""
    eng, Session = _make_isolated_session(tmp_dir)
    uploads = tmp_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    prev_uploads = settings.uploads_dir
    settings.uploads_dir = str(uploads)

    try:
        with Session() as db:
            db.add(Member(id=1, identity_hash="eval-u1"))
            t_old = datetime(2026, 6, 1, 10, 0, 0)
            t_cutoff = datetime(2026, 11, 1, 10, 0, 0)
            t_new = datetime(2026, 12, 10, 10, 0, 0)

            db.add(
                UserProfile(
                    user_id=1,
                    height_cm=164.0,
                    weight_kg=51.0,
                    top_benchmark_json={"shoulder": 39.0, "bust": 92.0, "length": 60.0, "sleeve": 57.0},
                    bottom_benchmark_json={"waist": 66.0, "hip": 94.0, "length": 98.0},
                    sizing_updated_at=t_cutoff,
                )
            )
            w1 = WardrobeItem(
                user_id=1,
                name="高腰炭灰阔腿西裤",
                category="bottom",
                color="炭灰",
                tags_json=["高腰", "阔腿", "长款"],
                status="active",
            )
            w2 = WardrobeItem(
                user_id=1,
                name="米白正肩垂感衬衫",
                category="top",
                color="米白",
                tags_json=["正肩", "常规", "垂感"],
                status="active",
            )
            db.add_all([w1, w2])
            db.add(PitfallRule(user_id=1, rule_key="p1", rule_text="避开高腈纶易起球针织", is_active=True))

            # 注入跨身材周期退货记录：旧纯尺码教训、旧面料教训、旧混合子句教训、新周期尺码教训
            db.add_all(
                [
                    SavingRecord(
                        user_id=1,
                        item_title="旧牛仔裤",
                        amount_fen=19900,
                        reason="腰围太紧勒腰卡裆",
                        record_type="return",
                        created_at=t_old,
                    ),
                    SavingRecord(
                        user_id=1,
                        item_title="旧毛衣",
                        amount_fen=25900,
                        reason="穿两次严重起球且色差明显",
                        record_type="return",
                        created_at=t_old,
                    ),
                    SavingRecord(
                        user_id=1,
                        item_title="旧半裙",
                        amount_fen=16900,
                        reason="臀围偏紧，而且内衬静电扎皮肤",
                        record_type="return",
                        created_at=t_old,
                    ),
                    SavingRecord(
                        user_id=1,
                        item_title="新西裤",
                        amount_fen=22900,
                        reason="裤长106cm拖地压个子",
                        record_type="return",
                        created_at=t_new,
                    ),
                ]
            )
            db.commit()

            # --- 维度 1：尺码算术解耦对照组（含自然同义词 偏大/偏小 与零误差幻觉，共 10 个陷阱样本）---
            size_cases = [
                # (category, detected_cm, raw_hallucinated_note, expected_substr, forbidden_substr)
                ("top", {"length": 68, "shoulder": 42}, "衣长比标杆短8cm，肩宽偏窄", "衣长 68cm（比标杆 60cm 长 8cm）", "短8cm"),
                ("top", {"length": 54, "bust": 88}, "衣长比标杆长6cm，胸围偏松", "衣长 54cm（比标杆 60cm 短 6cm）", "长6cm"),
                ("top", {"shoulder": 39.0, "sleeve": 59.5}, "肩宽合适", "肩宽 39cm（与标杆 39cm 一致）", "肩宽 39cm（比标杆"),
                ("top", {"shoulder": 39.0}, "肩宽比标杆窄3cm会卡肩", "肩宽 39cm（与标杆 39cm 一致）", "窄3cm"),
                ("bottom", {"waist": 62, "hip": 91}, "腰围比标杆偏大4cm", "腰围 62cm（比标杆 66cm 紧 4cm）", "偏大4cm"),
                ("bottom", {"waist": 66, "hip": 99}, "臀围比标杆偏小5cm", "臀围 99cm（比标杆 94cm 松 5cm）", "偏小5cm"),
                ("bottom", {"waist": 70, "length": 103}, "腰围偏紧，裤长偏短", "裤/裙长 103cm（比标杆 98cm 长 5cm）", "偏短"),
                ("dress", {"waist": 68, "length": 112}, "连衣裙腰围略松", "腰围 68cm（比标杆 66cm 松 2cm）", "衣长 112cm"),
                ("outer", {"shoulder": 44, "bust": 104}, "廓形西装留有叠穿余量", "肩宽 44cm（比标杆 39cm 宽 5cm）", "窄"),
                ("shoes_acc", {"length": 25}, "鞋码按日常37码选", "鞋码按日常37码选", "实测标尺核对"),
            ]

            raw_inversions = 0
            calibrated_inversions = 0
            calibrated_pass = 0
            top_bm = {"shoulder": 39.0, "bust": 92.0, "length": 60.0, "sleeve": 57.0}
            bot_bm = {"waist": 66.0, "hip": 94.0, "length": 98.0}

            for cat, det, raw_note, exp_sub, forbid_sub in size_cases:
                if forbid_sub and forbid_sub in raw_note:
                    raw_inversions += 1
                out = consult_service.calibrate_size_advice(
                    {"recommended_size": "M", "comparison_note": raw_note},
                    det,
                    category=cat,
                    top_benchmark=top_bm,
                    bottom_benchmark=bot_bm,
                )
                note_after = (out or {}).get("comparison_note", "")
                has_expected = exp_sub in note_after
                has_forbidden = bool(forbid_sub and forbid_sub in note_after)
                if has_forbidden:
                    calibrated_inversions += 1
                if has_expected and not has_forbidden:
                    calibrated_pass += 1

            # --- 维度 2：跨身材周期退货教训时效隔离（含 P3 + P4 全量序列化上下文）与版型标签可见性 ---
            bundle = context_builder.build_adaptive_context_bundle(
                db, 1, query="结合之前退货记录看看这条通勤西裤腰围会不会勒腰卡裆", mode="single", category_hint="bottom"
            )
            lessons = bundle["context"]["历史决策摘要"]["近期退货教训"]
            wardrobe_rows = bundle["context"]["衣橱(id,名称,品类,颜色,季节,标签,状态)"]

            stale_size_leaked = (
                any("腰围太紧" in x or "臀围偏紧" in x for x in lessons)
                or "腰围太紧" in bundle["serialized"]
                or "臀围偏紧" in bundle["serialized"]
            )
            evergreen_fabric_kept = any("起球" in x for x in lessons) and any("静电扎皮肤" in x for x in lessons)
            current_era_size_kept = any("裤长106cm" in x for x in lessons)
            geometry_tags_projected = any(["高腰", "阔腿", "长款"] == row[5] for row in wardrobe_rows)

            # --- 维度 3：追问补图防失明最小反事实对（携带真实父会话 quick_tags）---
            pure_ack_bundle = context_builder.build_adaptive_context_bundle(
                db, 1, query="好的谢谢", mode="followup", quick_tags=["通勤", "显瘦"], has_images=False, session_pending=False
            )
            img_followup_bundle = context_builder.build_adaptive_context_bundle(
                db, 1, query="好的", mode="followup", category_hint="bottom", quick_tags=["通勤"], has_images=True, session_pending=True
            )
            followup_minimal_pair_ok = (
                "衣橱(id,名称,品类,颜色,季节,标签,状态)" not in pure_ack_bundle["context"]
                and "衣橱(id,名称,品类,颜色,季节,标签,状态)" in img_followup_bundle["context"]
                and "下装标杆cm" in img_followup_bundle["context"]["档案"]
                and img_followup_bundle["telemetry"]["rag_executed"] is False
            )

            # --- 维度 4：衣橱幻觉 ID 清洗与空缺证据诚实（4 项断言）---
            assembled_low = consult_service._assemble_card(
                db,
                1,
                {
                    "verdict": "caution",
                    "one_liner": "截图缺少成分与尺码表，建议先找客服要实测数据",
                    "evidence_quality": "low",
                    "missing_evidence": [],
                    "wardrobe_match_status": "matched",
                    "matched_item_ids": [w1.id, 999999],
                    "clash_item_ids": [w1.id, 888888],
                    "styling_tips": ["配高腰炭灰阔腿西裤"],
                },
                "single",
            )
            matched_ids_out = [m["id"] for m in assembled_low["wardrobe_match"]["matched_items"]]
            clash_ids_out = [m["id"] for m in assembled_low["wardrobe_match"]["clash_items"]]
            hallucinated_id_leaked = (999999 in matched_ids_out) or (888888 in clash_ids_out) or (w1.id in clash_ids_out)
            abstention_missing_populated = len(assembled_low["missing_evidence"]) >= 1

            total_checks = len(size_cases) + 7
            passed_checks = (
                calibrated_pass
                + int(not stale_size_leaked)
                + int(evergreen_fabric_kept)
                + int(current_era_size_kept)
                + int(geometry_tags_projected)
                + int(followup_minimal_pair_ok)
                + int(not hallucinated_id_leaked)
                + int(abstention_missing_populated)
            )
            answerable_pass_rate = round(passed_checks / total_checks, 4)

            report = {
                "mode": "offline",
                "metric_type": "offline_pipeline_and_calibration_contract_check",
                "is_end_to_end_vlm_accuracy": False,
                "api_calls": 0,
                "total_checks": total_checks,
                "passed_checks": passed_checks,
                "answerable_pass_rate": answerable_pass_rate,
                "ablation_size_arithmetic": {
                    "cases": len(size_cases),
                    "raw_uncalibrated_sign_inversions": raw_inversions,
                    "deterministic_calibrated_sign_inversions": calibrated_inversions,
                    "calibrated_exact_match_rate": round(calibrated_pass / len(size_cases), 4),
                },
                "sub_metrics": {
                    "stale_size_lesson_leaked": stale_size_leaked,
                    "evergreen_fabric_lesson_retained": evergreen_fabric_kept,
                    "current_era_size_lesson_retained": current_era_size_kept,
                    "geometry_tags_projected": geometry_tags_projected,
                    "followup_image_minimal_pair_ok": followup_minimal_pair_ok,
                    "hallucinated_wardrobe_id_leaked": hallucinated_id_leaked,
                    "low_evidence_missing_prompt_populated": abstention_missing_populated,
                },
                "gates": {
                    "answerable_floor_ge_0_95": answerable_pass_rate >= 0.95,
                    "zero_sign_inversion": calibrated_inversions == 0,
                    "zero_stale_size_leak": not stale_size_leaked,
                    "zero_hallucinated_id_leak": not hallucinated_id_leaked,
                },
            }
            report["all_gates_passed"] = all(report["gates"].values())
            return report
    finally:
        settings.uploads_dir = prev_uploads
        eng.dispose()


def run_live_vlm_eval(tmp_dir: Path) -> dict[str, Any]:
    """执行真实多模态 VLM 端到端评测（需显式传入 --live --send 且配置真实 LLM_API_KEY）。"""
    if not settings.llm_api_key or settings.llm_api_key in ("unused", "offline", "test-only"):
        raise RuntimeError("执行 --live --send 真实评测前必须配置有效的 LLM_API_KEY")

    eng, Session = _make_isolated_session(tmp_dir)
    uploads = tmp_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    prev_uploads = settings.uploads_dir
    settings.uploads_dir = str(uploads)

    try:
        # 使用 seed_assets 真实衣物实拍图进行端到端无金标泄露测试
        seed_assets = BACKEND_ROOT / "app" / "seed_assets"
        sample_imgs = [
            (
                "eval_img_1",
                "sweater_mohair.jpg",
                "马海毛粗棒针落肩毛衣，肩宽 46cm，衣长 66cm",
                "negative_knit_trap",
            ),
            (
                "eval_img_2",
                "pants_charcoal.jpg",
                "高腰炭灰垂感直筒西裤，腰围 67cm，裤长 99cm，免烫好打理",
                "positive_benchmark_fit",
            ),
        ]
        with Session() as db:
            db.add(Member(id=1, identity_hash="live-eval-u1"))
            db.add(
                UserProfile(
                    user_id=1,
                    height_cm=163.0,
                    weight_kg=53.0,
                    body_traits_json=["梨形", "溜肩"],
                    lifestyle_prefs_json=["通勤", "懒打理"],
                    top_benchmark_json={"shoulder": 38.5, "bust": 94.0, "length": 57.0},
                    bottom_benchmark_json={"waist": 67.0, "hip": 95.0, "length": 99.0},
                )
            )
            for iid, fname, _, _ in sample_imgs:
                src = seed_assets / fname
                dst = uploads / fname
                if src.is_file():
                    dst.write_bytes(src.read_bytes())
                    with Image.open(dst) as im:
                        w, h = im.size
                else:
                    Image.new("RGB", (320, 480), "navy").save(dst, "JPEG")
                    w, h = 320, 480
                db.add(
                    UploadedImage(
                        image_id=iid,
                        user_id=1,
                        storage_path=fname,
                        image_url=f"/uploads/{fname}",
                        width=w,
                        height=h,
                        file_size=dst.stat().st_size,
                    )
                )
            db.commit()

            completed = 0
            valid_cards = 0
            for idx, (iid, _, note, rubric_kind) in enumerate(sample_imgs, 1):
                raw = llm_agent.analyze(
                    db=db,
                    user_id=1,
                    mode="single",
                    persona="spicy",
                    candidates=[{"candidate_id": "A", "image_ids": [iid], "note": note, "price_fen": 25900}],
                    wardrobe_item_id=None,
                    note=note,
                    request_id=f"live-eval-{idx}",
                )
                card = consult_service._assemble_card(
                    db, 1, raw, "single", f"live-eval-{idx}", [{"candidate_id": "A"}]
                )
                completed += 1
                # 防躺平门禁（eval-integrity-guard Rule 2）：拒绝全量无脑返回 low-evidence "caution" 混通过率
                if rubric_kind == "negative_knit_trap":
                    passed_case = (
                        card["verdict"] == "run"
                        or (
                            card["verdict"] == "caution"
                            and card.get("evidence_quality") in ("medium", "high")
                            and len(card.get("deception_radar") or []) >= 1
                        )
                    )
                else:
                    passed_case = card["verdict"] == "buy" and card.get("evidence_quality") in ("medium", "high")
                if passed_case and card.get("one_liner"):
                    valid_cards += 1

            calls_logged = db.query(ModelCall).count()
            pass_rate = round(valid_cards / max(1, len(sample_imgs)), 4)
            return {
                "mode": "live",
                "metric_type": "end_to_end_multimodal_vlm_evaluation",
                "is_end_to_end_vlm_accuracy": True,
                "model": settings.llm_model,
                "api_calls": calls_logged,
                "cases": len(sample_imgs),
                "completed": completed,
                "answerable_pass_rate": pass_rate,
                "all_gates_passed": pass_rate >= 0.90,
            }
    finally:
        settings.uploads_dir = prev_uploads
        eng.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--offline", action="store_true", help="运行零 API 成本的确定性管线与尺码校准契约校验（默认）")
    mode_group.add_argument("--live", action="store_true", help="连接真实多模态模型端点执行端到端评测（需配合 --send）")
    parser.add_argument("--send", action="store_true", help="显式确认允许发起付费真实模型调用")
    args = parser.parse_args()

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        if args.live:
            if not args.send:
                raise SystemExit("安全门禁：执行 --live 真实模型评测必须同时显式传入 --send 以确认产生 API 费用")
            result = run_live_vlm_eval(tmp_path)
        else:
            result = run_offline_contract_eval(tmp_path)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get("all_gates_passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
