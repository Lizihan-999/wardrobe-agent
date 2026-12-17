from __future__ import annotations

import json
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import text

from ..database import engine
from ..errors import BizError

_ALLOWED = {
    "bacao": ("single", "pk"),
    "buy": ("single", "pk"),
    "keep_arrival": ("verify_arrival",),
    "return_arrival": ("verify_arrival",),
    "confirm_rescue": ("rescue",),
    "declutter_item": ("rescue",),
}


def normalize_rule_key(rule_text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", rule_text or "").lower().split())


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


def _fetchone(conn, sql: str, params=()) -> dict | None:
    res = conn.exec_driver_sql(sql, params)
    cols = res.keys()
    row = res.fetchone()
    return dict(zip(cols, row)) if row else None


def _insert(conn, sql: str, params=()) -> int:
    conn.exec_driver_sql(sql, params)
    return conn.exec_driver_sql("SELECT last_insert_rowid()").scalar()


def _update(conn, sql: str, params=()) -> int:
    return conn.exec_driver_sql(sql, params).rowcount


@contextmanager
def _immediate():
    conn = engine.connect()
    raw = conn.connection
    prev = raw.isolation_level
    raw.isolation_level = None  # autocommit：手动控制 BEGIN IMMEDIATE / COMMIT
    began = False
    try:
        raw.execute("BEGIN IMMEDIATE")
        began = True
        yield conn
    except BaseException:
        if began:
            try:
                raw.execute("ROLLBACK")
            except Exception:
                pass
        raise
    else:
        raw.execute("COMMIT")
    finally:
        raw.isolation_level = prev
        conn.close()


def _decision_reason_text(session: dict, decision) -> str:
    explicit = (getattr(decision, "reason", None) or "").strip()
    if explicit:
        return explicit[:160]
    pitfalls = [str(p).strip() for p in (getattr(decision, "confirmed_pitfalls", None) or []) if str(p).strip()]
    if pitfalls:
        return "；".join(pitfalls)[:160]
    raw_card = session.get("verdict_card_json")
    try:
        card = json.loads(raw_card or "{}") if isinstance(raw_card, str) else (raw_card or {})
    except ValueError:
        card = {}
    return str(card.get("one_liner") or "").strip()[:160]


def _replay_or_conflict(conn, user_id: int, key: str, request_hash: str):
    row = _fetchone(
        conn,
        "SELECT request_hash, status_code, response_json FROM idempotency_records WHERE user_id=? AND idempotency_key=?",
        (user_id, key),
    )
    if not row:
        return None
    if row["request_hash"] == request_hash:
        return row
    raise BizError(
        "IDEMPOTENCY_CONFLICT",
        "相同 Idempotency-Key 但请求内容不一致",
        status_code=409,
    )


def _record_idempotency(conn, user_id: int, key: str, request_hash: str, status_code: int, response: dict) -> None:
    _insert(
        conn,
        "INSERT INTO idempotency_records(user_id, idempotency_key, request_hash, status_code, response_json, created_at) VALUES(?,?,?,?,?,?)",
        (user_id, key, request_hash, status_code, json.dumps(response, ensure_ascii=False), _now()),
    )


def _upsert_pitfalls(conn, user_id: int, rules: list[str], source: str, session_id: int) -> None:
    for rule_text in rules:
        key = normalize_rule_key(rule_text)
        if not key:
            continue
        row = _fetchone(conn, "SELECT id FROM pitfall_rules WHERE user_id=? AND rule_key=?", (user_id, key))
        if row:
            # 已存在（含被手动关闭/软删）：绝不强行重新启用
            continue
        _insert(
            conn,
            "INSERT INTO pitfall_rules(user_id, rule_key, rule_text, source, source_session_id, is_active, deleted_at, created_at) VALUES(?,?,?,?,?,1,NULL,?)",
            (user_id, key, rule_text, source, session_id, _now()),
        )


def _load_target_item(conn, user_id: int, item_id: int | None):
    if not item_id:
        raise BizError("ITEM_NOT_FOUND", "该会话缺少目标单品", status_code=400)
    item = _fetchone(conn, "SELECT * FROM wardrobe_items WHERE id=? AND user_id=?", (item_id, user_id))
    if not item:
        raise BizError("ITEM_NOT_FOUND", "衣橱单品不存在", status_code=404)
    return item


def _check_item_version(item: dict, expected: int) -> None:
    if item["version"] != expected:
        raise BizError(
            "VERSION_CONFLICT",
            "单品已被更新，请刷新后重试",
            status_code=409,
            details={"current_item_version": item["version"]},
        )


def _update_item_status(conn, item: dict, status: str, expected_version: int) -> None:
    rowcount = _update(
        conn,
        "UPDATE wardrobe_items SET status=?, version=version+1, updated_at=? WHERE id=? AND user_id=? AND version=?",
        (status, _now(), item["id"], item["user_id"], expected_version),
    )
    if rowcount != 1:
        raise BizError("VERSION_CONFLICT", "单品状态冲突", status_code=409)


def execute_decision(user_id: int, session_id: int, decision, idempotency_key: str, request_hash: str) -> dict:
    action = decision.action
    with _immediate() as conn:
        replay = _replay_or_conflict(conn, user_id, idempotency_key, request_hash)
        if replay:
            return json.loads(replay["response_json"])

        session = _fetchone(conn, "SELECT * FROM consult_sessions WHERE id=? AND user_id=?", (session_id, user_id))
        if not session:
            raise BizError("SESSION_NOT_FOUND", "会话不存在", status_code=404)

        if action not in _ALLOWED or session["mode"] not in _ALLOWED[action]:
            raise BizError("INVALID_ACTION", f"操作 {action} 不适用于当前会话模式", status_code=400)

        if session["decision_status"] != "pending":
            raise BizError(
                "ALREADY_DECIDED",
                "本次咨询已完成决策",
                status_code=409,
                details={"current_status": session["decision_status"]},
            )

        if session["version"] != decision.expected_version:
            raise BizError(
                "VERSION_CONFLICT",
                "会话已被更新，请刷新后重试",
                status_code=409,
                details={"current_version": session["version"]},
            )

        payload = json.loads(session["input_payload_json"] or "{}")
        candidates = payload.get("candidates", [])
        candidate_ids = [c.get("candidate_id") for c in candidates]
        now = _now()

        result: dict = {"session_id": session_id, "decision_status": action, "version": session["version"] + 1, "created_item_ids": [], "saving_record_id": None}

        if action == "bacao":
            if decision.reference_candidate_id not in candidate_ids:
                raise BizError("INVALID_ACTION", "reference_candidate_id 不在候选集合中", status_code=400)
            if decision.amount_fen is not None and decision.amount_fen < 0:
                raise BizError("INVALID_INPUT", "金额必须为非负整数分", status_code=400)
            title = decision.item_title or session["title"] or "拔草单品"
            reason_text = _decision_reason_text(session, decision)
            rec_id = _insert(
                conn,
                "INSERT INTO saving_records(user_id, item_title, image_url, amount_fen, reason, record_type, source, session_id, wardrobe_item_id, voided_at, created_at) VALUES(?,?,?,?,?,?,?,?,NULL,NULL,?)",
                (user_id, title, session["cover_image_url"], decision.amount_fen, reason_text, "bacao", "decision", session_id, now),
            )
            result["saving_record_id"] = rec_id
            _upsert_pitfalls(conn, user_id, decision.confirmed_pitfalls, "bacao", session_id)
            rowcount = _update(
                conn,
                "UPDATE consult_sessions SET decision_status='bacao', decision_payload_json=?, version=version+1, decided_at=?, updated_at=? WHERE id=? AND decision_status='pending' AND version=?",
                (json.dumps({"action": "bacao", "reference_candidate_id": decision.reference_candidate_id, "amount_fen": decision.amount_fen, "item_title": title}, ensure_ascii=False), now, now, session_id, decision.expected_version),
            )
            if rowcount != 1:
                raise BizError("VERSION_CONFLICT", "会话状态冲突", status_code=409)
            result["decision_status"] = "bacao"

        elif action == "buy":
            if len({choice.candidate_id for choice in decision.choices}) != len(decision.choices):
                raise BizError("INVALID_INPUT", "同一款不能重复选择")
            for choice in decision.choices:
                if choice.candidate_id not in candidate_ids:
                    raise BizError("INVALID_ACTION", f"候选 {choice.candidate_id} 不存在", status_code=400)
                meta = payload.get("candidate_meta", {}).get(choice.candidate_id, {})
                cand = next((c for c in candidates if c.get("candidate_id") == choice.candidate_id), {})
                image_ids = cand.get("image_ids") or []
                name = meta.get("name") or cand.get("note") or f"候选{choice.candidate_id}"
                category = choice.category or meta.get("category")
                if not category:
                    raise BizError("CATEGORY_REQUIRED", "请选择商品品类后入库")
                image_id = image_ids[0] if image_ids else None
                image_url = payload.get("candidate_image_urls", {}).get(choice.candidate_id, "")
                raw_tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
                clean_tags: list[str] = []
                for t in raw_tags:
                    if isinstance(t, (str, int, float)) and not isinstance(t, bool):
                        ts = str(t).strip()[:24]
                        if ts and ts not in clean_tags:
                            clean_tags.append(ts)
                        if len(clean_tags) >= 8:
                            break
                item_id = _insert(
                    conn,
                    "INSERT INTO wardrobe_items(user_id, name, image_id, image_url, category, color, seasons_json, tags_json, care_note, status, paid_price_fen, source_session_id, candidate_id, return_deadline, version, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                    (
                        user_id,
                        name,
                        image_id,
                        image_url,
                        category,
                        meta.get("color", ""),
                        json.dumps([]),
                        json.dumps(clean_tags, ensure_ascii=False),
                        "",
                        choice.status,
                        choice.paid_price_fen,
                        session_id,
                        choice.candidate_id,
                        choice.return_deadline,
                        now,
                        now,
                    ),
                )
                result["created_item_ids"].append(item_id)
            rowcount = _update(
                conn,
                "UPDATE consult_sessions SET decision_status='bought', decision_payload_json=?, version=version+1, decided_at=?, updated_at=? WHERE id=? AND decision_status='pending' AND version=?",
                (json.dumps({"action": "buy", "choices": [c.model_dump() for c in decision.choices]}, ensure_ascii=False), now, now, session_id, decision.expected_version),
            )
            if rowcount != 1:
                raise BizError("VERSION_CONFLICT", "会话状态冲突", status_code=409)
            result["decision_status"] = "bought"

        elif action in ("keep_arrival", "return_arrival"):
            item = _load_target_item(conn, user_id, session["target_item_id"])
            if item["status"] not in ("pending_verify", "active"):
                raise BizError("INVALID_ITEM_STATE", "该单品当前不可终审", status_code=409)
            _check_item_version(item, decision.expected_item_version)
            if action == "keep_arrival":
                _update_item_status(conn, item, "active", decision.expected_item_version)
                new_status, session_status = "active", "kept"
            else:
                _update_item_status(conn, item, "returned", decision.expected_item_version)
                reason_text = _decision_reason_text(session, decision)
                rec_id = _insert(
                    conn,
                    "INSERT INTO saving_records(user_id, item_title, image_url, amount_fen, reason, record_type, source, session_id, wardrobe_item_id, voided_at, created_at) VALUES(?,?,?,?,?,?,?,?,?,NULL,?)",
                    (user_id, item["name"], item["image_url"], decision.amount_fen, reason_text, "return", "decision", session_id, item["id"], now),
                )
                result["saving_record_id"] = rec_id
                _upsert_pitfalls(conn, user_id, decision.confirmed_pitfalls, "return", session_id)
                new_status, session_status = "returned", "returned"
            rowcount = _update(
                conn,
                "UPDATE consult_sessions SET decision_status=?, decision_payload_json=?, version=version+1, decided_at=?, updated_at=? WHERE id=? AND decision_status='pending' AND version=?",
                (session_status, json.dumps({"action": action, "item_status": new_status}, ensure_ascii=False), now, now, session_id, decision.expected_version),
            )
            if rowcount != 1:
                raise BizError("VERSION_CONFLICT", "会话状态冲突", status_code=409)
            result["decision_status"] = session_status

        elif action in ("confirm_rescue", "declutter_item"):
            item = _load_target_item(conn, user_id, session["target_item_id"])
            if item["status"] != "idle":
                raise BizError("INVALID_ITEM_STATE", "该单品当前不可盘活/断舍离", status_code=409)
            _check_item_version(item, decision.expected_item_version)
            new_status = "active" if action == "confirm_rescue" else "archived"
            session_status = "rescued" if action == "confirm_rescue" else "decluttered"
            _update_item_status(conn, item, new_status, decision.expected_item_version)
            rowcount = _update(
                conn,
                "UPDATE consult_sessions SET decision_status=?, decision_payload_json=?, version=version+1, decided_at=?, updated_at=? WHERE id=? AND decision_status='pending' AND version=?",
                (session_status, json.dumps({"action": action, "item_status": new_status}, ensure_ascii=False), now, now, session_id, decision.expected_version),
            )
            if rowcount != 1:
                raise BizError("VERSION_CONFLICT", "会话状态冲突", status_code=409)
            result["decision_status"] = session_status

        _record_idempotency(conn, user_id, idempotency_key, request_hash, 200, result)
        return result


def undo_return(user_id: int, item_id: int, expected_item_version: int, idempotency_key: str, request_hash: str) -> dict:
    with _immediate() as conn:
        replay = _replay_or_conflict(conn, user_id, idempotency_key, request_hash)
        if replay:
            return json.loads(replay["response_json"])

        item = _load_target_item(conn, user_id, item_id)
        if item["status"] != "returned":
            raise BizError("INVALID_ITEM_STATE", "该单品当前不是已退货状态", status_code=409)
        _check_item_version(item, expected_item_version)

        now = _now()
        rec = _fetchone(
            conn,
            "SELECT id FROM saving_records WHERE user_id=? AND wardrobe_item_id=? AND record_type='return' AND voided_at IS NULL",
            (user_id, item_id),
        )
        voided_id = rec["id"] if rec else None
        if voided_id:
            _update(conn, "UPDATE saving_records SET voided_at=? WHERE id=?", (now, voided_id))

        session = _fetchone(
            conn,
            "SELECT id, version FROM consult_sessions WHERE user_id=? AND target_item_id=? AND mode='verify_arrival' AND decision_status='returned' ORDER BY id DESC LIMIT 1",
            (user_id, item_id),
        )
        session_id = session["id"] if session else None
        if session_id:
            _update(conn, "UPDATE pitfall_rules SET is_active=0 WHERE user_id=? AND source='return' AND source_session_id=?",
                    (user_id, session_id))
            _update(
                conn,
                "UPDATE consult_sessions SET decision_status='return_undone', version=version+1, updated_at=? WHERE id=?",
                (now, session_id),
            )

        rowcount = _update(
            conn,
            "UPDATE wardrobe_items SET status='active', version=version+1, updated_at=? WHERE id=? AND user_id=? AND status='returned' AND version=?",
            (now, item_id, user_id, expected_item_version),
        )
        if rowcount != 1:
            raise BizError("VERSION_CONFLICT", "单品状态冲突", status_code=409)

        result = {
            "item_id": item_id,
            "status": "active",
            "version": expected_item_version + 1,
            "voided_saving_record_id": voided_id,
            "session_id": session_id,
        }
        _record_idempotency(conn, user_id, idempotency_key, request_hash, 200, result)
        return result
