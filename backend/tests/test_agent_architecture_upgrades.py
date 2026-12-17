"""买前拔草 Agent 架构升级定向回归与对抗测试（零外网付费调用）。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import httpx
from openai import OpenAI
from PIL import Image
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database import init_db
from app.main import app
from app.models import ConsultSession, Member, ModelCall, SavingRecord, UploadedImage, UserProfile, WardrobeItem
from app.report import report
from app.schemas.consult import AnalyzeRequest, CandidateIn, FollowupRequest
from app.services import consult_service, context_builder, llm_agent
from tests.eval_multimodal_golden import run_offline_contract_eval


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    import app.database as database_mod
    import app.deps as deps_mod
    import app.main as main_mod
    import app.mcp_server as mcp_mod
    import app.report as report_mod
    import app.services.decision_service as decision_mod
    import app.services.metering as metering_mod

    db_file = tmp_path / "arch_upgrade.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    eng = create_engine(db_url, connect_args={"check_same_thread": False, "timeout": 5}, poolclass=NullPool)

    @event.listens_for(eng, "connect")
    def _pragmas(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    local_sm = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    for mod in (database_mod, deps_mod, main_mod, mcp_mod, report_mod, metering_mod):
        monkeypatch.setattr(mod, "SessionLocal", local_sm)
    monkeypatch.setattr(database_mod, "engine", eng)
    monkeypatch.setattr(decision_mod, "engine", eng)
    monkeypatch.setattr(settings, "database_url", db_url)
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "uploads_dir", str(uploads_dir))
    init_db()
    with local_sm() as db:
        db.add(Member(id=1, identity_hash="arch-u1"))
        db.commit()
    try:
        yield local_sm, uploads_dir
    finally:
        eng.dispose()


def _create_image(db, uploads_dir: Path, image_id: str, uid: int = 1) -> UploadedImage:
    fname = f"{image_id}.jpg"
    fpath = uploads_dir / fname
    Image.new("RGB", (240, 320), "teal").save(fpath, "JPEG")
    rec = UploadedImage(
        image_id=image_id,
        user_id=uid,
        storage_path=fname,
        image_url=f"/uploads/{fname}",
        width=240,
        height=320,
        file_size=fpath.stat().st_size,
    )
    db.add(rec)
    db.commit()
    return rec


def test_offline_golden_eval_contract_passes(tmp_path):
    res = run_offline_contract_eval(tmp_path)
    assert res["all_gates_passed"] is True
    assert res["is_end_to_end_vlm_accuracy"] is False
    assert res["ablation_size_arithmetic"]["deterministic_calibrated_sign_inversions"] == 0
    assert res["ablation_size_arithmetic"]["raw_uncalibrated_sign_inversions"] >= 4


def test_semantic_contract_self_repair_and_telemetry_persistence(isolated_env, monkeypatch):
    local_sm, uploads_dir = isolated_env
    monkeypatch.setattr(consult_service, "_agent", lambda: llm_agent)
    monkeypatch.setattr(settings, "llm_api_key", "sk-offline-mock")
    monkeypatch.setattr(settings, "llm_model", "qwen3.7-flash")

    with local_sm() as db:
        _create_image(db, uploads_dir, "pk_a")
        _create_image(db, uploads_dir, "pk_b")
        db.add(
            UserProfile(
                user_id=1,
                top_benchmark_json={"shoulder": 39.0, "length": 60.0},
                bottom_benchmark_json={"waist": 66.0, "hip": 94.0, "length": 98.0},
            )
        )
        db.commit()

    # 第 1 次返回语法合法但违反 PK 业务契约（verdict="run" 非法，且漏了候选 B）；
    # 第 2 次收到精准违约反馈后自我修复为合法的 PK 输出并附带 detected_measurements_cm + tags
    prompts_seen: list[str] = []
    responses = [
        {
            "verdict": "run",
            "one_liner": "第一次错误使用 single 的 run 枚举且漏了候选 B",
            "pk_comparison": {
                "winner_candidate_id": "A",
                "reason": "错误输出",
                "candidates": [{"candidate_id": "A", "verdict": "run"}],
            },
        },
        {
            "verdict": "buy",
            "one_liner": "B 款高腰阔腿剪裁最合身",
            "size_advice": {"recommended_size": "S", "comparison_note": "裤长比标杆短5cm"},
            "detected_measurements_cm": {"waist": "66cm", "length": 103, "sleeve": "均码"},
            "pk_comparison": {
                "winner_candidate_id": "B",
                "reason": "B 款腰臀比例最佳",
                "candidates": [
                    {"candidate_id": "A", "verdict": "run", "fit_comment": "偏垮"},
                    {"candidate_id": "B", "verdict": "buy", "fit_comment": "合身"},
                ],
            },
            "candidate_meta": {
                "A": {"name": "低腰垮裤", "category": "bottom", "color": "灰", "tags": ["低腰", "松垮"]},
                "B": {"name": "高腰阔腿西裤", "category": "bottom", "color": "黑", "tags": ["高腰", "阔腿", "长款"]},
            },
        },
    ]

    def mock_transport(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        prompts_seen.append(json.dumps(body["messages"], ensure_ascii=False))
        ans = responses.pop(0)
        return httpx.Response(
            200,
            json={
                "id": "mock-chat",
                "object": "chat.completion",
                "created": 1,
                "model": settings.llm_model,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(ans, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 220, "total_tokens": 1420},
            },
        )

    monkeypatch.setattr(
        llm_agent,
        "_client",
        lambda: OpenAI(
            api_key="offline",
            base_url="https://unused.invalid/v1",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(mock_transport)),
        ),
    )

    with local_sm() as db:
        payload = AnalyzeRequest(
            request_id="pk-self-repair-1",
            mode="pk",
            persona="spicy",
            candidates=[
                CandidateIn(candidate_id="A", image_ids=["pk_a"], note="候选A"),
                CandidateIn(candidate_id="B", image_ids=["pk_b"], note="候选B"),
            ],
        )
        session = consult_service.create_analysis(db, 1, payload)
        assert len(prompts_seen) == 2, "Should trigger 2nd attempt self-repair on semantic contract violation"
        assert "违反模式业务契约" in prompts_seen[1]
        assert session["verdict_card"]["verdict"] == "buy"
        # 验证反号心算（模型胡说“短5cm”，实测 103 vs 标杆 98 应校准为“长 5cm”，且剔除“短5cm”幻觉）
        note = session["verdict_card"]["size_advice"]["comparison_note"]
        assert "裤/裙长 103cm（比标杆 98cm 长 5cm）" in note
        assert "腰围 66cm（与标杆 66cm 一致）" in note
        assert "短5cm" not in note

        # 验证 ModelCall 遥测与 retry_count 落盘
        calls = db.query(ModelCall).order_by(ModelCall.id).all()
        assert len(calls) == 2
        assert calls[0].retry_count == 0 and calls[0].state == "failed"
        assert calls[1].retry_count == 1 and calls[1].state == "ok"
        assert isinstance(calls[1].telemetry_json, dict)
        assert calls[1].telemetry_json["mode"] == "pk"
        rep = report(db)
        assert rep["observability"]["retry_calls"] == 1
        assert rep["observability"]["telemetry_recorded_calls"] == 2

    # 验证决定入手 B 款后，结构化版型几何标签自动落入 wardrobe_items.tags_json
    with TestClient(app) as client:
        dec = client.post(
            f"/api/consult/{session['id']}/decision",
            headers={"X-User-Id": "1", "Idempotency-Key": "buy-b-tags-1"},
            json={
                "action": "buy",
                "expected_version": 1,
                "choices": [{"candidate_id": "B", "status": "active", "paid_price_fen": 23900}],
            },
        )
        assert dec.status_code == 200, dec.text
        item_id = dec.json()["created_item_ids"][0]
        w_res = client.get(f"/api/wardrobe/{item_id}", headers={"X-User-Id": "1"})
        assert w_res.status_code == 200
        assert w_res.json()["tags"] == ["高腰", "阔腿", "长款"]


def test_concurrent_duplicate_request_coalesces_and_mismatched_payload_409(isolated_env, monkeypatch):
    local_sm, uploads_dir = isolated_env
    with local_sm() as db:
        _create_image(db, uploads_dir, "conc_img_1")

    call_counter = 0
    orig_analyze = consult_service.mock_agent.analyze

    def slow_mock_analyze(**kwargs):
        nonlocal call_counter
        call_counter += 1
        time.sleep(0.15)
        return orig_analyze(**kwargs)

    monkeypatch.setattr(consult_service.mock_agent, "analyze", slow_mock_analyze)

    same_payload = AnalyzeRequest(
        request_id="req-coalesce-1",
        mode="single",
        candidates=[CandidateIn(candidate_id="A", image_ids=["conc_img_1"], note="正肩通勤西装")],
    )
    diff_payload = AnalyzeRequest(
        request_id="req-coalesce-1",
        mode="single",
        candidates=[CandidateIn(candidate_id="A", image_ids=["conc_img_1"], note="完全不同的另一件连衣裙")],
    )

    def _worker(p: AnalyzeRequest):
        with local_sm() as thread_db:
            return consult_service.create_analysis(thread_db, 1, p)

    # 1. 4 个同 request_id 同载荷并发请求 -> 仅执行 1 次模型分析，0 个 500 IntegrityError，返回同一 session id
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_worker, [same_payload] * 4))
    assert call_counter == 1
    assert len({r["id"] for r in results}) == 1

    # 2. 在途异载荷复用相同 request_id -> 立即返回 409 IDEMPOTENCY_CONFLICT，不额外调模型
    same_payload_2 = same_payload.model_copy(update={"request_id": "req-conflict-inflight"})
    diff_payload_2 = diff_payload.model_copy(update={"request_id": "req-conflict-inflight"})

    def _conflict_probe():
        time.sleep(0.03)
        with local_sm() as thread_db:
            try:
                consult_service.create_analysis(thread_db, 1, diff_payload_2)
                return "unexpected_ok"
            except Exception as exc:
                return getattr(exc, "code", type(exc).__name__)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_leader = pool.submit(_worker, same_payload_2)
        f_conflict = pool.submit(_conflict_probe)
        leader_res = f_leader.result()
        conflict_code = f_conflict.result()

    assert leader_res["id"] > 0
    assert conflict_code == "IDEMPOTENCY_CONFLICT"
    assert call_counter == 2


def test_profile_sizing_updated_at_orthogonality(isolated_env):
    local_sm, _ = isolated_env
    with TestClient(app) as client:
        # 初始设置体重与下装标杆
        r1 = client.put(
            "/api/profile",
            headers={"X-User-Id": "1"},
            json={"weight_kg": 60.0, "bottom_benchmark": {"waist": 74}},
        )
        assert r1.status_code == 200

    with local_sm() as db:
        prof1 = db.get(UserProfile, 1)
        ts_initial = prof1.sizing_updated_at
        assert ts_initial is not None
        # 插入一条晚于 ts_initial 的尺码退货记录
        t_after_initial = ts_initial + timedelta(seconds=5)
        db.add(
            SavingRecord(
                user_id=1,
                item_title="60kg时期的裤子",
                amount_fen=15900,
                reason="腰围太紧勒肉",
                record_type="return",
                created_at=t_after_initial,
            )
        )
        db.commit()

    # 正交性校验：修改 default_persona / skin_tone / height_cm（未改体重和标杆）绝不推进 sizing_updated_at！
    time.sleep(0.02)
    with TestClient(app) as client:
        r2 = client.put(
            "/api/profile",
            headers={"X-User-Id": "1"},
            json={"default_persona": "gentle", "skin_tone": "冷白皮"},
        )
        assert r2.status_code == 200

    with local_sm() as db:
        prof2 = db.get(UserProfile, 1)
        assert prof2.sizing_updated_at == ts_initial, "Unrelated persona/skin_tone update must NOT advance sizing_updated_at"
        b_before_weight_loss = context_builder.build_adaptive_context_bundle(db, 1, query="买裤子", mode="single")
        assert "腰围太紧勒肉" in b_before_weight_loss["context"]["历史决策摘要"]["近期退货教训"]

    # 当体重实质下降（60kg -> 52kg）后，sizing_updated_at 推进，旧尺码退货教训自动隔离
    with local_sm() as db:
        # 将旧记录时间拨回当前时间之前 10 秒确保严格早于新更新时刻
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        rec = db.query(SavingRecord).filter_by(user_id=1, item_title="60kg时期的裤子").one()
        rec.created_at = now_naive - timedelta(seconds=10)
        prof_fix = db.get(UserProfile, 1)
        prof_fix.sizing_updated_at = now_naive - timedelta(seconds=20)
        db.commit()

    with TestClient(app) as client:
        r3 = client.put(
            "/api/profile",
            headers={"X-User-Id": "1"},
            json={"weight_kg": 52.0, "bottom_benchmark": {"waist": 66}},
        )
        assert r3.status_code == 200

    with local_sm() as db:
        b_after_weight_loss = context_builder.build_adaptive_context_bundle(db, 1, query="买裤子", mode="single")
        assert "腰围太紧勒肉" not in b_after_weight_loss["context"]["历史决策摘要"]["近期退货教训"]
