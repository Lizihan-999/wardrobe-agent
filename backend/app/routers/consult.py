from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import get_current_user_id, get_db
from ..errors import BizError
from ..schemas.consult import AnalyzeRequest, DecisionRequest, FeedbackRequest, FollowupRequest, VerifyArrivalRequest
from ..services import consult_service, decision_service

router = APIRouter(tags=["consult"])


@router.post("/api/consult/analyze")
def analyze(body: AnalyzeRequest, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return consult_service.create_analysis(db, user_id, body)


@router.post("/api/consult/verify-arrival")
def verify_arrival(body: VerifyArrivalRequest, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return consult_service.create_verify_arrival(db, user_id, body)


@router.get("/api/consult/demo-samples")
def get_demo_samples():
    if not settings.demo_mode:
        raise BizError("NOT_FOUND", "内测不提供演示样衣", status_code=404)
    return {
        "single_samples": [
            {
                "key": "mohair_trap",
                "label": "🔥 拔草样衣：落肩粗针毛衣",
                "image_urls": ["/uploads/demo/sweater_mohair.jpg"],
                "note": "网红韩系紫粉重度落肩粗针毛衣，含腈纶混纺",
                "price": "329",
                "tags": ["挂拍看值不值", "懒得打理怕吃灰"],
            },
            {
                "key": "pleated_good",
                "label": "✨ 种草样衣：高腰百褶A字裙",
                "image_urls": ["/uploads/demo/skirt_pleated.jpg"],
                "note": "深藏青高腰垂感百褶A字半身裙，西装抗皱料",
                "price": "249",
                "tags": ["通勤穿", "想要基础百搭款"],
            },
        ],
        "pk_sample": {
            "label": "⚖️ 装填春装通勤外套 3 选 1 实拍组",
            "note": "早晚温差通勤穿，想修饰肩线且免熨烫好打理",
            "tags": ["通勤穿", "懒得打理怕吃灰"],
            "slots": [
                {"id": "A", "image_urls": ["/uploads/demo/jacket_grey.jpg"], "note": "浅灰立领短夹克", "price": "359"},
                {"id": "B", "image_urls": ["/uploads/demo/jacket_quilted.jpg"], "note": "松石绿菱格纹正肩夹克", "price": "429"},
                {"id": "C", "image_urls": ["/uploads/demo/jacket_apricot.jpg"], "note": "杏色薄软易皱衬衫外套", "price": "269"},
            ],
        },
        "multi_flatlay": {
            "label": "🧩 装填 3 件换季衣物平铺实拍合照",
            "image_url": "/uploads/demo/flatlay_3items.jpg",
            "note": "换季整理平铺合照：T恤 + 阔腿裤 + 直筒半裙",
        },
    }


@router.get("/api/consult/by-request/{request_id}")
def by_request(request_id: str, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return consult_service.get_by_request(db, user_id, request_id)


@router.get("/api/consult")
def list_sessions(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return consult_service.list_sessions(db, user_id)


@router.get("/api/consult/{session_id}")
def get_session(session_id: int, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    return consult_service.get_session(db, user_id, session_id)


@router.put("/api/consult/{session_id}/feedback")
def feedback(session_id: int, body: FeedbackRequest, user_id: int = Depends(get_current_user_id),
             db: Session = Depends(get_db)):
    return consult_service.save_feedback(db, user_id, session_id, body.helpful)


@router.post("/api/consult/{session_id}/followup")
def followup(
    session_id: int,
    body: FollowupRequest,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    return consult_service.followup(db, user_id, session_id, body)


@router.post("/api/consult/{session_id}/decision")
def decide(
    session_id: int,
    body: DecisionRequest,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    key = idempotency_key.strip()
    if not key:
        raise BizError("INVALID_INPUT", "缺少 Idempotency-Key 请求头", status_code=400)
    request_hash = hashlib.sha256(
        json.dumps([session_id, body.model_dump()], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return decision_service.execute_decision(user_id, session_id, body, key, request_hash)
