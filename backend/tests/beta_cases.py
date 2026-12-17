"""使用真实 OpenAI 序列化，拦截最终 HTTP 请求。所有图片、身份和响应都是合成数据。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import secrets
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI
from PIL import Image

assert os.environ["APP_ENV"] == "beta" and os.environ["WX_APP_ID"] == "wx-offline"
from app.config import settings, Settings
from app.database import SessionLocal, engine
from app.main import app
from app.models import Base, ConsultSession, LoginSession, ModelCall, UploadedImage, now_utc_naive
from app.report import report
from app.services import llm_agent
from app.services.metering import meter, price_micros


def png(color="red"):
    data = io.BytesIO()
    Image.new("RGB", (180, 320), color).save(data, "PNG")
    return {"file": ("demo.png", data.getvalue(), "image/png")}


def login(client, code="a"):
    result = client.post("/api/account/login", json={"code": code, "invite": settings.invite_code})
    assert result.status_code == 200, result.text
    assert set(result.json()) == {"token", "expires_in"}
    return {"Authorization": "Bearer " + result.json()["token"]}


def upload(c, h, color="red"):
    r = c.post("/api/upload", files=png(color), headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def single(image, request_id="first"):
    return {"request_id": request_id, "mode": "single", "quick_tags": ["久坐通勤"],
            "candidates": [{"candidate_id": "A", "image_ids": [image["image_id"]]}]}


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def decision(c, h, sid, **payload):
    return ok(c.post(f"/api/consult/{sid}/decision", headers={**h, "Idempotency-Key": secrets.token_hex(12)},
                     json={"expected_version": 1, **payload}))


@pytest.fixture
def beta(monkeypatch):
    if settings.demo_mode or settings.beta_data_dir != Path(os.environ["BETA_DATA_DIR"]).resolve() or not (
            settings.beta_data_dir / ".isolated-test").is_file():
        pytest.fail("需要独立的临时测试库")
    Base.metadata.drop_all(engine)
    captured, answers = [], []

    def wx_get(url, params, **kwargs):
        assert url == "https://api.weixin.qq.com/sns/jscode2session"
        assert params["secret"] == settings.wx_app_secret
        return httpx.Response(200, json={"openid": params["js_code"], "session_key": "never-return"},
                              request=httpx.Request("GET", url))

    def model(req):
        data = json.loads(req.content)
        captured.append(data["messages"][1]["content"])
        answer = answers.pop(0) if answers else {
            "one_liner": "参考裤长", "verdict": "caution",
            "candidate_meta": {"A": {"category": "bottom", "name": "黑裤"}},
        }
        if callable(answer):
            answer = answer()
        return httpx.Response(200, json={
            "id": "offline", "created": 1, "object": "chat.completion", "model": settings.llm_model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 8000, "completion_tokens": 1000, "total_tokens": 9000},
        })

    monkeypatch.setattr(httpx, "get", wx_get)
    monkeypatch.setattr(llm_agent, "_client", lambda: OpenAI(
        api_key="offline", base_url=settings.llm_base_url, max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(model))))
    with TestClient(app) as c:
        yield c, captured, answers


def test_no_demo_fallback(beta):
    c, _, _ = beta
    assert not ok(c.get("/api/health"))["demo_mode"]
    assert c.get("/api/consult/demo-samples").status_code == 404
    for opts in ({"llm_api_key": ""}, {"mock_llm": True}, {"seed_demo_data": True},
                 {"wx_app_secret": ""}, {"llm_base_url": "http://unsafe.invalid"}):
        with pytest.raises(RuntimeError):
            Settings(**opts)
    assert ok(c.get("/api/consult", headers=login(c))) == []


def test_private_photos_and_account(beta):
    c, _, _ = beta
    assert c.post("/api/account/login", json={"code":"a","invite":"not-it"}).status_code == 403
    a, b = login(c), login(c, "b")
    item = upload(c, a)
    assert c.get(item["image_url"]).status_code == 401
    assert c.get(item["image_url"], headers=a).headers["cache-control"] == "private, no-store"
    assert c.get(item["image_url"], headers={**b, "X-User-Id": "1"}).status_code == 404
    assert c.get("/api/profile", headers={"X-User-Id":"1"}).status_code == 401
    assert c.post("/api/consult/analyze", json=single(item), headers=b).status_code == 404
    analysis = ok(c.post("/api/consult/analyze", json=single(item), headers=a))
    url = "/api/consult/" + str(analysis["id"])
    assert c.get(url, headers=b).status_code == 404
    assert c.put(url + "/feedback", headers=b, json={"helpful":True}).status_code == 404
    ok(c.post("/api/account/logout", headers=a))
    assert c.get(item["image_url"], headers=a).status_code == 401
    again = login(c)
    assert c.get(item["image_url"], headers=again).status_code == 200
    ok(c.put(url + "/feedback", headers=again, json={"helpful":True}))
    assert ok(c.delete("/api/account/me", headers=again))["pending_files"] == 0
    assert c.get(url, headers=again).status_code == 401
    assert ok(c.get("/api/consult", headers=login(c))) == []
    assert not (Path(settings.uploads_dir) / item["image_url"].removeprefix("/uploads/")).exists()
    with SessionLocal() as db:
        assert db.query(ModelCall).one().user_id is None


def test_member_limit_and_expiration(beta, monkeypatch):
    c, _, _ = beta
    monkeypatch.setattr(settings, "max_members", 1)
    a = login(c)
    with SessionLocal() as db:
        db.query(LoginSession).one().expires_at = now_utc_naive() - timedelta(seconds=1)
        db.commit()
    assert c.get("/api/wardrobe", headers=a).status_code == 401
    login(c)
    assert c.post("/api/account/login", json={"code":"b","invite":settings.invite_code}).status_code == 403


def test_purchase_review_return_reuse_and_report(beta):
    c, log, answers = beta
    a = login(c)
    ok(c.put("/api/profile", headers=a, json={"body_traits":["胯宽"], "lifestyle_prefs":["懒打理"],
                                             "bottom_benchmark":{"hip":97.5}, "top_benchmark":{"bust":86}}))
    img = upload(c, a)
    first = ok(c.post("/api/consult/analyze", headers=a, json=single(img)))
    assert all(k in log[0][0]["text"] for k in ["久坐通勤","懒打理","胯宽","97.5","86"])
    assert first["verdict_card"]["dust_prob"] is None
    assert first["verdict_card"]["evidence_quality"] == "low"
    assert first["candidate_cards"][0]["category"] == "bottom"
    item_id = decision(c, a, first["id"], action="buy",
                       choices=[{"candidate_id":"A","status":"pending_verify"}])["created_item_ids"][0]
    url = f"/api/wardrobe/{item_id}"
    item = ok(c.get(url, headers=a))
    assert item["category"] == "bottom" and item["return_deadline"] is None
    assert c.put(url, headers=a, json={"return_deadline":"2026-02-30"}).status_code == 422
    ok(c.put(url, headers=a, json={"return_deadline":"2027-01-02"}))
    body = {"request_id":"verify1","wardrobe_item_id":item_id,
            "tryon_image_ids":[upload(c,a,color)["image_id"] for color in ("green","blue")]}
    answers.append({"one_liner":"裤腿太长", "verdict":"return"})
    verify = ok(c.post("/api/consult/verify-arrival", headers=a, json=body))
    photos = [p["image_url"]["url"] for p in log[-1] if p["type"] == "image_url"]
    assert len(set(photos)) == 3 and photos[0] == log[0][-1]["image_url"]["url"]
    sid = verify["id"]
    session_url = f"/api/consult/{sid}"
    detail = ok(c.get(session_url, headers=a))
    assert [len(p["image_urls"]) for p in detail["candidate_cards"]] == [1,2]
    for vote in [False,True]:
        ok(c.put(session_url+"/feedback", headers=a, json={"helpful":vote}))
    assert ok(c.get(session_url,headers=a))["helpful"]
    decision(c,a,sid,action="return_arrival",expected_item_version=2,confirmed_pitfalls=["裤长超过99厘米"])
    assert ok(c.post("/api/consult/verify-arrival", headers=a, json=body))["id"] == sid
    assert len(log) == 2
    ok(c.post("/api/consult/analyze", headers=a, json=single(upload(c,a),"reupload")))
    assert "裤长超过99厘米" in log[-1][0]["text"]
    with SessionLocal() as db:
        db.get(ConsultSession,first["id"]).created_at -= timedelta(days=10)
        db.commit()
        stats = report(db)
        assert stats["arrival_reviews"] == 1 and stats["feedback"] == stats["helpful"] == 1
        assert stats["repeat_within_30d"]["ratio"] is None
        assert stats["repeat_within_7d"]["different_product"] == 0
        assert stats["current_month"]["measured_yuan"] == 0.0072
    next_session = ok(c.post("/api/consult/analyze", headers=a, json=single(upload(c,a,"purple"),"new")))
    with SessionLocal() as db:
        db.get(ConsultSession,next_session["id"]).created_at -= timedelta(days=6)
        db.commit()
        assert report(db)["repeat_within_7d"]["ratio"] == 1


def test_chart_preview_and_followup(beta):
    c, log, answers = beta
    a = login(c)
    answers.append({"matched_size":"M","values":{"hip":97,"length":999,"waist":None,"extra":100}})
    chart = ok(c.post("/api/profile/extract-size-chart", headers=a, data={"target_type":"bottom"}, files=png()))
    assert chart["values"] == {"hip":97,"length":None,"waist":None}
    assert ok(c.get("/api/profile",headers=a))["bottom_benchmark"] == {}
    with SessionLocal() as db:
        assert not db.query(UploadedImage).count()
    answers.append({"values":{}})
    assert ok(c.post("/api/profile/extract-size-chart", headers=a, files=png()))["warnings"]
    sid = ok(c.post("/api/consult/analyze", headers=a, json=single(upload(c,a))))["id"]
    answers.extend([{"reply":"要核对内长"},{"reply":"请核对尺寸"}])
    for i, msg in enumerate(["不要卷裤脚", "为什么"],1):
        ok(c.post(f"/api/consult/{sid}/followup", headers=a, json={"expected_version":i,"content":msg}))
    text = str(log[-1])
    assert "不要卷裤脚" in text and "要核对内长" in text and "为什么" in text


def test_concurrent_request_and_limits(beta,monkeypatch):
    c, log, answers = beta
    a = login(c)
    body = single(upload(c,a))
    def delayed():
        time.sleep(0.1)
        return {"verdict":"buy","one_liner":"合身"}
    answers.append(delayed)
    def send():
        return c.post("/api/consult/analyze", headers=a, json=body)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _:ok(send()),range(2)))
    assert len(log) == 1 and results[0]["id"] == results[1]["id"]
    body["note"] = "不同内容"
    assert send().status_code == 409
    body["request_id"] = "new"
    monkeypatch.setattr(settings, "daily_calls_per_user", 1)
    assert send().status_code == 429
    monkeypatch.setattr(settings,"daily_calls_per_user", 3)
    monkeypatch.setattr(settings,"monthly_budget_yuan",0.003)
    assert send().json()["error"]["code"] == "BUDGET_LIMIT"
    assert len(log) == 1 and len(ok(c.get("/api/consult",headers=a))) == 1
    assert price_micros(8000,1000) == 2400


def test_invalid_output_and_no_leaks(beta):
    c, log, answers = beta
    a = login(c)
    answers.extend([{}, {"not":"a card"}])
    r = c.post("/api/consult/analyze", headers=a, json=single(upload(c,a)))
    assert r.status_code == 502 and len(log) == 2
    assert not ok(c.get("/api/consult",headers=a))
    def bad():
        raise ValueError("private text should not leak")
    answers.append(bad)
    r = c.post("/api/consult/analyze", headers=a, json=single(upload(c,a)))
    assert r.status_code == 503 and "private text" not in r.text
    with SessionLocal() as db:
        assert report(db)["current_month"]["states"] == {"failed":2,"failed_unconfirmed":1}

def test_encrypted_backup_roundtrip(beta, tmp_path):
    import sqlite3
    from contextlib import closing
    from cryptography.exceptions import InvalidTag
    from app.backup import backup, restore

    c, _, _ = beta
    item = upload(c, login(c))
    key = secrets.token_bytes(32)
    archive, out = tmp_path / "beta.enc", tmp_path / "recovered"
    assert backup(settings.beta_data_dir, archive, key) == 1
    assert b"SQLite format" not in archive.read_bytes()
    assert restore(archive, out, key) == 1
    name = item["image_url"].removeprefix("/uploads/")
    assert (out / "private" / name).read_bytes() == (Path(settings.uploads_dir) / name).read_bytes()
    with closing(sqlite3.connect(out / "beta.db")) as db:
        assert db.execute("SELECT count(*) FROM login_sessions").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM members").fetchone() == (1,)
    with pytest.raises(FileExistsError):
        restore(archive, out, key)
    altered = bytearray(archive.read_bytes())
    altered[52] ^= 1
    archive.write_bytes(altered)
    with pytest.raises(InvalidTag):
        restore(archive, tmp_path / "tampered", key)
    assert not (tmp_path / "tampered").exists()


def test_inflight_budget_is_held_for_other_members(beta, monkeypatch):
    monkeypatch.setattr(settings, "monthly_budget_yuan", 0.003)
    from app.errors import BizError
    with meter(1, "single", [{"content":"demo"}]) as first:
        with pytest.raises(BizError) as error:
            with meter(2, "single", [{"content":"demo"}]):
                pytest.fail("在途额度被重复使用")
        assert error.value.code == "BUDGET_LIMIT"
        first.input_tokens, first.output_tokens = 10, 20
    with meter(2, "single", [{"content":"demo"}]) as second:
        second.input_tokens, second.output_tokens = 10, 20

def test_private_profile_rules_wardrobe_ledger_and_relogin(beta):
    c, log, _ = beta
    a, b = login(c), login(c,"b")
    img = upload(c,a)
    ok(c.put("/api/profile", headers=a, json={"height_cm": 172, "lifestyle_prefs":["仅甲可见"]}))
    rule = ok(c.post("/api/profile/pitfall-rules", headers=a, json={"rule_text":"避开粗针毛衣"}))
    saving = ok(c.post("/api/profile/savings", headers=a, json={"item_title":"毛衣","amount_fen":12800}))
    item = ok(c.post("/api/wardrobe", headers=a, json={"name":"甲的深蓝毛衣", "category":"top",
                                                     "image_id":img["image_id"]}))
    assert ok(c.get("/api/profile", headers=b))["height_cm"] is None
    assert ok(c.get("/api/profile/savings", headers=b))["total_fen"] == 0
    assert ok(c.get("/api/profile/pitfall-rules", headers=b)) == []
    assert ok(c.get("/api/wardrobe", headers=b)) == []
    assert c.post(f"/api/profile/savings/{saving['id']}/void", headers=b).status_code == 404
    assert c.delete(f"/api/profile/pitfall-rules/{rule['id']}", headers=b).status_code == 404
    assert c.put(f"/api/wardrobe/{item['id']}", json={"name":"覆盖"}, headers=b).status_code == 404
    ok(c.post("/api/consult/analyze", json=single(upload(c,b)), headers=b))
    assert all(text not in str(log[-1]) for text in ["仅甲可见","避开粗针毛衣","甲的深蓝毛衣"])
    again = login(c)
    assert ok(c.get("/api/profile/savings", headers=again))["total_fen"] == 12800
    ok(c.delete("/api/account/me", headers=again))
    assert c.get("/api/wardrobe", headers=a).status_code == 401
    assert len(ok(c.get("/api/consult", headers=b))) == 1


def test_pk_model_contract_and_candidate_correction(beta):
    c, log, answers = beta
    a = login(c)
    payload = single(upload(c,a))
    payload["mode"] = "pk"
    payload["candidates"].append({"candidate_id":"B","image_ids":[upload(c,a,"blue")["image_id"]]})
    answers.append({"one_liner":"需要核对尺码","verdict":"caution",
                    "pk_comparison":{"winner_candidate_id":"B","reason":"裤长适合",
                                     "candidates":[{"candidate_id":"A","verdict":"run"},
                                                   {"candidate_id":"B","verdict":"caution"}]}})
    session = ok(c.post("/api/consult/analyze", headers=a, json=payload))
    assert len([x for x in log[-1] if x["type"]=="image_url"]) == 2
    choice = {"candidate_id":"B", "status":"pending_verify"}
    rejected = c.post(f"/api/consult/{session['id']}/decision", headers={**a,"Idempotency-Key":"invalid"},
                      json={"action":"buy","choices":[choice],"expected_version":1})
    assert rejected.json()["error"]["code"] == "CATEGORY_REQUIRED"
    result = decision(c, a, session["id"], action="buy", choices=[{**choice,"category":"bottom"}])
    item = ok(c.get("/api/wardrobe/" + str(result["created_item_ids"][0]), headers=a))
    assert item["category"] == "bottom" and item["image_id"] == payload["candidates"][1]["image_ids"][0]
