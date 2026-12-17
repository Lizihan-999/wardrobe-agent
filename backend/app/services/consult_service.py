from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import threading
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..errors import BizError
from ..models import ConsultMessage, ConsultSession, Feedback, UploadedImage, UserProfile, WardrobeItem
from . import llm_agent, mock_agent
from .image_service import uploads_root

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
            "INVALID_MODEL_OUTPUT", "模型返回的建议不适用于本次鉴款，请重试", status_code=502, retryable=True, request_id=request_id
        )


_CM_STR_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?\s*$", re.IGNORECASE)
_ZERO_DELTA_CONTRADICT_WORDS = ("长", "短", "松", "紧", "宽", "窄", "偏大", "偏小", "大", "小", "卡肩")


def validate_card_semantics(model: dict, mode: str, candidates=()) -> str | None:
    """校验模型输出的业务模式枚举与 PK 候选完整性及胜出单款结论自洽性契约。"""
    allowed = _VERDICTS.get(mode)
    verdict = model.get("verdict")
    if allowed is None or verdict not in allowed:
        return f"mode={mode} 时 verdict 只能为 {sorted(allowed or [])}，当前为 {verdict!r}"
    if mode == "pk":
        pk = model.get("pk_comparison")
        if not pk or not isinstance(pk, dict):
            return "PK 模式必须提供非空的 pk_comparison 对象"
        ids = {c["candidate_id"] for c in candidates}
        raw_cands = pk.get("candidates") or []
        answers = [c.get("candidate_id") for c in raw_cands if isinstance(c, dict)]
        if set(answers) != ids or len(answers) != len(ids):
            return f"pk_comparison.candidates 必须唯一且完整覆盖全部候选 {sorted(ids)}，当前为 {answers!r}"
        cand_verdicts = {c.get("candidate_id"): c.get("verdict") for c in raw_cands if isinstance(c, dict)}
        winner = pk.get("winner_candidate_id")
        if verdict == "all_run":
            if winner is not None:
                return "verdict=all_run 时 winner_candidate_id 必须为 null"
            if any(v != "run" for v in cand_verdicts.values()):
                return "verdict=all_run 时所有候选单款的 verdict 均必须为 'run'"
        else:
            if winner not in ids:
                return f"verdict={verdict} 时 winner_candidate_id 必须在候选 {sorted(ids)} 中，当前为 {winner!r}"
            if cand_verdicts.get(winner) == "run":
                return f"winner_candidate_id={winner!r} 的单款 verdict 不能为 'run'"
    return None


def _clean_cm(val, key: str = "") -> float | None:
    if val is None or isinstance(val, bool):
        return None
    fval: float | None = None
    if isinstance(val, (int, float)):
        fval = float(val)
    elif isinstance(val, str):
        m = _CM_STR_RE.match(val)
        if m:
            fval = float(m.group(1))
    min_cm = 4.0 if key == "sleeve" else 10.0
    if fval is not None and math.isfinite(fval) and min_cm <= fval <= 250.0:
        return round(fval, 1)
    return None


def _fmt_cm(val: float) -> str:
    return f"{val:.1f}".rstrip("0").rstrip(".")


def calibrate_size_advice(
    raw_size_advice: dict | None,
    detected_measurements_cm: dict | None,
    *,
    category: str | None,
    top_benchmark: dict | None,
    bottom_benchmark: dict | None,
) -> dict | None:
    """感知-算术解耦：用确定性 Python 厘米加减校准候选实测值与黄金标杆的正负差值，消除模型心算方向反转。"""
    if not isinstance(detected_measurements_cm, dict) or not detected_measurements_cm:
        return raw_size_advice
    if category == "shoes_acc":
        return raw_size_advice

    top_bm = top_benchmark if isinstance(top_benchmark, dict) else {}
    bot_bm = bottom_benchmark if isinstance(bottom_benchmark, dict) else {}

    if category in ("top", "outer"):
        specs = [
            ("shoulder", "肩宽", "宽", "窄", top_bm),
            ("bust", "胸围", "松", "紧", top_bm),
            ("length", "衣长", "长", "短", top_bm),
            ("sleeve", "袖长", "长", "短", top_bm),
        ]
    elif category == "bottom":
        specs = [
            ("waist", "腰围", "松", "紧", bot_bm),
            ("hip", "臀围", "松", "紧", bot_bm),
            ("length", "裤/裙长", "长", "短", bot_bm),
        ]
    elif category == "dress":
        specs = [
            ("shoulder", "肩宽", "宽", "窄", top_bm),
            ("bust", "胸围", "松", "紧", top_bm),
            ("waist", "腰围", "松", "紧", bot_bm),
            ("hip", "臀围", "松", "紧", bot_bm),
            ("sleeve", "袖长", "长", "短", top_bm),
        ]
    else:
        specs = [
            ("shoulder", "肩宽", "宽", "窄", top_bm),
            ("bust", "胸围", "松", "紧", top_bm),
            ("sleeve", "袖长", "长", "短", top_bm),
            ("waist", "腰围", "松", "紧", bot_bm),
            ("hip", "臀围", "松", "紧", bot_bm),
        ]

    diff_notes: list[str] = []
    contradicts_raw = False
    raw_note = ""
    rec_size = None
    if isinstance(raw_size_advice, dict):
        raw_note = str(raw_size_advice.get("comparison_note") or "").strip()
        rec_size = raw_size_advice.get("recommended_size")

    for key, label, pos_word, neg_word, bm in specs:
        cand_v = _clean_cm(detected_measurements_cm.get(key), key)
        bench_v = _clean_cm(bm.get(key), key)
        if cand_v is None or bench_v is None:
            continue
        delta = round(cand_v - bench_v, 1)
        label_check = "长" if key == "length" else label
        has_dim_mention = bool(raw_note) and (label in raw_note or label_check in raw_note)
        pos_syns = (pos_word, "偏大", "大", "松", "宽", "偏长")
        neg_syns = (neg_word, "偏小", "小", "紧", "窄", "偏短")

        if abs(delta) < 0.05:
            diff_notes.append(f"{label} {_fmt_cm(cand_v)}cm（与标杆 {_fmt_cm(bench_v)}cm 一致）")
            if has_dim_mention and any(w in raw_note for w in _ZERO_DELTA_CONTRADICT_WORDS):
                contradicts_raw = True
        elif delta > 0:
            diff_notes.append(
                f"{label} {_fmt_cm(cand_v)}cm（比标杆 {_fmt_cm(bench_v)}cm {pos_word} {_fmt_cm(abs(delta))}cm）"
            )
            if has_dim_mention and any(w in raw_note for w in neg_syns):
                contradicts_raw = True
        else:
            diff_notes.append(
                f"{label} {_fmt_cm(cand_v)}cm（比标杆 {_fmt_cm(bench_v)}cm {neg_word} {_fmt_cm(abs(delta))}cm）"
            )
            if has_dim_mention and any(w in raw_note for w in pos_syns):
                contradicts_raw = True

    if not diff_notes:
        return raw_size_advice

    prefix = "实测标尺核对：" + "，".join(diff_notes)
    if not raw_note or contradicts_raw or prefix in raw_note:
        final_note = prefix
    else:
        final_note = f"{prefix}。{raw_note}"
    return {"recommended_size": rec_size, "comparison_note": final_note}


def _infer_card_category(model: dict, mode: str, pk: dict | None, candidates=()) -> str | None:
    if isinstance(model.get("_target_category"), str):
        return model["_target_category"]
    meta_map = model.get("candidate_meta")
    if not isinstance(meta_map, dict) or not meta_map:
        return None
    if mode == "pk" and pk and pk.get("winner_candidate_id") in meta_map:
        win_meta = meta_map.get(pk["winner_candidate_id"])
        if isinstance(win_meta, dict) and isinstance(win_meta.get("category"), str):
            return win_meta["category"]
    for c in candidates or ():
        cid = c.get("candidate_id") if isinstance(c, dict) else None
        if cid and isinstance(meta_map.get(cid), dict) and isinstance(meta_map[cid].get("category"), str):
            return meta_map[cid]["category"]
    first_meta = next((v for v in meta_map.values() if isinstance(v, dict)), None)
    return first_meta.get("category") if first_meta else None


def _assemble_card(db: Session, user_id: int, model: dict, mode: str, request_id: str | None = None, candidates=()) -> dict:
    _validate_verdict(mode, model.get("verdict"), request_id)
    pk = model.get("pk_comparison") if mode == "pk" else None
    if mode == "pk" and not pk:
        raise BizError("INVALID_MODEL_OUTPUT", "PK 模式缺少 pk_comparison", status_code=502, retryable=True, request_id=request_id)
    if mode == "pk" and model.get("verdict") == "all_run" and pk and pk.get("winner_candidate_id") is not None:
        raise BizError("INVALID_MODEL_OUTPUT", "all_run 时 winner_candidate_id 必须为 null", status_code=502, retryable=True, request_id=request_id)
    if pk:
        ids = {c["candidate_id"] for c in candidates}
        answers = [c["candidate_id"] for c in pk["candidates"]]
        if (set(answers) != ids or len(answers) != len(ids)
                or (model["verdict"] != "all_run" and pk.get("winner_candidate_id") not in ids)):
            raise BizError("INVALID_MODEL_OUTPUT", "候选与推荐款不符，请重新分析", 502, True, request_id)

    size_advice = model.get("size_advice")
    detected_cm = model.get("detected_measurements_cm")
    if isinstance(detected_cm, dict) and detected_cm:
        profile = db.get(UserProfile, user_id)
        cat = _infer_card_category(model, mode, pk, candidates)
        size_advice = calibrate_size_advice(
            size_advice,
            detected_cm,
            category=cat,
            top_benchmark=(profile.top_benchmark_json or {}) if profile else {},
            bottom_benchmark=(profile.bottom_benchmark_json or {}) if profile else {},
        )

    return {
        "mode": mode,
        "verdict": model["verdict"],
        "one_liner": model.get("one_liner", ""),
        "dust_prob": model.get("dust_prob") if settings.demo_mode else None,
        "dust_risk": model.get("dust_risk", "unknown"),
        "detected_price_fen": model.get("detected_price_fen"),
        "evidence_quality": model.get("evidence_quality", "low"),
        "missing_evidence": model.get("missing_evidence") or (
            ["请补充清晰的商品细节、尺码表或试穿信息"] if model.get("evidence_quality", "low") == "low" else []),
        "size_advice": size_advice,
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
    if mode != "rescue" and wardrobe_item_id is not None:
        raise BizError("INVALID_INPUT", "只有旧衣盘活可以选择衣橱单品")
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
        ok = (has_item and not candidates) or (not has_item and has_candidate)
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
                    "category": inp.get("candidate_meta", {}).get(cid, {}).get("category"),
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


def _product_keys(cands):
    # 将相同商品首图的重新上传识别为同一件，避免刷新和重传抬高复用人数。
    if settings.demo_mode:
        return []
    return [hashlib.sha256((uploads_root() / c["_image_urls"][0].removeprefix("/uploads/")).read_bytes()).hexdigest()
            for c in cands if c["_image_urls"]]


class _InFlightRequest:
    __slots__ = ("fingerprint", "event", "result", "error")

    def __init__(self, fingerprint: str) -> None:
        self.fingerprint = fingerprint
        self.event = threading.Event()
        self.result: dict | None = None
        self.error: BaseException | None = None


_inflight_guard = threading.Lock()
_inflight_requests: dict[tuple[int, str], _InFlightRequest] = {}
_followup_guard = threading.Lock()
_inflight_followups: set[tuple[int, int]] = set()


def _existing(db, user_id, payload):
    fingerprint = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()
    session = db.query(ConsultSession).filter_by(user_id=user_id, request_id=payload.request_id).first()
    if session and session.input_payload_json.get("fingerprint") != fingerprint:
        raise BizError("IDEMPOTENCY_CONFLICT", "请求号已被其他内容使用", 409)
    return session, fingerprint


def _run_idempotent_request(db: Session, user_id: int, payload, compute_fn) -> dict:
    """并发幂等占位锁：相同 (user_id, request_id) 同载荷并发请求合并为单次模型调用；异载荷并发立即报 409。"""
    existing, fingerprint = _existing(db, user_id, payload)
    if existing:
        return _serialize_session(existing)

    key = (user_id, payload.request_id)
    entry: _InFlightRequest | None = None
    waiter: _InFlightRequest | None = None

    with _inflight_guard:
        active = _inflight_requests.get(key)
        if active is not None:
            if active.fingerprint != fingerprint:
                raise BizError("IDEMPOTENCY_CONFLICT", "请求号已被其他内容使用", 409)
            waiter = active
        else:
            entry = _InFlightRequest(fingerprint)
            _inflight_requests[key] = entry

    if waiter is not None:
        finished = waiter.event.wait(timeout=55.0)
        if not finished:
            raise BizError(
                "REQUEST_IN_PROGRESS",
                "该鉴款请求正在分析中，请稍候重试",
                status_code=409,
                retryable=True,
                request_id=payload.request_id,
            )
        if waiter.error is not None:
            if isinstance(waiter.error, BizError):
                raise waiter.error
            raise BizError(
                "MODEL_UNAVAILABLE",
                "模型服务暂不可用",
                status_code=503,
                retryable=True,
                request_id=payload.request_id,
            )
        if waiter.result is not None:
            return copy.deepcopy(waiter.result)
        existing_after, _ = _existing(db, user_id, payload)
        if existing_after:
            return _serialize_session(existing_after)
        raise BizError("MODEL_UNAVAILABLE", "模型服务暂不可用", status_code=503, retryable=True, request_id=payload.request_id)

    assert entry is not None
    try:
        existing_recheck, _ = _existing(db, user_id, payload)
        if existing_recheck:
            res = _serialize_session(existing_recheck)
            entry.result = res
            return copy.deepcopy(res)
        res = compute_fn(fingerprint)
        entry.result = res
        return copy.deepcopy(res)
    except IntegrityError:
        db.rollback()
        existing_race, _ = _existing(db, user_id, payload)
        if existing_race:
            res = _serialize_session(existing_race)
            entry.result = res
            return copy.deepcopy(res)
        err = BizError("IDEMPOTENCY_CONFLICT", "请求号已被其他内容使用", 409)
        entry.error = err
        raise err from None
    except BaseException as exc:
        db.rollback()
        entry.error = exc
        raise
    finally:
        with _inflight_guard:
            if _inflight_requests.get(key) is entry:
                _inflight_requests.pop(key, None)
        entry.event.set()


def create_analysis(db: Session, user_id: int, payload) -> dict:
    def _compute(fingerprint: str) -> dict:
        cands = _candidate_dicts(payload.candidates)
        wardrobe_item_id = payload.wardrobe_item_id

        _validate_mode_payload(payload.mode, cands, wardrobe_item_id)

        target_category: str | None = None
        if payload.mode == "rescue" and wardrobe_item_id is not None:
            item = db.query(WardrobeItem).filter(
                WardrobeItem.id == wardrobe_item_id, WardrobeItem.user_id == user_id
            ).first()
            if not item:
                raise BizError("ITEM_NOT_FOUND", "衣橱单品不存在", status_code=404)
            if item.status not in ("idle", "active"):
                raise BizError("INVALID_ITEM_STATE", "该单品当前不可盘活", status_code=409)
            target_category = item.category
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
            note=" ".join([*payload.quick_tags, payload.note]).strip(),
            request_id=payload.request_id,
        )
        if target_category and "_target_category" not in model:
            model["_target_category"] = target_category
        card = _assemble_card(db, user_id, model, payload.mode, payload.request_id, cands)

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
                "fingerprint": fingerprint,
                "request_id": payload.request_id,
                "mode": payload.mode,
                "persona": payload.persona,
                "candidates": cands,
                "product_keys": _product_keys(cands),
                "candidate_meta": model.get("candidate_meta", {}),
                "candidate_image_urls": image_urls,
                "wardrobe_item_id": wardrobe_item_id,
                "target_category": target_category,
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

    return _run_idempotent_request(db, user_id, payload, _compute)


def create_verify_arrival(db: Session, user_id: int, payload) -> dict:
    def _compute(fingerprint: str) -> dict:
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

        if not item.image_id or not item.image_url:
            raise BizError("MISSING_ORIGINAL", "缺少商品原图，请先补充商品")
        candidates = [
            {"candidate_id": "原款", "image_ids": [item.image_id], "note": item.name, "price_fen": item.paid_price_fen},
            {"candidate_id": "实拍", "image_ids": payload.tryon_image_ids, "note": payload.note},
        ]
        model = _agent().analyze(
            db=db,
            user_id=user_id,
            mode="verify_arrival",
            persona=payload.persona,
            candidates=candidates,
            wardrobe_item_id=item.id,
            note=payload.note,
            request_id=payload.request_id,
        )
        if "_target_category" not in model:
            model["_target_category"] = item.category
        card = _assemble_card(db, user_id, model, "verify_arrival", payload.request_id)

        session = ConsultSession(
            user_id=user_id,
            request_id=payload.request_id,
            mode="verify_arrival",
            persona=payload.persona,
            title=f"{item.name} 到货终审",
            cover_image_url=item.image_url,
            input_payload_json={
                "fingerprint": fingerprint,
                "request_id": payload.request_id,
                "wardrobe_item_id": item.id,
                "target_category": item.category,
                "candidates": candidates,
                "original_image_url": item.image_url,
                "tryon_image_urls": tryon_urls,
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

    return _run_idempotent_request(db, user_id, payload, _compute)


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

    deduped_image_ids = _dedupe(list(payload.image_ids))
    image_urls = []
    for iid in deduped_image_ids:
        img = db.query(UploadedImage).filter(
            UploadedImage.image_id == iid, UploadedImage.user_id == user_id
        ).first()
        if not img:
            raise BizError("IMAGE_NOT_FOUND", f"图片 {iid} 不存在", status_code=404)
        if img.image_url not in image_urls:
            image_urls.append(img.image_url)

    fkey = (user_id, session.id)
    with _followup_guard:
        if fkey in _inflight_followups:
            raise BizError(
                "VERSION_CONFLICT",
                "会话正在更新中，请稍后刷新重试",
                status_code=409,
                retryable=True,
                details={"current_version": session.version},
            )
        _inflight_followups.add(fkey)

    try:
        if session.decision_status != "pending" and settings.demo_mode:
            reply = "已完成决策，这里补充一点穿搭/洗护建议：优先用常穿主力单品搭配，减少吃灰。"
            updated_card = None
            reasons: list[str] = []
        else:
            reply, updated_card, reasons = _agent().followup(
                db=db, user_id=user_id, session=session, content=payload.content, image_ids=deduped_image_ids
            )
            if session.decision_status != "pending":
                updated_card, reasons = None, []
            if updated_card is not None:
                inp = session.input_payload_json or {}
                meta_map = inp.get("candidate_meta") or {}
                target_cat = inp.get("target_category")
                if not target_cat and session.target_item_id:
                    t_item = db.get(WardrobeItem, session.target_item_id)
                    if t_item and t_item.user_id == user_id:
                        target_cat = t_item.category
                if not updated_card.get("candidate_meta") and meta_map:
                    updated_card = {**updated_card, "candidate_meta": meta_map}
                if target_cat and "_target_category" not in updated_card:
                    updated_card = {**updated_card, "_target_category": target_cat}
                if not settings.demo_mode or "wardrobe_match" not in updated_card:
                    updated_card = _assemble_card(
                        db,
                        user_id,
                        updated_card,
                        session.mode,
                        candidates=inp.get("candidates", []),
                    )
                else:
                    _validate_verdict(session.mode, updated_card.get("verdict"))
                    if isinstance(updated_card.get("detected_measurements_cm"), dict) and updated_card["detected_measurements_cm"]:
                        profile = db.get(UserProfile, user_id)
                        cat = _infer_card_category(updated_card, session.mode, updated_card.get("pk_comparison"), inp.get("candidates", []))
                        updated_card = {
                            **updated_card,
                            "size_advice": calibrate_size_advice(
                                updated_card.get("size_advice"),
                                updated_card.get("detected_measurements_cm"),
                                category=cat,
                                top_benchmark=(profile.top_benchmark_json or {}) if profile else {},
                                bottom_benchmark=(profile.bottom_benchmark_json or {}) if profile else {},
                            ),
                        }
                    updated_card.pop("detected_measurements_cm", None)
                    updated_card.pop("candidate_meta", None)
                    updated_card.pop("_target_category", None)

        new_version = payload.expected_version + 1
        new_verdict_rev = session.verdict_revision + (1 if updated_card is not None else 0)
        now = _now()
        update_values: dict = {"version": new_version, "updated_at": now}
        if updated_card is not None:
            update_values["verdict_card_json"] = updated_card
            update_values["verdict_revision"] = new_verdict_rev

        filters = [
            ConsultSession.id == session.id,
            ConsultSession.user_id == user_id,
            ConsultSession.version == payload.expected_version,
        ]
        if updated_card is not None:
            filters.append(ConsultSession.decision_status == "pending")

        updated_rows = db.query(ConsultSession).filter(*filters).update(update_values, synchronize_session="fetch")
        if updated_rows != 1:
            db.rollback()
            latest = db.query(ConsultSession).filter_by(id=session.id, user_id=user_id).first()
            raise BizError(
                "VERSION_CONFLICT",
                "会话已被更新，请刷新后重试",
                status_code=409,
                details={"current_version": latest.version if latest else payload.expected_version},
            )

        db.add(
            ConsultMessage(
                session_id=session.id,
                role="user",
                content=payload.content,
                image_urls_json=image_urls,
            )
        )
        db.add(
            ConsultMessage(
                session_id=session.id,
                role="assistant",
                content=reply,
                verdict_revision_after=new_verdict_rev,
            )
        )
        db.commit()
        return {
            "session_id": session.id,
            "version": new_version,
            "reply": reply,
            "updated_verdict_card": updated_card,
            "verdict_revision": new_verdict_rev,
            "change_reasons": reasons,
        }
    finally:
        with _followup_guard:
            _inflight_followups.discard(fkey)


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
    data = _serialize_session(session, messages)
    feedback = db.get(Feedback, session_id)
    data["helpful"] = feedback.helpful if feedback else None
    return data


def save_feedback(db, user_id, session_id, helpful):
    session = db.query(ConsultSession).filter_by(id=session_id, user_id=user_id).first()
    if not session:
        raise BizError("SESSION_NOT_FOUND", "会话不存在", 404)
    db.merge(Feedback(session_id=session_id, helpful=helpful))
    db.commit()
    return {"helpful": helpful}


def list_sessions(db: Session, user_id: int) -> list[dict]:
    sessions = (
        db.query(ConsultSession)
        .filter(ConsultSession.user_id == user_id)
        .order_by(ConsultSession.id.desc())
        .all()
    )
    if settings.demo_mode:
        return [_serialize_session(s) for s in sessions]
    out: list[dict] = []
    for s in sessions:
        raw_card = s.verdict_card_json or {}
        if isinstance(raw_card, str):
            try:
                raw_card = json.loads(raw_card or "{}")
            except ValueError:
                raw_card = {}
        out.append({
            "id": s.id,
            "mode": s.mode,
            "title": s.title,
            "cover_image_url": s.cover_image_url,
            "decision_status": s.decision_status,
            "version": s.version,
            "target_item_id": s.target_item_id,
            "candidate_cards": _extract_candidate_cards(s),
            "created_at": _iso(s.created_at),
            "verdict_card": {key: raw_card.get(key) for key in ("verdict", "one_liner")},
        })
    return out
