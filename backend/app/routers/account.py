"""微信内测登录。凭据仅在服务端交换，不向客户端发送 openid 或 session_key。"""
from datetime import timedelta
import logging
from pathlib import Path
import secrets

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import digest, get_current_user_id, get_db
from ..errors import BizError
from ..models import (
    AppFeedback, ConsultMessage, ConsultSession, Feedback, IdempotencyRecord, LoginSession, Member,
    ModelCall, MultiCropDraft, PitfallRule, SavingRecord, UploadedImage, UserProfile,
    WardrobeItem, now_utc_naive,
)

router = APIRouter(prefix="/api/account", tags=["account"])


class Login(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    invite: str = Field(max_length=128)


def exchange_code(code: str) -> str:
    try:
        response = httpx.get(
            "https://api.weixin.qq.com/sns/jscode2session", timeout=8,
            params={"appid": settings.wx_app_id, "secret": settings.wx_app_secret,
                    "js_code": code, "grant_type": "authorization_code"},
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise BizError("WX_UNAVAILABLE", "微信登录暂不可用，请稍后再试", 503, True) from None
    if not isinstance(data, dict) or data.get("errcode") or not isinstance(data.get("openid"), str) or not data["openid"]:
        raise BizError("WX_LOGIN_FAILED", "微信登录失败，请重新授权", 401)
    return data["openid"]


@router.post("/login")
def login(body: Login, db: Session = Depends(get_db)):
    if settings.demo_mode:
        raise BizError("DEMO_ONLY", "演示模式不使用微信登录", 403)
    if not secrets.compare_digest(body.invite.encode(), settings.invite_code.encode()):
        raise BizError("INVITE_REQUIRED", "内测邀请码不正确", 403)
    identity = digest(settings.wx_app_id + ":" + exchange_code(body.code))
    db.execute(text("BEGIN IMMEDIATE"))
    member = db.query(Member).filter_by(identity_hash=identity).first()
    if member is None:
        if db.query(Member).count() >= settings.max_members:
            raise BizError("BETA_FULL", "本轮内测名额已满", 403)
        member = Member(identity_hash=identity)
        db.add(member)
        db.flush()
    raw = secrets.token_urlsafe(32)
    now = now_utc_naive()
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    db.add(LoginSession(user_id=member.id, token_hash=digest(raw),
                        expires_at=now + timedelta(hours=settings.session_hours)))
    db.commit()
    return {"token": raw, "expires_in": settings.session_hours * 3600}


@router.post("/logout")
def logout(request: Request, uid: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    if not settings.demo_mode:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == request.state.token_hash))
        db.commit()
    return {"ok": True}


class AppFeedbackCreate(BaseModel):
    category: str = Field(default="suggestion", pattern="^(suggestion|bug|accuracy|other)$")
    content: str = Field(min_length=1, max_length=1000)
    contact: str = Field(default="", max_length=128)


@router.get("/export")
def export_my_data(uid: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    profile = db.get(UserProfile, uid)
    wardrobe = db.scalars(select(WardrobeItem).where(WardrobeItem.user_id == uid).order_by(WardrobeItem.id)).all()
    pitfalls = db.scalars(select(PitfallRule).where(PitfallRule.user_id == uid).order_by(PitfallRule.id)).all()
    savings = db.scalars(select(SavingRecord).where(SavingRecord.user_id == uid).order_by(SavingRecord.id)).all()
    sessions = db.scalars(select(ConsultSession).where(ConsultSession.user_id == uid).order_by(ConsultSession.id)).all()
    sids = [s.id for s in sessions]
    messages = (
        db.scalars(select(ConsultMessage).where(ConsultMessage.session_id.in_(sids)).order_by(ConsultMessage.id)).all()
        if sids else []
    )
    images = db.scalars(
        select(UploadedImage).where(UploadedImage.user_id == uid).order_by(UploadedImage.created_at, UploadedImage.image_id)
    ).all()
    feedbacks = db.scalars(select(AppFeedback).where(AppFeedback.user_id == uid).order_by(AppFeedback.id)).all()
    return {
        "exported_at": now_utc_naive().isoformat(),
        "profile": None if not profile else {
            "height_cm": profile.height_cm,
            "weight_kg": profile.weight_kg,
            "skin_tone": profile.skin_tone,
            "body_traits": profile.body_traits_json or [],
            "lifestyle_prefs": profile.lifestyle_prefs_json or [],
            "top_benchmark": profile.top_benchmark_json or {},
            "bottom_benchmark": profile.bottom_benchmark_json or {},
            "default_persona": profile.default_persona,
        },
        "wardrobe_items": [
            {"id": w.id, "name": w.name, "category": w.category, "color": w.color,
             "status": w.status, "paid_price_fen": w.paid_price_fen, "created_at": w.created_at.isoformat()}
            for w in wardrobe
        ],
        "pitfall_rules": [
            {"id": p.id, "rule_text": p.rule_text, "source": p.source, "is_active": p.is_active}
            for p in pitfalls
        ],
        "saving_records": [
            {"id": r.id, "record_type": r.record_type, "item_title": r.item_title,
             "amount_fen": r.amount_fen, "reason": r.reason, "created_at": r.created_at.isoformat()}
            for r in savings
        ],
        "consult_sessions": [
            {"id": s.id, "mode": s.mode, "decision_status": s.decision_status,
             "verdict_card": s.verdict_card_json, "created_at": s.created_at.isoformat()}
            for s in sessions
        ],
        "consult_messages": [
            {"id": m.id, "session_id": m.session_id, "role": m.role,
             "content": m.content, "created_at": m.created_at.isoformat()}
            for m in messages
        ],
        "uploaded_images": [
            {"image_id": img.image_id, "width": img.width, "height": img.height,
             "file_size": img.file_size, "created_at": img.created_at.isoformat()}
            for img in images
        ],
        "feedbacks": [
            {"id": f.id, "category": f.category, "content": f.content, "created_at": f.created_at.isoformat()}
            for f in feedbacks
        ],
    }


@router.post("/feedback")
def submit_feedback(body: AppFeedbackCreate, uid: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    row = AppFeedback(
        user_id=uid,
        category=body.category,
        content=body.content.strip(),
        contact=body.contact.strip(),
    )
    db.add(row)
    db.commit()
    return {"ok": True, "id": row.id}


@router.delete("/me")
def forget(uid: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    if settings.demo_mode:
        raise BizError("DEMO_ONLY", "演示库不提供注销操作", 403)
    db.execute(text("BEGIN IMMEDIATE"))
    paths = db.scalars(select(UploadedImage.storage_path).where(UploadedImage.user_id == uid)).all()
    sessions = select(ConsultSession.id).where(ConsultSession.user_id == uid)
    for cls in (ConsultMessage, Feedback):
        db.execute(delete(cls).where(cls.session_id.in_(sessions)))
    for cls in (SavingRecord, IdempotencyRecord, PitfallRule, MultiCropDraft, WardrobeItem,
                ConsultSession, UserProfile, UploadedImage, LoginSession, AppFeedback):
        db.execute(delete(cls).where(cls.user_id == uid))
    # Keep only anonymous billing totals so erasure cannot reset the shared monthly budget.
    db.execute(update(ModelCall).where(ModelCall.user_id == uid).values(user_id=None))
    db.execute(delete(Member).where(Member.id == uid))
    db.commit()
    root = Path(settings.uploads_dir).resolve()
    pending = 0
    for rel in paths:
        try:
            file = (root / rel).resolve()
            if not file.is_relative_to(root):
                raise ValueError("unsafe media path")
            file.unlink(missing_ok=True)
        except (ValueError, OSError):
            pending += 1
    if pending:
        logging.getLogger("uvicorn.error").error("orphan media awaiting cleanup count=%d", pending)
    return {"deleted": True, "pending_files": pending}
