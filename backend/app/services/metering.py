"""单机内测限流。每次发往供应商的请求（含修复重试）单独入账。"""
from __future__ import annotations

import logging
import math
import threading
from contextlib import contextmanager
from datetime import timedelta
import time

import httpx
from sqlalchemy import func, text

from ..config import settings
from ..database import SessionLocal
from ..errors import BizError
from ..models import ModelCall, now_utc_naive

_slots = threading.BoundedSemaphore(settings.model_concurrency)
_CST = timedelta(hours=8)
_warn_lock = threading.Lock()
_last_warn_ts = 0.0


def price_micros(inputs: int, outputs: int) -> int:
    tier = 0 if inputs <= 32768 else 1 if inputs <= 262144 else 2
    return math.ceil(inputs * settings.input_prices[tier] + outputs * settings.output_prices[tier])


def periods():
    day = (now_utc_naive() + _CST).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - _CST, day.replace(day=1) - _CST


def budget_warn_threshold_micros() -> int:
    return int(settings.monthly_budget_yuan * settings.budget_warn_ratio * 1_000_000)


def is_budget_warn_active(db=None) -> bool:
    if settings.monthly_budget_yuan <= 0:
        return False
    _, month = periods()
    if db is not None:
        spent = db.query(func.sum(ModelCall.cost_micros)).filter(ModelCall.started_at >= month).scalar() or 0
        return spent >= budget_warn_threshold_micros()
    with SessionLocal() as local_db:
        spent = local_db.query(func.sum(ModelCall.cost_micros)).filter(ModelCall.started_at >= month).scalar() or 0
        return spent >= budget_warn_threshold_micros()


def _maybe_warn_budget(spent_micros: int) -> None:
    global _last_warn_ts
    threshold = budget_warn_threshold_micros()
    if settings.monthly_budget_yuan <= 0 or spent_micros < threshold:
        return
    now_mono = time.monotonic()
    with _warn_lock:
        if now_mono - _last_warn_ts < 300:
            return
        _last_warn_ts = now_mono
    spent_yuan = round(spent_micros / 1_000_000, 4)
    logging.getLogger("uvicorn.error").warning(
        "budget_warn threshold_ratio=%.2f spent_yuan=%.4f budget_yuan=%.2f",
        settings.budget_warn_ratio, spent_yuan, settings.monthly_budget_yuan,
    )
    if settings.alert_webhook_url:
        try:
            httpx.post(
                settings.alert_webhook_url,
                json={
                    "event": "wardrobe_budget_warn",
                    "spent_yuan": spent_yuan,
                    "budget_yuan": settings.monthly_budget_yuan,
                    "ratio": round(spent_yuan / settings.monthly_budget_yuan, 4),
                },
                timeout=3.0,
            )
        except Exception:
            pass


def _reserve(uid: int, feature: str, amount: int):
    day, month = periods()
    with SessionLocal() as db:
        # 短写事务在联网前提交，避免将模型延迟带入其他用户的事务。
        db.execute(text("BEGIN IMMEDIATE"))
        daily = db.query(ModelCall).filter(ModelCall.user_id == uid, ModelCall.started_at >= day).count()
        if daily >= settings.daily_calls_per_user:
            raise BizError("DAILY_LIMIT", "今日分析额度已用完，明天再试", 429)
        spent = db.query(func.sum(ModelCall.cost_micros)).filter(ModelCall.started_at >= month).scalar() or 0
        if spent + amount > int(settings.monthly_budget_yuan * 1_000_000):
            raise BizError("BUDGET_LIMIT", "本月内测预算已用完，仍可查看历史记录", 429)
        projected = spent + amount
        call = ModelCall(user_id=uid, feature=feature, model=settings.llm_model, cost_micros=amount)
        db.add(call)
        db.commit()
    _maybe_warn_budget(projected)
    return call


@contextmanager
def meter(uid: int, feature: str, messages: list[dict]):
    # 对限长的文字、1600px 以内图片和输出预留费用。实际结算依据供应商 usage。
    parts = [p for m in messages for p in
             (m["content"] if isinstance(m["content"], list) else [{"text": m["content"]}])]
    inputs = 512 + sum(8192 if "image_url" in p else len(p["text"].encode()) + 32 for p in parts)
    if inputs > 256_000:
        raise BizError("INPUT_LIMIT", "上下文过长，请减少图片或新建鉴款", 400)
    if not _slots.acquire(blocking=False):
        raise BizError("BUSY", "分析人数较多，请稍后再试", 429, True)
    try:
        call = _reserve(uid, feature, price_micros(inputs, settings.max_output_tokens))
        call.state = "failed"
        t0 = time.monotonic()
        try:
            yield call
            call.state = "ok"
        except BizError as exc:
            call.error_code = exc.code[:64]
            raise
        except Exception as exc:
            call.error_code = type(exc).__name__[:64]
            raise
        finally:
            call.latency_ms = max(0, int((time.monotonic() - t0) * 1000))
            if call.input_tokens is not None and call.output_tokens is not None:
                call.cost_micros = price_micros(call.input_tokens, call.output_tokens)
            else:
                call.state += "_unconfirmed"
                logging.getLogger("uvicorn.error").warning("model usage unknown call=%d", call.id)
            with SessionLocal() as db:
                db.add(call)
                db.commit()
                _, month = periods()
                spent = db.query(func.sum(ModelCall.cost_micros)).filter(ModelCall.started_at >= month).scalar() or 0
            _maybe_warn_budget(spent)
    finally:
        _slots.release()


from collections import deque

_http_lock = threading.Lock()
_http_samples: deque[tuple[float, str, int, float]] = deque(maxlen=500)


def record_http_sample(route: str, status: int, elapsed_ms: float) -> None:
    with _http_lock:
        _http_samples.append((time.monotonic(), route, status, round(elapsed_ms, 2)))


def get_http_metrics() -> dict:
    with _http_lock:
        samples = list(_http_samples)
    if not samples:
        return {"window_requests": 0, "error_5xx": 0, "p50_ms": None, "p95_ms": None}
    latencies = sorted(s[3] for s in samples)
    n = len(latencies)
    return {
        "window_requests": n,
        "error_5xx": sum(1 for s in samples if s[2] >= 500),
        "p50_ms": latencies[min(n - 1, max(0, math.ceil(n * 0.5) - 1))],
        "p95_ms": latencies[min(n - 1, max(0, math.ceil(n * 0.95) - 1))],
    }
