from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..config import settings
from ..errors import BizError
from ..models import ConsultMessage, ConsultSession, UploadedImage, WardrobeItem
from . import llm_agent, mock_agent

_UPPER = {"top", "outer", "dress"}
_LOWER = {"bottom", "dress"}

_VERDICTS = {
    "single": {"buy", "caution", "run"},
    "pk": {"buy", "caution", "all_run"},
    "verify_arrival": {"keep", "return", "caution"},
    "rescue": {"rescue_ok", "declutter", "caution"},
}


def _agent():
    return mock_agent if settings.use_mock else llm_agent


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dedupe(seq: list) -> list:
    out: list = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def _effective_items(db: Session, user_id: int) -> list[WardrobeItem]:
    return (
        db.query(WardrobeItem)
        .filter(WardrobeItem.user_id == user_id, WardrobeItem.status.in_(["active", "idle"]))
        .all()
    )


def _item_min(item: WardrobeItem) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "image_url": item.image_url,
        "category": item.category,
        "color": item.color,
        "status": item.status,
    }


def _sanitize_wardrobe_match(db: Session, user_id: int, model: dict) -> dict:
    items = _effective_items(db, user_id)
    ids = {i.id for i in items}
    cats = {i.category for i in items}
    status = model.get("wardrobe_match_status", "matched")

    if len(items) < 2 or not (cats & _UPPER) or not (cats & _LOWER):
        return {"status": "insufficient_data", "matched_items": [], "clash_items": [], "styling_tips": []}

    matched_ids = _dedupe(
        [i for i in model.get("matched_item_ids", []) if isinstance(i, int) and not isinstance(i, bool) and i in ids]
    )
    clash_ids = _dedupe(
        [i for i in model.get("clash_item_ids", []) if isinstance(i, int) and not isinstance(i, bool) and i in ids]
    )
    clash_ids = [i for i in clash_ids if i not in matched_ids]
    by_id = {i.id: i for i in items}

    if status == "matched" and not matched_ids and not clash_ids:
        status = "orphan"

    return {
        "status": status,
        "matched_items": [_item_min(by_id[i]) for i in matched_ids],
        "clash_items": [_item_min(by_id[i]) for i in clash_ids],
        "styling_tips": model.get("styling_tips", []),
    }


def _validate_verdict(mode: str, verdict: str, request_id: str | None = None) -> None:
    allowed = _VERDICTS.get(mode)
    if allowed is None or verdict not in allowed:
        raise BizError(
            "INVALID_MODEL_OUTPUT", f"模型返回了非法结论：{verdict}", status_code=502, retryable=True, request_id=request_id
        )


def _assemble_card(db: Session, user_id: int, model: dict, mode: str, request_id: str | None = None) -> dict:
    _validate_verdict(mode, model.get("verdict"), request_id)
    pk = model.get("pk_comparison")
    if mode == "pk" and not pk:
        raise BizError("INVALID_MODEL_OUTPUT", "PK 模式缺少 pk_comparison", status_code=502, retryable=True, request_id=request_id)
    if mode == "pk" and model.get("verdict") == "all_run" and pk and pk.get("winner_candidate_id") is not None:
        raise BizError("INVALID_MODEL_OUTPUT", "all_run 时 winner_candidate_id 必须为 null", status_code=502, retryable=True, request_id=request_id)
    return {
        "mode": mode,
        "verdict": model["verdict"],
        "one_liner": model.get("one_liner", ""),
        "dust_prob": model.get("dust_prob"),
        "detected_price_fen": model.get("detected_price_fen"),
        "evidence_quality": model.get("evidence_quality", "high"),
        "missing_evidence": model.get("missing_evidence", []),
        "size_advice": model.get("size_advice"),
        "deception_radar": model.get("deception_radar", []),
        "wardrobe_match": _sanitize_wardrobe_match(db, user_id, model),
        "pk_comparison": pk,
        "suggested_pitfalls": model.get("suggested_pitfalls", []),
    }


def _resolve_candidates(db: Session, user_id: int, candidates: list[dict]) -> tuple[list[dict], dict, dict]:
    image_urls: dict = {}
    resolved: list[dict] = []
    for c in candidates:
        urls = []
        for iid in c["image_ids"]:
            img = db.query(UploadedImage).filter(
                UploadedImage.image_id == iid, UploadedImage.user_id == user_id
            ).first()
            if not img:
                raise BizError("IMAGE_NOT_FOUND", f"图片 {iid} 不存在", status_code=404)
            urls.append(img.image_url)
        image_urls[c["candidate_id"]] = urls[0] if urls else ""
        resolved.append({**c, "_image_urls": urls})
    return resolved, image_urls, {c["candidate_id"]: c.get("note", "") for c in resolved}


def _validate_mode_payload(mode: str, candidates: list[dict], wardrobe_item_id: int | None) -> None:
    if mode == "single":
        ok = len(candidates) == 1 and candidates[0]["candidate_id"] == "A" and 1 <= len(candidates[0]["image_ids"]) <= 4
    elif mode == "pk":
        ids = [c["candidate_id"] for c in candidates]
        ok = (
            2 <= len(candidates) <= 3
            and set(ids) <= {"A", "B", "C"}
            and len(set(ids)) == len(ids)
            and all(1 <= len(c["image_ids"]) <= 3 for c in candidates)
        )
    elif mode == "rescue":
        has_item = wardrobe_item_id is not None
        has_candidate = len(candidates) == 1 and len(candidates[0]["image_ids"]) == 1
        ok = has_item != has_candidate
    else:
        ok = False
    if not ok:
        raise BizError("INVALID_INPUT", f"mode={mode} 的候选参数不满足约束", status_code=400)


def _extract_candidate_cards(s: ConsultSession) -> list[dict]:
    inp = s.input_payload_json or {}
    cards: list[dict] = []
    if s.mode == "verify_arrival":
        orig = inp.get("original_image_url")
        if orig:
            cards.append({"candidate_id": "原款", "image_urls": [orig], "note": "待核验单品", "price_fen": None})
        tryons = inp.get("tryon_image_urls") or []
        if tryons:
            cards.append({"candidate_id": "实拍", "image_urls": tryons, "note": "到货试穿/细节", "price_fen": None})
        return cards

    img_map = inp.get("candidate_image_urls") or {}
    for c in inp.get("candidates") or []:
        cid = c.get("candidate_id", "A")
        urls = c.get("_image_urls") or ([img_map[cid]] if img_map.get(cid) else [])
        if urls:
            cards.append(
                {
                    "candidate_id": cid,
                    "image_urls": urls,
                    "note": c.get("note") or "",
                    "price_fen": c.get("price_fen"),
                }
            )
    if not cards and s.cover_image_url:
        cards.append({"candidate_id": "A", "image_urls": [s.cover_image_url], "note": s.title or "", "price_fen": None})
    return cards


def _serialize_session(s: ConsultSession, messages: list[ConsultMessage] | None = None) -> dict:
    data = {
        "id": s.id,
        "request_id": s.request_id,
        "mode": s.mode,
        "persona": s.persona,
        "title": s.title,
        "cover_image_url": s.cover_image_url,
        "candidate_cards": _extract_candidate_cards(s),
        "decision_status": s.decision_status,
        "version": s.version,
        "verdict_revision": s.verdict_revision,
        "verdict_card": s.verdict_card_json,
        "target_item_id": s.target_item_id,
        "parent_session_id": s.parent_session_id,
        "decided_at": _iso(s.decided_at),
        "created_at": _iso(s.created_at),
        "updated_at": _iso(s.updated_at),
    }
    if messages is not None:
        data["messages"] = [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "image_urls": m.image_urls_json,
                "verdict_revision_after": m.verdict_revision_after,
                "created_at": _iso(m.created_at),
            }
            for m in messages
        ]
    return data


def _candidate_dicts(candidates) -> list[dict]:
    return [c.model_dump() if hasattr(c, "model_dump") else dict(c) for c in candidates]


def create_analysis(db: Session, user_id: int, payload) -> dict:
    existing = (
        db.query(ConsultSession)
        .filter(ConsultSession.user_id == user_id, ConsultSession.request_id == payload.request_id)
        .first()
    )
    if existing:
        return _serialize_session(existing)

    cands = _candidate_dicts(payload.candidates)
    wardrobe_item_id = payload.wardrobe_item_id

    _validate_mode_payload(payload.mode, cands, wardrobe_item_id)

    if payload.mode == "rescue" and wardrobe_item_id is not None:
        item = db.query(WardrobeItem).filter(
            WardrobeItem.id == wardrobe_item_id, WardrobeItem.user_id == user_id
        ).first()
        if not item:
            raise BizError("ITEM_NOT_FOUND", "衣橱单品不存在", status_code=404)
        if item.status not in ("idle", "active"):
            raise BizError("INVALID_ITEM_STATE", "该单品当前不可盘活", status_code=409)
        cands = [
            {
                "candidate_id": "A",
                "image_ids": [item.image_id] if item.image_id else [],
                "note": item.name,
                "price_fen": item.paid_price_fen,
            }
        ]

    cands, image_urls, notes = _resolve_candidates(db, user_id, cands)
    model = _agent().analyze(
        db=db,
        user_id=user_id,
        mode=payload.mode,
        persona=payload.persona,
        candidates=cands,
        wardrobe_item_id=wardrobe_item_id,
        note=payload.note,
        request_id=payload.request_id,
    )
    card = _assemble_card(db, user_id, model, payload.mode, payload.request_id)

    title = payload.note or notes.get(cands[0]["candidate_id"], "") or (
        {"single": "单件鉴款", "pk": "多款 PK", "rescue": "旧衣盘活"}[payload.mode]
    )
    cover = image_urls.get(cands[0]["candidate_id"], "")

    session = ConsultSession(
        user_id=user_id,
        request_id=payload.request_id,
        mode=payload.mode,
        persona=payload.persona,
        title=title,
        cover_image_url=cover,
        input_payload_json={
            "request_id": payload.request_id,
            "mode": payload.mode,
            "persona": payload.persona,
            "candidates": cands,
            "candidate_meta": model.get("candidate_meta", {}),
            "candidate_image_urls": image_urls,
            "wardrobe_item_id": wardrobe_item_id,
            "quick_tags": payload.quick_tags,
            "note": payload.note,
        },
        verdict_card_json=card,
        verdict_revision=1,
        decision_status="pending",
        version=1,
        target_item_id=wardrobe_item_id if payload.mode == "rescue" else None,
    )
    db.add(session)
    db.flush()
    db.add(
        ConsultMessage(
            session_id=session.id,
            role="user",
            content=(" ".join(payload.quick_tags) + " " + payload.note).strip(),
            image_urls_json=list(image_urls.values()),
        )
    )
    db.add(
        ConsultMessage(
            session_id=session.id,
            role="assistant",
            content=card["one_liner"],
            verdict_revision_after=1,
        )
    )
    db.commit()
    return _serialize_session(session)


def create_verify_arrival(db: Session, user_id: int, payload) -> dict:
    item = db.query(WardrobeItem).filter(
        WardrobeItem.id == payload.wardrobe_item_id, WardrobeItem.user_id == user_id
    ).first()
    if not item:
        raise BizError("ITEM_NOT_FOUND", "衣橱单品不存在", status_code=404)
    if item.status not in ("pending_verify", "active"):
        raise BizError("INVALID_ITEM_STATE", "该单品当前不可发起到货终审", status_code=409)

    if not 1 <= len(payload.tryon_image_ids) <= 2:
        raise BizError("INVALID_INPUT", "到货终审需 1~2 张试穿图", status_code=400)
    tryon_urls = []
    for iid in payload.tryon_image_ids:
        img = db.query(UploadedImage).filter(
            UploadedImage.image_id == iid, UploadedImage.user_id == user_id
        ).first()
        if not img:
            raise BizError("IMAGE_NOT_FOUND", f"图片 {iid} 不存在", status_code=404)
        tryon_urls.append(img.image_url)

    model = _agent().analyze(
        db=db,
        user_id=user_id,
        mode="verify_arrival",
        persona=payload.persona,
        candidates=[],
        wardrobe_item_id=item.id,
        note=payload.note,
        request_id=payload.request_id,
    )
    card = _assemble_card(db, user_id, model, "verify_arrival", payload.request_id)

    session = ConsultSession(
        user_id=user_id,
        request_id=payload.request_id,
        mode="verify_arrival",
        persona=payload.persona,
        title=f"{item.name} 到货终审",
        cover_image_url=item.image_url,
        input_payload_json={
            "request_id": payload.request_id,
            "wardrobe_item_id": item.id,
            "tryon_image_ids": payload.tryon_image_ids,
            "persona": payload.persona,
            "note": payload.note,
        },
        verdict_card_json=card,
        verdict_revision=1,
        decision_status="pending",
        version=1,
        target_item_id=item.id,
        parent_session_id=item.source_session_id,
    )
    db.add(session)
    db.flush()
    db.add(
        ConsultMessage(
            session_id=session.id,
            role="user",
            content=payload.note or "到货试穿核验",
            image_urls_json=tryon_urls,
        )
    )
    db.add(
        ConsultMessage(
            session_id=session.id,
            role="assistant",
            content=card["one_liner"],
            verdict_revision_after=1,
        )
    )
    db.commit()
    return _serialize_session(session)


def followup(db: Session, user_id: int, session_id: int, payload) -> dict:
    session = db.query(ConsultSession).filter(
        ConsultSession.id == session_id, ConsultSession.user_id == user_id
    ).first()
    if not session:
        raise BizError("SESSION_NOT_FOUND", "会话不存在", status_code=404)
    if session.version != payload.expected_version:
        raise BizError(
            "VERSION_CONFLICT",
            "会话已被更新，请刷新后重试",
            status_code=409,
            details={"current_version": session.version},
        )

    image_urls = []
    for iid in payload.image_ids:
        img = db.query(UploadedImage).filter(
            UploadedImage.image_id == iid, UploadedImage.user_id == user_id
        ).first()
        if not img:
            raise BizError("IMAGE_NOT_FOUND", f"图片 {iid} 不存在", status_code=404)
        image_urls.append(img.image_url)

    db.add(
        ConsultMessage(
            session_id=session.id,
            role="user",
            content=payload.content,
            image_urls_json=image_urls,
        )
    )

    if session.decision_status != "pending":
        reply = "已完成决策，这里补充一点穿搭/洗护建议：优先用常穿主力单品搭配，减少吃灰。"
        updated_card = None
        reasons: list[str] = []
    else:
        reply, updated_card, reasons = _agent().followup(
            db=db, user_id=user_id, session=session, content=payload.content, image_ids=payload.image_ids
        )
        if updated_card is not None:
            if "wardrobe_match" not in updated_card:
                updated_card = _assemble_card(db, user_id, updated_card, session.mode)
            else:
                _validate_verdict(session.mode, updated_card.get("verdict"))
            session.verdict_card_json = updated_card
            session.verdict_revision += 1

    session.version += 1
    db.add(
        ConsultMessage(
            session_id=session.id,
            role="assistant",
            content=reply,
            verdict_revision_after=session.verdict_revision,
        )
    )
    db.commit()
    return {
        "session_id": session.id,
        "version": session.version,
        "reply": reply,
        "updated_verdict_card": updated_card,
        "verdict_revision": session.verdict_revision,
        "change_reasons": reasons,
    }


def get_by_request(db: Session, user_id: int, request_id: str) -> dict:
    session = db.query(ConsultSession).filter(
        ConsultSession.user_id == user_id, ConsultSession.request_id == request_id
    ).first()
    if not session:
        raise BizError("SESSION_NOT_FOUND", "会话不存在", status_code=404)
    return _serialize_session(session)


def get_session(db: Session, user_id: int, session_id: int) -> dict:
    session = db.query(ConsultSession).filter(
        ConsultSession.id == session_id, ConsultSession.user_id == user_id
    ).first()
    if not session:
        raise BizError("SESSION_NOT_FOUND", "会话不存在", status_code=404)
    messages = (
        db.query(ConsultMessage)
        .filter(ConsultMessage.session_id == session.id)
        .order_by(ConsultMessage.id)
        .all()
    )
    return _serialize_session(session, messages)


def list_sessions(db: Session, user_id: int) -> list[dict]:
    sessions = (
        db.query(ConsultSession)
        .filter(ConsultSession.user_id == user_id)
        .order_by(ConsultSession.id.desc())
        .all()
    )
    return [_serialize_session(s) for s in sessions]
