from __future__ import annotations

import io
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

_TMP_ROOT = BACKEND / ".pytest_runtime"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_TMP_DB = _TMP_ROOT / "wardrobe_acceptance_test.db"
for _suffix in ("", "-wal", "-shm"):
    _p = Path(str(_TMP_DB) + _suffix)
    if _p.exists():
        _p.unlink()

_UPLOADS = _TMP_ROOT / "wardrobe_acceptance_uploads"
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP_DB.as_posix()}"
os.environ["SEED_DEMO_DATA"] = "false"
os.environ["MOCK_LLM"] = "true"
os.environ["LLM_API_KEY"] = ""
os.environ["UPLOADS_DIR"] = str(_UPLOADS)

from PIL import Image  # noqa: E402

from app.main import app  # noqa: E402
from app.services.image_service import normalize_bbox  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def hdrs(uid: int) -> dict:
    return {"X-User-Id": str(uid)}


def idem(key: str) -> dict:
    return {"Idempotency-Key": key}


def make_png(w: int = 300, h: int = 400, color=(200, 180, 150)) -> bytes:
    img = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def upload(client, uid: int, data: bytes | None = None, name: str = "a.png", ctype: str = "image/png") -> str:
    r = client.post("/api/upload", files={"file": (name, data or make_png(), ctype)}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    return r.json()["image_id"]


def analyze_single(client, uid: int, image_id: str, note: str = "通勤穿", price: int = 19900) -> dict:
    r = client.post(
        "/api/consult/analyze",
        json={
            "request_id": uuid.uuid4().hex,
            "mode": "single",
            "persona": "spicy",
            "candidates": [{"candidate_id": "A", "image_ids": [image_id], "note": note, "price_fen": price}],
        },
        headers=hdrs(uid),
    )
    assert r.status_code == 200, r.text
    return r.json()


# --- 1. 幂等与并发防重 ---


def test_idempotent_bacao_replay(client):
    uid = 1001
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    key = "idem-" + uuid.uuid4().hex
    body = {
        "action": "bacao",
        "expected_version": 1,
        "reference_candidate_id": "A",
        "amount_fen": 19900,
        "confirmed_pitfalls": ["高腈纶混纺毛衣易起球"],
    }
    for _ in range(10):
        r = client.post(f"/api/consult/{sid}/decision", json=body, headers={**hdrs(uid), **idem(key)})
        assert r.status_code == 200, r.text
        assert r.json()["decision_status"] == "bacao"
    savings = client.get("/api/profile/savings", headers=hdrs(uid)).json()
    assert savings["bacao_count"] == 1
    assert savings["bacao_amount_fen"] == 19900


def test_already_decided_after_bacao(client):
    uid = 1002
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    r1 = client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "amount_fen": 19900},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "buy", "expected_version": 1, "choices": [{"candidate_id": "A", "status": "active"}]},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "ALREADY_DECIDED"


def test_idempotency_conflict_different_body(client):
    uid = 1003
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    key = "idem-" + uuid.uuid4().hex
    r1 = client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "amount_fen": 19900},
        headers={**hdrs(uid), **idem(key)},
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "amount_fen": 29900},
        headers={**hdrs(uid), **idem(key)},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


# --- 2. PK 多选独立生命周期 ---


def test_pk_buy_a_and_b_then_return_b_then_undo(client):
    uid = 1100
    img_a = upload(client, uid)
    img_b = upload(client, uid)
    r = client.post(
        "/api/consult/analyze",
        json={
            "request_id": uuid.uuid4().hex,
            "mode": "pk",
            "persona": "spicy",
            "candidates": [
                {"candidate_id": "A", "image_ids": [img_a], "note": "白衬衫", "price_fen": 19900},
                {"candidate_id": "B", "image_ids": [img_b], "note": "针织开衫", "price_fen": 25900},
            ],
        },
        headers=hdrs(uid),
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]

    buy = client.post(
        f"/api/consult/{sid}/decision",
        json={
            "action": "buy",
            "expected_version": 1,
            "choices": [
                {"candidate_id": "A", "status": "active", "paid_price_fen": 19900},
                {"candidate_id": "B", "status": "pending_verify", "paid_price_fen": 25900},
            ],
        },
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert buy.status_code == 200, buy.text
    item_ids = buy.json()["created_item_ids"]
    assert len(item_ids) == 2
    item_a, item_b = item_ids

    # 对 B 发起到货终审并退货
    vr = client.post(
        "/api/consult/verify-arrival",
        json={
            "request_id": uuid.uuid4().hex,
            "wardrobe_item_id": item_b,
            "tryon_image_ids": [img_b],
            "persona": "spicy",
            "note": "__mock_return__",
        },
        headers=hdrs(uid),
    )
    assert vr.status_code == 200, vr.text
    vsid = vr.json()["id"]

    ret = client.post(
        f"/api/consult/{vsid}/decision",
        json={
            "action": "return_arrival",
            "expected_version": 1,
            "expected_item_version": 1,
            "amount_fen": 25900,
            "confirmed_pitfalls": ["实物色差大显黑"],
        },
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert ret.status_code == 200, ret.text

    a = client.get(f"/api/wardrobe/{item_a}", headers=hdrs(uid)).json()
    b = client.get(f"/api/wardrobe/{item_b}", headers=hdrs(uid)).json()
    assert a["status"] == "active"
    assert b["status"] == "returned"
    savings = client.get("/api/profile/savings", headers=hdrs(uid)).json()
    assert savings["return_amount_fen"] == 25900

    # 撤销退货
    undo = client.post(
        f"/api/wardrobe/{item_b}/undo-return",
        json={"expected_item_version": 2},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert undo.status_code == 200, undo.text
    b = client.get(f"/api/wardrobe/{item_b}", headers=hdrs(uid)).json()
    assert b["status"] == "active"
    assert b["version"] == 3
    savings = client.get("/api/profile/savings", headers=hdrs(uid)).json()
    assert savings["return_amount_fen"] == 0
    vs = client.get(f"/api/consult/{vsid}", headers=hdrs(uid)).json()
    assert vs["decision_status"] == "return_undone"
    # 原购买会话仍为 bought
    ps = client.get(f"/api/consult/{sid}", headers=hdrs(uid)).json()
    assert ps["decision_status"] == "bought"


def test_keep_arrival(client):
    uid = 1110
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    buy = client.post(
        f"/api/consult/{sid}/decision",
        json={
            "action": "buy",
            "expected_version": 1,
            "choices": [{"candidate_id": "A", "status": "pending_verify", "paid_price_fen": 19900}],
        },
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    item_id = buy.json()["created_item_ids"][0]
    vr = client.post(
        "/api/consult/verify-arrival",
        json={"request_id": uuid.uuid4().hex, "wardrobe_item_id": item_id, "tryon_image_ids": [img], "persona": "spicy"},
        headers=hdrs(uid),
    )
    vsid = vr.json()["id"]
    keep = client.post(
        f"/api/consult/{vsid}/decision",
        json={"action": "keep_arrival", "expected_version": 1, "expected_item_version": 1},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    assert keep.status_code == 200, keep.text
    item = client.get(f"/api/wardrobe/{item_id}", headers=hdrs(uid)).json()
    assert item["status"] == "active"
    assert keep.json()["decision_status"] == "kept"


# --- 3. 避雷本保护 ---


def test_disabled_pitfall_rule_not_reactivated(client):
    uid = 1200
    text = "高腈纶混纺毛衣易起球"
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "confirmed_pitfalls": [text]},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    rules = client.get("/api/profile/pitfall-rules", headers=hdrs(uid)).json()
    rule = next(r for r in rules if r["rule_text"] == text)
    assert rule["is_active"] is True

    client.put(f"/api/profile/pitfall-rules/{rule['id']}", json={"is_active": False}, headers=hdrs(uid))

    img2 = upload(client, uid)
    sid2 = analyze_single(client, uid, img2)["id"]
    client.post(
        f"/api/consult/{sid2}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "confirmed_pitfalls": [text]},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    rules = client.get("/api/profile/pitfall-rules", headers=hdrs(uid)).json()
    rule = next(r for r in rules if r["rule_text"] == text)
    assert rule["is_active"] is False


# --- 4. 空衣橱与幻觉清洗 ---


def test_empty_wardrobe_insufficient_data(client):
    uid = 1300
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    card = client.get(f"/api/consult/{sid}", headers=hdrs(uid)).json()["verdict_card"]
    assert card["wardrobe_match"]["status"] == "insufficient_data"
    assert card["wardrobe_match"]["matched_items"] == []
    assert card["wardrobe_match"]["clash_items"] == []


def test_hallucinated_wardrobe_ids_filtered(client):
    uid = 1301
    img_top = upload(client, uid)
    img_bottom = upload(client, uid)
    r1 = client.post("/api/wardrobe", json={"name": "白T", "image_id": img_top, "category": "top", "status": "active"}, headers=hdrs(uid))
    r2 = client.post("/api/wardrobe", json={"name": "牛仔裤", "image_id": img_bottom, "category": "bottom", "status": "active"}, headers=hdrs(uid))
    top_id = r1.json()["id"]
    assert r2.status_code == 200

    img = upload(client, uid)
    sid = analyze_single(client, uid, img, note="__mock_hallucinate__")["id"]
    card = client.get(f"/api/consult/{sid}", headers=hdrs(uid)).json()["verdict_card"]
    matched_ids = {m["id"] for m in card["wardrobe_match"]["matched_items"]}
    clash_ids = {m["id"] for m in card["wardrobe_match"]["clash_items"]}
    assert 999999 not in matched_ids
    assert 888888 not in clash_ids
    assert top_id in matched_ids
    assert all(i in (top_id, r2.json()["id"]) for i in matched_ids)


# --- 5. 图片 EXIF 与 BBox 裁切 ---


def test_exif_orientation_6_dimensions_swapped(client):
    uid = 1400
    img = Image.new("RGB", (400, 200), (200, 180, 150))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    r = client.post("/api/upload", files={"file": ("oriented.jpg", buf.getvalue(), "image/jpeg")}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["width"] == 200
    assert data["height"] == 400


def test_named_bbox_valid_and_invalid():
    box = normalize_bbox({"left": 0, "top": 0, "right": 500, "bottom": 1000}, "norm1000", (400, 300))
    assert box == (0, 0, 200, 300)
    box = normalize_bbox({"left": 0, "top": 0, "right": 1, "bottom": 1}, "norm1", (400, 300))
    assert box == (0, 0, 400, 300)
    with pytest.raises(ValueError):
        normalize_bbox({"left": 460, "top": 120, "right": 80, "bottom": 710}, "norm1000", (400, 300))
    with pytest.raises(ValueError):
        normalize_bbox({"left": 0, "top": 0, "right": float("nan"), "bottom": 500}, "norm1000", (400, 300))
    with pytest.raises(ValueError):
        normalize_bbox([0, 0, 100, 100], "norm1000", (400, 300))


def test_multi_crop_draft_idempotent_confirm(client):
    uid = 1500
    img = upload(client, uid, data=make_png(400, 300))
    r = client.post("/api/wardrobe/analyze-multi", json={"image_id": img, "note": ""}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 2
    d1 = items[0]["draft_id"]
    assert items[0]["bbox_norm"] and items[0]["crop_image_url"].startswith("/uploads/crops/")

    confirm = client.post("/api/wardrobe/multi/confirm", json={"draft_ids": [d1]}, headers=hdrs(uid))
    assert confirm.status_code == 200, confirm.text
    assert len(confirm.json()["created_item_ids"]) == 1

    again = client.post("/api/wardrobe/multi/confirm", json={"draft_ids": [d1]}, headers=hdrs(uid))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "DRAFT_ALREADY_CONSUMED"


def test_multi_crop_graceful_fallback(client):
    uid = 1501
    img = upload(client, uid, data=make_png(400, 300))
    r = client.post("/api/wardrobe/analyze-multi", json={"image_id": img, "note": "__mock_bbox_empty__"}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["bbox_norm"] == [0.0, 0.0, 1.0, 1.0]
    assert any("整图" in w for w in body["warnings"])


# --- 6. 多轮追问与版本锁 ---


def test_followup_explanatory_no_card_change(client):
    uid = 1600
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    r = client.post(f"/api/consult/{sid}/followup", json={"expected_version": 1, "content": "为什么觉得显壮？"}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated_verdict_card"] is None
    assert body["verdict_revision"] == 1
    assert body["version"] == 2


def test_followup_size_chart_refreshes_card(client):
    uid = 1601
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    r = client.post(f"/api/consult/{sid}/followup", json={"expected_version": 1, "content": "补充尺码表，肩宽39"}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated_verdict_card"] is not None
    assert body["verdict_revision"] == 2
    assert body["version"] == 2


def test_followup_stale_version_conflict(client):
    uid = 1602
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    r1 = client.post(f"/api/consult/{sid}/followup", json={"expected_version": 1, "content": "第一次追问"}, headers=hdrs(uid))
    assert r1.status_code == 200, r1.text
    r2 = client.post(f"/api/consult/{sid}/followup", json={"expected_version": 1, "content": "过期请求"}, headers=hdrs(uid))
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "VERSION_CONFLICT"


def test_followup_after_decision_locks_card(client):
    uid = 1603
    img = upload(client, uid)
    sid = analyze_single(client, uid, img)["id"]
    client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A", "amount_fen": 19900},
        headers={**hdrs(uid), **idem("k-" + uuid.uuid4().hex)},
    )
    r = client.post(f"/api/consult/{sid}/followup", json={"expected_version": 2, "content": "已经决定买了，怎么洗？"}, headers=hdrs(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated_verdict_card"] is None
    assert body["verdict_revision"] == 1


def test_by_request_recovery(client):
    uid = 1604
    img = upload(client, uid)
    req = uuid.uuid4().hex
    r = client.post(
        "/api/consult/analyze",
        json={"request_id": req, "mode": "single", "candidates": [{"candidate_id": "A", "image_ids": [img]}]},
        headers=hdrs(uid),
    )
    assert r.status_code == 200, r.text
    got = client.get(f"/api/consult/by-request/{req}", headers=hdrs(uid))
    assert got.status_code == 200, got.text
    assert got.json()["id"] == r.json()["id"]


# --- 7. 标杆尺码安全合并 ---


def test_profile_null_fields_do_not_overwrite(client):
    uid = 1700
    r1 = client.put(
        "/api/profile",
        json={"top_benchmark": {"shoulder": 39, "bust": 96, "length": 58, "sleeve": 56}},
        headers=hdrs(uid),
    )
    assert r1.status_code == 200, r1.text
    r2 = client.put(
        "/api/profile",
        json={"top_benchmark": {"shoulder": 41, "sleeve": None, "length": None}},
        headers=hdrs(uid),
    )
    assert r2.status_code == 200, r2.text
    top = r2.json()["top_benchmark"]
    assert top["shoulder"] == 41
    assert top["bust"] == 96
    assert top["length"] == 58
    assert top["sleeve"] == 56


# --- 8. 用户逻辑隔离 ---


def test_user_isolation(client):
    u1, u2 = 1800, 1801
    img = upload(client, u1)
    item = client.post("/api/wardrobe", json={"name": "白衬衫", "image_id": img, "category": "top", "status": "active"}, headers=hdrs(u1)).json()
    sid = analyze_single(client, u1, img)["id"]

    assert client.get(f"/api/wardrobe/{item['id']}", headers=hdrs(u2)).status_code == 404
    assert client.put(f"/api/wardrobe/{item['id']}", json={"name": "篡改"}, headers=hdrs(u2)).status_code == 404
    assert client.get(f"/api/consult/{sid}", headers=hdrs(u2)).status_code == 404
    assert client.post(
        f"/api/consult/{sid}/decision",
        json={"action": "bacao", "expected_version": 1, "reference_candidate_id": "A"},
        headers={**hdrs(u2), **idem("k-" + uuid.uuid4().hex)},
    ).status_code == 404
    assert client.post(
        "/api/consult/analyze",
        json={"request_id": uuid.uuid4().hex, "mode": "single", "candidates": [{"candidate_id": "A", "image_ids": [img]}]},
        headers=hdrs(u2),
    ).status_code == 404
    assert client.post(
        f"/api/wardrobe/{item['id']}/undo-return",
        json={"expected_item_version": 1},
        headers={**hdrs(u2), **idem("k-" + uuid.uuid4().hex)},
    ).status_code == 404


# --- 9. QA 集成回归 ---


def test_rescue_existing_item_with_empty_candidates(client):
    uid = 1900
    img = upload(client, uid)
    item = client.post(
        "/api/wardrobe", json={"name": "旧毛衣", "image_id": img, "category": "top", "status": "idle"}, headers=hdrs(uid)
    ).json()
    r = client.post(
        "/api/consult/analyze",
        json={"request_id": uuid.uuid4().hex, "mode": "rescue", "wardrobe_item_id": item["id"], "candidates": []},
        headers=hdrs(uid),
    )
    assert r.status_code == 200, r.text
    assert r.json()["verdict_card"]["verdict"] == "rescue_ok"


def test_soft_deleted_pitfall_rule_hidden_from_list(client):
    uid = 1901
    rule = client.post("/api/profile/pitfall-rules", json={"rule_text": "掉毛严重"}, headers=hdrs(uid)).json()
    client.delete(f"/api/profile/pitfall-rules/{rule['id']}", headers=hdrs(uid))
    rules = client.get("/api/profile/pitfall-rules", headers=hdrs(uid)).json()
    assert all(x["id"] != rule["id"] for x in rules)


def test_extract_size_chart_agent_helper(client):
    uid = 1902
    r = client.post(
        "/api/profile/extract-size-chart",
        files={"file": ("size.png", make_png(), "image/png")},
        data={"target_type": "top"},
        headers=hdrs(uid),
    )
    assert r.status_code == 200, r.text
    assert r.json()["matched_size"] == "M"


# --- 10. 真实买家种子数据、实拍图质量与 4 大案例闭环 ---


def test_real_buyer_seed_idempotency_and_case_transitions(client):
    from app.database import SessionLocal
    from app.models import ConsultSession, PitfallRule, SavingRecord, UploadedImage, WardrobeItem
    from app.seed import seed_demo_data

    db = SessionLocal()
    try:
        # 连续执行两次 seed_demo_data 验证严格幂等
        seed_demo_data(db)
        seed_demo_data(db)

        imgs = db.query(UploadedImage).filter(UploadedImage.user_id == 1).all()
        items = db.query(WardrobeItem).filter(WardrobeItem.user_id == 1).all()
        sessions = db.query(ConsultSession).filter(ConsultSession.user_id == 1).all()
        rules = db.query(PitfallRule).filter(PitfallRule.user_id == 1).all()
        savings = db.query(SavingRecord).filter(SavingRecord.user_id == 1).all()

        assert len(imgs) == 14
        assert len(items) == 9
        assert sum(1 for i in items if i.status in ("active", "idle", "pending_verify")) == 8
        assert sum(1 for i in items if i.status == "returned") == 1
        assert len(sessions) == 4
        assert len(rules) == 5
        assert sum(1 for r in rules if r.is_active) == 4
        assert len(savings) == 2
        assert all(sr.source == "decision" for sr in savings)
    finally:
        db.close()

    # 校验账本总额 = 32900 + 26800 = 59700
    sav_res = client.get("/api/profile/savings", headers=hdrs(1)).json()
    assert sav_res["total_fen"] == 59700
    assert sav_res["bacao_amount_fen"] == 32900
    assert sav_res["return_amount_fen"] == 26800

    # 校验三件平铺合照 BBox 裁切拆出 3 件草稿
    multi = client.post(
        "/api/wardrobe/analyze-multi",
        json={"image_id": "demo_flatlay_3items", "note": "三件平铺"},
        headers=hdrs(1),
    )
    assert multi.status_code == 200, multi.text
    assert len(multi.json()["items"]) == 3

    # 校验对退货连衣裙执行 undo-return 后总额变为 32900，原终审会话变为 return_undone
    all_items = client.get("/api/wardrobe", headers=hdrs(1)).json()
    ret_dress = next(i for i in all_items if i["status"] == "returned")
    undo = client.post(
        f"/api/wardrobe/{ret_dress['id']}/undo-return",
        json={"expected_item_version": ret_dress["version"]},
        headers={**hdrs(1), **idem("k-seed-undo-" + uuid.uuid4().hex)},
    )
    assert undo.status_code == 200, undo.text
    sav_after = client.get("/api/profile/savings", headers=hdrs(1)).json()
    assert sav_after["total_fen"] == 32900
    sess_list = client.get("/api/consult", headers=hdrs(1)).json()
    verify_sess = next(s for s in sess_list if s["mode"] == "verify_arrival")
    assert verify_sess["decision_status"] == "return_undone"
    assert len(verify_sess["candidate_cards"]) >= 1

    # 校验待决策盘活花衬衫会话执行 confirm_rescue 后花衬衫转为 active
    rescue_sess = next(s for s in sess_list if s["mode"] == "rescue" and s["decision_status"] == "pending")
    tropical = client.get(f"/api/wardrobe/{rescue_sess['target_item_id']}", headers=hdrs(1)).json()
    assert tropical["status"] == "idle"
    cr = client.post(
        f"/api/consult/{rescue_sess['id']}/decision",
        json={
            "action": "confirm_rescue",
            "expected_version": rescue_sess["version"],
            "expected_item_version": tropical["version"],
        },
        headers={**hdrs(1), **idem("k-seed-rescue-" + uuid.uuid4().hex)},
    )
    assert cr.status_code == 200, cr.text
    tropical_after = client.get(f"/api/wardrobe/{tropical['id']}", headers=hdrs(1)).json()
    assert tropical_after["status"] == "active"


def test_keyword_driven_buyer_mock_categories(client):
    uid = 1950
    img = upload(client, uid)
    s_knit = analyze_single(client, uid, img, note="网红重度落肩粗棒针马海毛毛衣", price=32900)
    assert s_knit["verdict_card"]["verdict"] == "run"
    s_linen = analyze_single(client, uid, img, note="100%纯亚麻无内衬贴身半裙", price=25900)
    assert s_linen["verdict_card"]["verdict"] == "caution"
    s_skirt = analyze_single(client, uid, img, note="深藏青高腰垂感百褶A字裙", price=24900)
    assert s_skirt["verdict_card"]["verdict"] == "buy"
    samples = client.get("/api/consult/demo-samples").json()
    assert len(samples["single_samples"]) == 2
    assert len(samples["pk_sample"]["slots"]) == 3
