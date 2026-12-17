from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import get_current_user_id, get_db
from ..errors import BizError
from ..models import UploadedImage, WardrobeItem
from ..schemas.wardrobe import AnalyzeMultiRequest, MultiConfirmRequest, UndoReturnRequest, WardrobeItemCreate, WardrobeItemUpdate
from ..services import image_service, llm_agent, mock_agent
from ..services import decision_service

router = APIRouter(tags=["wardrobe"])

def _agent():
    return mock_agent if settings.use_mock else llm_agent


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _item_dict(item: WardrobeItem) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "image_id": item.image_id,
        "image_url": item.image_url,
        "category": item.category,
        "color": item.color,
        "seasons": item.seasons_json or [],
        "tags": item.tags_json or [],
        "care_note": item.care_note,
        "status": item.status,
        "paid_price_fen": item.paid_price_fen,
        "source_session_id": item.source_session_id,
        "candidate_id": item.candidate_id,
        "return_deadline": item.return_deadline,
        "version": item.version,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def _get_item(db: Session, user_id: int, item_id: int) -> WardrobeItem:
    item = db.query(WardrobeItem).filter(WardrobeItem.id == item_id, WardrobeItem.user_id == user_id).first()
    if not item:
        raise BizError("ITEM_NOT_FOUND", "衣橱单品不存在", status_code=404)
    return item


@router.get("/api/wardrobe")
def list_wardrobe(
    status: str | None = None,
    category: str | None = None,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    q = db.query(WardrobeItem).filter(WardrobeItem.user_id == user_id)
    if status:
        q = q.filter(WardrobeItem.status == status)
    if category:
        q = q.filter(WardrobeItem.category == category)
    return [_item_dict(i) for i in q.order_by(WardrobeItem.id.desc()).all()]


@router.post("/api/wardrobe")
def create_wardrobe_item(
    body: WardrobeItemCreate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    img = db.query(UploadedImage).filter(
        UploadedImage.image_id == body.image_id, UploadedImage.user_id == user_id
    ).first()
    if not img:
        raise BizError("IMAGE_NOT_FOUND", "图片不存在", status_code=404)
    item = WardrobeItem(
        user_id=user_id,
        name=body.name,
        image_id=img.image_id,
        image_url=img.image_url,
        category=body.category,
        color=body.color,
        seasons_json=body.seasons,
        tags_json=body.tags,
        care_note=body.care_note,
        status=body.status,
        paid_price_fen=body.paid_price_fen,
        return_deadline=body.return_deadline,
        version=1,
    )
    db.add(item)
    db.commit()
    return _item_dict(item)


@router.post("/api/wardrobe/analyze-multi")
def analyze_multi(
    body: AnalyzeMultiRequest,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    return image_service.create_multi_analysis(user_id, body.image_id, body.note, db, _agent())


@router.post("/api/wardrobe/multi/confirm")
def confirm_multi(
    body: MultiConfirmRequest,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    if not body.draft_ids:
        raise BizError("INVALID_INPUT", "draft_ids 不能为空", status_code=400)
    return image_service.confirm_multi_drafts(user_id, body.draft_ids, db, overrides=body.overrides)


@router.get("/api/wardrobe/{item_id}")
def get_wardrobe_item(item_id: int, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return _item_dict(_get_item(db, user_id, item_id))


@router.put("/api/wardrobe/{item_id}")
def update_wardrobe_item(
    item_id: int,
    body: WardrobeItemUpdate,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    item = _get_item(db, user_id, item_id)
    data = body.model_dump(exclude_unset=True)
    scalar_fields = ("name", "category", "color", "care_note", "status", "paid_price_fen", "return_deadline")
    for field in scalar_fields:
        if field in data:
            setattr(item, field, data[field])
    if data.get("seasons") is not None:
        item.seasons_json = data["seasons"]
    if data.get("tags") is not None:
        item.tags_json = data["tags"]
    item.version += 1
    item.updated_at = _now()
    db.commit()
    return _item_dict(item)


@router.post("/api/wardrobe/{item_id}/undo-return")
def undo_return(
    item_id: int,
    body: UndoReturnRequest,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    key = idempotency_key.strip()
    if not key:
        raise BizError("INVALID_INPUT", "缺少 Idempotency-Key 请求头", status_code=400)
    request_hash = hashlib.sha256(json.dumps([item_id, body.model_dump()], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return decision_service.undo_return(user_id, item_id, body.expected_item_version, key, request_hash)
