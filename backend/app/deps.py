from __future__ import annotations

from fastapi import Header
from sqlalchemy.orm import Session

from .database import SessionLocal
from .errors import BizError


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user_id(x_user_id: str = Header(default="1", alias="X-User-Id")) -> int:
    try:
        uid = int(x_user_id)
    except (TypeError, ValueError):
        raise BizError("INVALID_USER", "X-User-Id 必须为正整数", status_code=400) from None
    if uid <= 0:
        raise BizError("INVALID_USER", "X-User-Id 必须为正整数", status_code=400)
    return uid
