"""在服务器本地执行 python -m app.report。只输出汇总，不导出用户身份或原始内容。"""
import json
from pathlib import Path
import shutil
from collections import Counter, defaultdict
from datetime import timedelta
import math

from sqlalchemy import func, select

from .config import settings
from .database import SessionLocal
from .models import AppFeedback, ConsultSession, Feedback, Member, ModelCall, UploadedImage, now_utc_naive
from .services.metering import periods


def report(db):
    _, month = periods()
    now = now_utc_naive()
    members = db.scalars(select(Member)).all()
    joined = {m.id: m.joined_at for m in members}
    sessions = db.scalars(select(ConsultSession).where(
        ConsultSession.user_id.in_(joined)).order_by(ConsultSession.created_at, ConsultSession.id)).all()
    purchases = defaultdict(list)
    outcomes = Counter()
    for row in sessions:
        outcomes[row.decision_status] += 1
        if row.mode in ("single", "pk"):
            purchases[row.user_id].append(row)

    def repeated(days):
        eligible = repeated_users = 0
        for rows in purchases.values():
            first = rows[0]
            end = first.created_at + timedelta(days=days)
            if end > now:
                continue
            eligible += 1
            initial = set(first.input_payload_json.get("product_keys", []))
            if any(r.created_at <= end and set(r.input_payload_json.get("product_keys", [])) - initial
                   for r in rows[1:]):
                repeated_users += 1
        return {"eligible": eligible, "different_product": repeated_users,
                "ratio": round(repeated_users / eligible, 4) if eligible else None}

    votes = db.scalars(select(Feedback).join(ConsultSession).where(
        ConsultSession.user_id.in_(joined))).all()
    calls = db.scalars(select(ModelCall).where(ModelCall.started_at >= month)).all()
    used = sum(r.cost_micros for r in calls if r.input_tokens is not None)
    total = sum(r.cost_micros for r in calls)
    data_path = settings.beta_data_dir if settings.beta_data_dir.exists() else Path(settings.uploads_dir)
    if not data_path.exists():
        data_path = Path(".")
    storage = shutil.disk_usage(data_path)
    latencies = sorted(r.latency_ms for r in calls if r.latency_ms is not None)
    def _pct(p: float):
        if not latencies:
            return None
        idx = min(len(latencies) - 1, max(0, math.ceil(len(latencies) * p) - 1))
        return latencies[idx]

    failed_calls = sum(1 for r in calls if r.state.startswith("failed"))
    structured_errors = sum(1 for r in calls if r.error_code in ("INVALID_MODEL_OUTPUT", "_SemanticContractError"))
    retry_calls = sum(1 for r in calls if (getattr(r, "retry_count", 0) or 0) > 0)
    telemetry_rows = [r.telemetry_json for r in calls if isinstance(getattr(r, "telemetry_json", None), dict)]
    ctx_tokens = [
        int(t["estimated_text_tokens"])
        for t in telemetry_rows
        if isinstance(t.get("estimated_text_tokens"), (int, float))
    ]
    avg_ctx_tokens = round(sum(ctx_tokens) / len(ctx_tokens), 1) if ctx_tokens else None
    ok_measured = [r for r in calls if r.state == "ok" and r.input_tokens is not None]
    avg_cost = (
        round((sum(r.cost_micros for r in ok_measured) / len(ok_measured)) / 1e6, 6)
        if ok_measured else None
    )
    warn_80 = (
        total >= int(settings.monthly_budget_yuan * settings.budget_warn_ratio * 1_000_000)
        if settings.monthly_budget_yuan > 0 else False
    )
    projections = (
        {
            "basis": "measured_avg_cost_per_ok_call",
            "trial_10u_5d_30d_yuan": round(avg_cost * 10 * 5 * 30, 2),
            "full_30u_25d_30d_yuan": round(avg_cost * 30 * 25 * 30, 2),
        }
        if avg_cost is not None else {
            "basis": "assumed_reference_0.01_to_0.05_per_call",
            "trial_10u_5d_30d_yuan_range": [15.0, 75.0],
            "full_30u_25d_30d_yuan_range": [225.0, 1125.0],
        }
    )
    return {
        "storage": {
            "private_images_bytes": db.scalar(select(func.sum(UploadedImage.file_size))) or 0,
            "disk_free_bytes": storage.free, "disk_below_15_percent": storage.free / storage.total < 0.15,
        },
        "members": len(members), "first_analysis_users": len(purchases),
        "repeat_within_7d": repeated(7), "repeat_within_30d": repeated(30),
        "decisions": dict(outcomes), "arrival_reviews": sum(r.mode == "verify_arrival" for r in sessions),
        "feedback": len(votes), "helpful": sum(v.helpful for v in votes),
        "app_feedback_count": db.scalar(select(func.count(AppFeedback.id))) or 0,
        "current_month": {
            "calls": len(calls), "states": dict(Counter(r.state for r in calls)),
            "features": dict(Counter(r.feature for r in calls)),
            "input_tokens": sum(r.input_tokens or 0 for r in calls),
            "output_tokens": sum(r.output_tokens or 0 for r in calls),
            "measured_yuan": used / 1e6, "reserved_or_unknown_yuan": (total - used) / 1e6,
            "remaining_yuan": max(0, settings.monthly_budget_yuan - total / 1e6),
        },
        "observability": {
            "p50_latency_ms": _pct(0.5),
            "p95_latency_ms": _pct(0.95),
            "call_failure_rate": round(failed_calls / len(calls), 4) if calls else 0.0,
            "structured_output_errors": structured_errors,
            "retry_calls": retry_calls,
            "telemetry_recorded_calls": len(telemetry_rows),
            "avg_estimated_context_tokens": avg_ctx_tokens,
            "error_codes": dict(Counter(r.error_code for r in calls if r.error_code)),
            "avg_cost_yuan_per_ok_call": avg_cost,
            "budget_warn_80pct": warn_80,
            "cost_projections": projections,
        },
    }


if __name__ == "__main__":
    if settings.demo_mode:
        raise SystemExit("请使用内测配置，演示记录不参与统计")
    with SessionLocal() as db:
        print(json.dumps(report(db), ensure_ascii=False, indent=2))
