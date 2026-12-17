from __future__ import annotations

from fastapi import APIRouter, Header, Request

from ..config import settings
from ..errors import BizError
from ..services.metering import get_http_metrics, is_budget_warn_active

router = APIRouter(tags=["health"])


@router.get("/api/health")
def health():
    return {"status": "ok", "demo_mode": settings.demo_mode, "version": "2.1", "model": None if settings.demo_mode else settings.llm_model}


@router.get("/api/health/metrics")
def health_metrics(request: Request, authorization: str = Header(default="")):
    expected = settings.metrics_bearer_token.strip()
    if expected:
        if authorization != f"Bearer {expected}":
            raise BizError("UNAUTHORIZED", "缺少或无效的监控访问凭证", status_code=401)
    elif not settings.demo_mode:
        host = request.client.host if request.client else ""
        if host not in ("127.0.0.1", "::1", "testclient"):
            raise BizError("FORBIDDEN", "仅允许本机读取监控指标", status_code=403)
    return {
        "status": "ok",
        "demo_mode": settings.demo_mode,
        "version": "2.1",
        "http": get_http_metrics(),
        "budget_warn_80pct": is_budget_warn_active(),
    }
