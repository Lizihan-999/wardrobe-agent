from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import get_current_user_id, get_db
from ..errors import BizError
from ..models import PitfallRule, SavingRecord, UserProfile
from ..schemas.profile import PitfallRuleCreate, PitfallRuleUpdate, ProfileUpdate, SavingRecordCreate
from ..services import image_service, llm_agent, mock_agent
from ..services.decision_service import normalize_rule_key

router = APIRouter(tags=["profile"])


def _agent():
    return mock_agent if settings.use_mock else llm_agent


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_or_create_profile(db: Session, user_id: int) -> UserProfile:
    profile = db.get(UserProfile, user_id)
    if not profile:
        from sqlalchemy.dialects.sqlite import insert
        db.execute(insert(UserProfile).values(user_id=user_id).on_conflict_do_nothing())
        db.commit()
        profile = db.get(UserProfile, user_id)
    return profile


def _profile_dict(profile: UserProfile) -> dict:
    return {
        "user_id": profile.user_id,
        "height_cm": profile.height_cm,
        "weight_kg": profile.weight_kg,
        "skin_tone": profile.skin_tone,
        "body_traits": profile.body_traits_json or [],
        "lifestyle_prefs": profile.lifestyle_prefs_json or [],
        "top_benchmark": profile.top_benchmark_json or {},
        "bottom_benchmark": profile.bottom_benchmark_json or {},
        "default_persona": profile.default_persona,
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
    }


def _rule_dict(r: PitfallRule) -> dict:
    return {
        "id": r.id,
        "rule_key": r.rule_key,
        "rule_text": r.rule_text,
        "source": r.source,
        "source_session_id": r.source_session_id,
        "is_active": r.is_active,
        "deleted_at": r.deleted_at.isoformat() if r.deleted_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _record_dict(r: SavingRecord) -> dict:
    return {
        "id": r.id,
        "item_title": r.item_title,
        "image_url": r.image_url,
        "amount_fen": r.amount_fen,
        "reason": r.reason,
        "record_type": r.record_type,
        "source": r.source,
        "session_id": r.session_id,
        "wardrobe_item_id": r.wardrobe_item_id,
        "voided_at": r.voided_at.isoformat() if r.voided_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("/api/profile")
def get_profile(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return _profile_dict(get_or_create_profile(db, user_id))


@router.put("/api/profile")
def update_profile(
    body: ProfileUpdate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    profile = get_or_create_profile(db, user_id)
    prev_weight = profile.weight_kg
    prev_top = dict(profile.top_benchmark_json or {})
    prev_bottom = dict(profile.bottom_benchmark_json or {})

    data = body.model_dump(exclude_unset=True)
    for field in ("height_cm", "weight_kg", "skin_tone"):
        if field in data:
            setattr(profile, field, data[field])
    if data.get("default_persona") is not None:
        profile.default_persona = data["default_persona"]
    if "body_traits" in data:
        profile.body_traits_json = data["body_traits"] or []
    if "lifestyle_prefs" in data:
        profile.lifestyle_prefs_json = data["lifestyle_prefs"] or []
    for field, col in (("top_benchmark", "top_benchmark_json"), ("bottom_benchmark", "bottom_benchmark_json")):
        if field in data:
            incoming = data[field]
            if incoming is None:
                setattr(profile, col, {})
            else:
                merged = dict(getattr(profile, col) or {})
                merged.update({k: v for k, v in incoming.items() if v is not None})
                setattr(profile, col, merged)

    now = _now()
    sizing_changed = (
        profile.weight_kg != prev_weight
        or dict(profile.top_benchmark_json or {}) != prev_top
        or dict(profile.bottom_benchmark_json or {}) != prev_bottom
    )
    if sizing_changed:
        profile.sizing_updated_at = now
    profile.updated_at = now
    db.commit()
    return _profile_dict(profile)


@router.post("/api/profile/extract-size-chart")
def extract_size_chart(
    file: UploadFile = File(...),
    target_type: str = Form("top"),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    if target_type not in ("top", "bottom"):
        raise BizError("INVALID_INPUT", "请选择上装或下装")
    data = file.file.read(settings.max_image_bytes + 1)
    image = image_service.process_upload(user_id, file.filename or "sizechart", data, db)
    try:
        preview = _agent().extract_size_chart(db, user_id, image["image_id"], target_type)
        if settings.demo_mode:
            preview["image_id"] = image["image_id"]
        return preview
    finally:
        if not settings.demo_mode:
            image_service.discard_upload(db, user_id, image["image_id"])


@router.get("/api/profile/savings")
def list_savings(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    records = (
        db.query(SavingRecord)
        .filter(SavingRecord.user_id == user_id)
        .order_by(SavingRecord.id.desc())
        .all()
    )
    active = [r for r in records if r.voided_at is None]
    bacao = sum(r.amount_fen or 0 for r in active if r.record_type == "bacao")
    ret = sum(r.amount_fen or 0 for r in active if r.record_type == "return")
    return {
        "total_fen": bacao + ret,
        "bacao_amount_fen": bacao,
        "return_amount_fen": ret,
        "bacao_count": sum(1 for r in active if r.record_type == "bacao"),
        "return_count": sum(1 for r in active if r.record_type == "return"),
        "records": [_record_dict(r) for r in records],
    }


@router.post("/api/profile/savings")
def create_saving(
    body: SavingRecordCreate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    if body.amount_fen is not None and body.amount_fen < 0:
        raise BizError("INVALID_INPUT", "金额必须为非负整数分", status_code=400)
    record = SavingRecord(
        user_id=user_id,
        item_title=body.item_title,
        image_url=body.image_url,
        amount_fen=body.amount_fen,
        reason=body.reason,
        record_type=body.record_type,
        source="manual",
    )
    db.add(record)
    db.commit()
    return _record_dict(record)


@router.post("/api/profile/savings/{record_id}/void")
def void_saving(record_id: int, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    record = db.query(SavingRecord).filter(
        SavingRecord.id == record_id, SavingRecord.user_id == user_id
    ).first()
    if not record:
        raise BizError("NOT_FOUND", "账本记录不存在", status_code=404)
    if record.voided_at is None:
        record.voided_at = _now()
        db.commit()
    return _record_dict(record)


@router.get("/api/profile/pitfall-rules")
def list_pitfall_rules(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    rules = (
        db.query(PitfallRule)
        .filter(PitfallRule.user_id == user_id, PitfallRule.deleted_at.is_(None))
        .order_by(PitfallRule.id)
        .all()
    )
    return [_rule_dict(r) for r in rules]


@router.post("/api/profile/pitfall-rules")
def create_pitfall_rule(
    body: PitfallRuleCreate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    key = normalize_rule_key(body.rule_text)
    if not key:
        raise BizError("INVALID_INPUT", "避雷规则不能为空", status_code=400)
    existing = db.query(PitfallRule).filter(
        PitfallRule.user_id == user_id, PitfallRule.rule_key == key
    ).first()
    if existing:
        if existing.deleted_at is not None:
            existing.deleted_at = None
            existing.is_active = True
            existing.rule_text = body.rule_text
            db.commit()
        return _rule_dict(existing)
    rule = PitfallRule(
        user_id=user_id, rule_key=key, rule_text=body.rule_text, source="manual", is_active=True
    )
    db.add(rule)
    db.commit()
    return _rule_dict(rule)


@router.put("/api/profile/pitfall-rules/{rule_id}")
def update_pitfall_rule(
    rule_id: int,
    body: PitfallRuleUpdate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    rule = db.query(PitfallRule).filter(PitfallRule.id == rule_id, PitfallRule.user_id == user_id).first()
    if not rule:
        raise BizError("NOT_FOUND", "避雷规则不存在", status_code=404)
    rule.is_active = body.is_active
    if body.is_active:
        rule.deleted_at = None
    db.commit()
    return _rule_dict(rule)


@router.delete("/api/profile/pitfall-rules/{rule_id}")
def delete_pitfall_rule(rule_id: int, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    rule = db.query(PitfallRule).filter(PitfallRule.id == rule_id, PitfallRule.user_id == user_id).first()
    if not rule:
        raise BizError("NOT_FOUND", "避雷规则不存在", status_code=404)
    rule.is_active = False
    rule.deleted_at = _now()
    db.commit()
    return _rule_dict(rule)
