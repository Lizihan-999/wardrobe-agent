"""买前拔草生产就绪新增能力回归测试：情景记忆、80% 预算预警、旧库列自动迁移、合规导出反馈、MCP Server、离线 100 题评测、Preflight。"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database import init_db
from app.eval_suite import run_offline_eval
from app.main import app
from app.models import Base, ConsultSession, Member, ModelCall, PitfallRule, SavingRecord
from app.preflight import _run_self_test
from app.report import report
from app.services import llm_agent, metering


@pytest.fixture(autouse=True)
def _isolated_prod_db(tmp_path, monkeypatch):
    import app.database as database_mod
    import app.deps as deps_mod
    import app.main as main_mod
    import app.mcp_server as mcp_mod
    import app.report as report_mod
    import app.services.decision_service as decision_mod
    import app.services.metering as metering_mod

    db_file = tmp_path / "prod_test.db"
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
    try:
        yield
    finally:
        eng.dispose()


def test_sqlite_legacy_migration_adds_observability_columns(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text

    legacy_db = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            "CREATE TABLE model_calls (id INTEGER PRIMARY KEY, user_id INTEGER, feature VARCHAR(32), "
            "model VARCHAR(128), started_at DATETIME, state VARCHAR(32), input_tokens INTEGER, "
            "output_tokens INTEGER, cost_micros INTEGER)"
        )
    eng = create_engine(f"sqlite:///{legacy_db.as_posix()}", connect_args={"check_same_thread": False})
    import app.database as database_mod

    monkeypatch.setattr(database_mod, "engine", eng)
    init_db()
    with eng.begin() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(model_calls)")).all()}
    eng.dispose()
    assert {"latency_ms", "error_code"}.issubset(cols)


def test_episodic_memory_included_in_llm_context():
    from app.database import SessionLocal

    with TestClient(app):
        with SessionLocal() as db:
            uid = 1
            db.add(
                ConsultSession(
                    user_id=uid,
                    mode="verify_arrival",
                    request_id=f"mem-test-return-{uuid.uuid4().hex[:8]}",
                    input_payload_json={"product_keys": ["k1"]},
                    verdict_card_json={"verdict": "return", "one_liner": "肩线偏窄退货"},
                    decision_status="returned",
                )
            )
            db.add(
                SavingRecord(
                    user_id=uid,
                    record_type="return",
                    item_title="薄针织",
                    amount_fen=12900,
                    reason="面料透肉起球",
                    source="manual",
                )
            )
            db.commit()
            ctx = json.loads(llm_agent._context(db, uid))
            assert "历史决策摘要" in ctx
            mem = ctx["历史决策摘要"]
            assert mem["到货退货次数"] >= 1
            assert "面料透肉起球" in mem["近期退货教训"]
            assert "肩线偏窄退货" in mem["近期退货教训"]


def test_long_tail_pitfalls_profile_clear_cache_and_metrics_auth(monkeypatch):
    from app.database import SessionLocal
    from app.services.rag_pipeline import WardrobeRagPipeline

    with TestClient(app) as client:
        # 超过 30 条的避雷规则仍可按查询按需召回
        with SessionLocal() as db:
            for i in range(35):
                text_val = "羊绒混纺容易起球" if i == 34 else f"常规避雷规则{i}"
                db.add(
                    PitfallRule(
                        user_id=1,
                        rule_key=f"rule_key_{i}",
                        rule_text=text_val,
                        source="manual",
                        is_active=True,
                    )
                )
            db.commit()
            ctx = json.loads(llm_agent._context(db, 1, query="这件羊绒毛衣容易起球吗", mode="single"))
            injected_texts = [row[1] for row in ctx.get("已确认避雷(来源,经验)", [])]
            assert "羊绒混纺容易起球" in injected_texts

        # PUT /api/profile 支持显式传 null 清空标量或整组 benchmark，同时保留 dict 内 null 不覆盖既有值
        r1 = client.put("/api/profile", json={"height_cm": 165, "top_benchmark": {"bust": 88, "shoulder": 38}})
        assert r1.status_code == 200 and r1.json()["height_cm"] == 165
        r2 = client.put("/api/profile", json={"height_cm": None, "top_benchmark": {"shoulder": None}})
        assert r2.status_code == 200
        assert r2.json()["height_cm"] is None
        assert r2.json()["top_benchmark"]["shoulder"] == 38 and r2.json()["top_benchmark"]["bust"] == 88

        # /api/health/metrics Bearer 令牌保护
        monkeypatch.setattr(settings, "metrics_bearer_token", "sec-metrics-token")
        assert client.get("/api/health/metrics").status_code == 401
        assert client.get("/api/health/metrics", headers={"Authorization": "Bearer sec-metrics-token"}).status_code == 200

        # 量化缓存二次命中不再触发远端 HTTP
        monkeypatch.setattr(settings, "dashscope_api_key", "sk-offline-test")
        calls = 0

        def fake_post(url, **kwargs):
            nonlocal calls
            calls += 1
            return type("Resp", (), {
                "raise_for_status": lambda self: None,
                "json": lambda self: {"data": [{"index": idx, "embedding": [0.5, -0.25, 0.75, 0.125]} for idx, _ in enumerate(kwargs["json"]["input"])]},
            })()

        import httpx
        monkeypatch.setattr(httpx, "post", fake_post)
        pipe = WardrobeRagPipeline()
        first = pipe.embed_texts(["宽松直筒裤"], live=True, send=True)
        second = pipe.embed_texts(["宽松直筒裤"], live=True, send=True)
        assert calls == 1 and len(first) == 1 and len(second[0]) == 4


def test_observability_budget_warn_latency_and_report(monkeypatch):
    from app.database import SessionLocal

    with TestClient(app) as client:
        monkeypatch.setattr(settings, "monthly_budget_yuan", 1.0)
        monkeypatch.setattr(settings, "budget_warn_ratio", 0.8)
        monkeypatch.setattr(settings, "alert_webhook_url", "")
        with SessionLocal() as db:
            db.add(
                ModelCall(
                    user_id=1,
                    feature="single",
                    model="test-model",
                    state="ok",
                    input_tokens=100,
                    output_tokens=50,
                    cost_micros=850_000,
                    latency_ms=420,
                    error_code=None,
                )
            )
            db.add(
                ModelCall(
                    user_id=1,
                    feature="single",
                    model="test-model",
                    state="failed",
                    input_tokens=None,
                    output_tokens=None,
                    cost_micros=50_000,
                    latency_ms=1200,
                    error_code="INVALID_MODEL_OUTPUT",
                )
            )
            db.commit()
            assert metering.is_budget_warn_active(db) is True
            summary = report(db)
            obs = summary["observability"]
            assert obs["budget_warn_80pct"] is True
            assert obs["structured_output_errors"] >= 1
            assert obs["p95_latency_ms"] >= 420
            assert obs["avg_cost_yuan_per_ok_call"] is not None

        resp = client.get("/api/health/metrics")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "http" in body and "budget_warn_80pct" in body


def test_export_feedback_and_mcp_endpoints():
    with TestClient(app) as client:
        fb = client.post("/api/account/feedback", json={"category": "accuracy", "content": "尺码表很准", "contact": "beta1"})
        assert fb.status_code == 200 and fb.json()["ok"] is True

        exported = client.get("/api/account/export")
        assert exported.status_code == 200
        data = exported.json()
        assert "profile" in data and "wardrobe_items" in data and "feedbacks" in data
        assert any(f["content"] == "尺码表很准" for f in data["feedbacks"])

        init_resp = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init_resp.status_code == 200
        assert init_resp.json()["result"]["serverInfo"]["name"] == "wardrobe-agent-mcp"

        tools_resp = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
        assert {"wardrobe_list_items", "wardrobe_decision_memory", "wardrobe_budget_status"}.issubset(tool_names)

        mem_call = client.post(
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wardrobe_decision_memory", "arguments": {}}},
        )
        assert mem_call.status_code == 200
        parsed_mem = json.loads(mem_call.json()["result"]["content"][0]["text"])
        assert "saved_yuan" in parsed_mem and "bacao_count" in parsed_mem


def test_offline_100_case_eval_and_preflight():
    cases_path = Path(__file__).resolve().parents[2] / "docs" / "evals" / "wardrobe-eval-cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    assert len(cases) == 100
    eval_res = run_offline_eval(cases)
    assert eval_res["ok"] is True
    assert eval_res["metrics"]["hallucinated_wardrobe_displayed"] == 0
    assert eval_res["metrics"]["pk_identity_confusion"] == 0
    assert eval_res["metrics"]["empty_wardrobe_false_certainty"] == 0
    assert eval_res["metrics"]["clear_size_chart_accuracy"] >= 0.95

    self_res = _run_self_test()
    assert self_res["ok"] is True and self_res["checks"]["backup_restore_roundtrip"] is True
