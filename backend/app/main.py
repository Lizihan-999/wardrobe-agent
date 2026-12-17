from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import logging
import time

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from . import mcp_server
from .config import settings
from .database import SessionLocal, init_db
from .errors import install_error_handlers
from .models import WardrobeItem
from .seed import seed_demo_data
from .services.metering import record_http_sample
from .routers import account, consult, health, profile, upload, wardrobe


# 微信凭据通过查询参数交换，禁用第三方客户端的请求 URL 和调试日志。
for logger in ("httpx", "httpcore", "openai"):
    logging.getLogger(logger).setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.user_locks = {}
    if not settings.demo_mode:
        settings.beta_data_dir.mkdir(parents=True, exist_ok=True)
    Path(settings.uploads_dir).mkdir(parents=True, exist_ok=True)
    init_db()
    if settings.demo_mode and settings.seed_demo_data:
        db = SessionLocal()
        try:
            if db.query(WardrobeItem).count() == 0:
                seed_demo_data(db)
        finally:
            db.close()
    yield


app = FastAPI(title="买前拔草 & 防吃灰买手 Agent", version="2.1", lifespan=lifespan,
              openapi_url="/openapi.json" if settings.demo_mode else None)
install_error_handlers(app)

if settings.demo_mode:
    # Only bundled demo assets are public. User media goes through the owner check.
    app.mount("/uploads/demo", StaticFiles(directory=str(Path(settings.uploads_dir) / "demo"),
                                         check_dir=False), name="samples")


@app.middleware("http")
async def monitor(request: Request, call_next):
    start = time.monotonic()
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    elapsed = time.monotonic() - start
    route_path = getattr(request.scope.get("route"), "path", "other")
    record_http_sample(route_path, response.status_code, elapsed * 1000)
    if response.status_code >= 400 or elapsed >= 10:
        logging.getLogger("uvicorn.error").warning(
            "http route=%s status=%d seconds=%.2f",
            route_path, response.status_code, elapsed,
        )
    return response


app.include_router(account.router)
app.include_router(health.router)
app.include_router(upload.router)
app.include_router(profile.router)
app.include_router(wardrobe.router)
app.include_router(consult.router)
app.include_router(mcp_server.router)
