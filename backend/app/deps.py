from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator

from fastapi import Header, Request
from starlette.concurrency import run_in_threadpool

from .config import settings
from .database import SessionLocal
from .errors import BizError
from .models import LoginSession, now_utc_naive


def get_db():
    with SessionLocal() as db:
        yield db


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _resolve_session(token_hash: str) -> int:
    with SessionLocal() as db:
        login = db.get(LoginSession, token_hash)
        if not login or login.expires_at <= now_utc_naive():
            raise BizError("LOGIN_REQUIRED", "登录已失效，请重新进入", status_code=401)
        return login.user_id


def _get_user_lock(request: Request, uid: int) -> asyncio.Lock:
    locks = getattr(request.app.state, "user_locks", None)
    if locks is None:
        locks = {}
        request.app.state.user_locks = locks
    return locks.setdefault(uid, asyncio.Lock())


async def get_current_user_id(
    request: Request,
    authorization: str = Header(default=""),
    x_user_id: str = Header(default="1", alias="X-User-Id"),
) -> AsyncIterator[int]:
    if settings.demo_mode:
        if len(x_user_id) > 19 or not x_user_id.isdecimal() or not 0 < int(x_user_id) < 2**63:
            raise BizError("INVALID_USER", "无效演示用户", status_code=400)
        uid = int(x_user_id)
        if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path == "/api/mcp":
            yield uid
            return
        async with _get_user_lock(request, uid):
            yield uid
        return

    kind, _, token = authorization.partition(" ")
    if kind.lower() != "bearer" or not token:
        raise BizError("LOGIN_REQUIRED", "请先微信登录", status_code=401)
    key = digest(token)
    uid = await run_in_threadpool(_resolve_session, key)
    request.state.token_hash = key
    if (request.method in ("GET", "HEAD", "OPTIONS") and request.url.path != "/api/profile") or request.url.path == "/api/mcp":
        yield uid
        return
    # 单进程内测部署。同一用户的写请求排队，避免重试期间重复推理或注销后回写。
    lock = _get_user_lock(request, uid)
    async with lock:
        await run_in_threadpool(_resolve_session, key)
        yield uid
