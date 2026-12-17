"""RAG 全流程、自适应上下文、7 模态 Skill 与加固 MCP 服务端单元测试（零外部付费）。"""
from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import mcp_server
from app.config import settings
from app.errors import BizError
from app.main import app
from app.models import (
    Base,
    ConsultMessage,
    ConsultSession,
    Member,
    ModelCall,
    PitfallRule,
    SavingRecord,
    UploadedImage,
    UserProfile,
    WardrobeItem,
)
from app.services.context_builder import build_adaptive_context_bundle, select_followup_images
from app.services.rag_pipeline import (
    DATA_FENCE,
    BoundedQuantizedCache,
    RagDoc,
    WardrobeRagPipeline,
    cosine_int8,
    hamming_similarity,
)
from app.services.skill_registry import list_skills, resolve_skill


@pytest.fixture
def isolated_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    db = Session()
    try:
        db.add(Member(id=1, identity_hash="u1"))
        db.add(Member(id=2, identity_hash="u2"))
        db.commit()
        yield db
    finally:
        db.close()
        engine.dispose()


def test_config_rag_and_adaptive_fields():
    assert hasattr(settings, "dashscope_api_key")
    assert settings.rag_mode in ("offline_local", "live_dashscope")
    assert isinstance(settings.rag_live_enabled, bool)
    assert isinstance(settings.adaptive_context_enabled, bool)


def test_clause_level_intent_routing_and_mixed_turn_guards():
    pipe = WardrobeRagPipeline()

    # 纯寒暄与纯 CRUD 应跳过 RAG
    for text in ("好的谢谢", "收到啦", "明白了，多谢", "ok thanks", "把这件标为已买", "取消关注这件"):
        plan = pipe.route_query("followup", text, [])
        assert plan.should_skip_rag is True, f"Expected skip for {text!r}, got {plan.intent}"

    # 混合轮、含领域线索或回溯疑问词绝不误跳过
    mixed_queries = [
        "谢谢，顺便帮我看看这件亚麻衬衫是不是容易皱？",
        "好的，不过上次退货那件毛衣是不是也起球？",
        "把这件记一下，顺便问下我之前记的胯宽避雷还在吗？",
        "为什么不建议买？",
    ]
    for text in mixed_queries:
        plan = pipe.route_query("followup", text, [])
        assert plan.should_skip_rag is False, f"Mixed turn must NOT skip: {text!r}"

    # 验证 query rewriting 剥离寒暄并保留关键词
    rw = pipe.rewrite_query("早上好，帮我看看这件纯亚麻容易皱吗？")
    assert "褶皱" in rw.canonical_query
    assert len(rw.keywords) >= 1 and len(rw.keywords) <= 12
    assert 1 <= len(rw.expanded_queries) <= 3


def test_sparse_tfidf_bm25_rrf_and_noise_gate():
    pipe = WardrobeRagPipeline()
    docs = [
        RagDoc("d1", "kb", "醋酸洗护", "醋酸与三醋酸面料垂坠感强，洗涤需中性洗涤剂冷水轻柔手洗并阴干。"),
        RagDoc("d2", "kb", "马海毛起球", "高腈纶粗针马海毛容易起球、静电和拉宽肩线。"),
        RagDoc("d3", "kb", "西装抗皱", "优质TR西装抗皱料免熨烫，适合高频久坐通勤。"),
    ]
    ranked = pipe.score_sparse("三醋酸冷水手洗注意事项", docs)
    assert ranked and ranked[0][0] == "d1"

    fused = pipe.rrf_fuse([["d2", "d1"], ["d1", "d3"]], k=60)
    assert fused[0][0] == "d1"

    # 无答案噪音查询必须被噪声门控拦截（0 条误命中）
    res = pipe.retrieve(
        None,
        None,
        mode="followup",
        note="家用无线打印机驱动报错怎么重装？",
        extra_docs=docs,
        bypass_gate=True,
    )
    assert res["hits"] == []


def test_quantized_cache_and_live_missing_key_402(monkeypatch):
    pipe = WardrobeRagPipeline(cache=BoundedQuantizedCache(max_entries=3))

    # 验证有界 LRU 淘汰
    for idx in range(5):
        pipe.quantized_cache.set(f"k{idx}", [float(idx + 1), 0.5, -0.2, 0.1], pipe)
    assert len(pipe.quantized_cache) == 3
    assert pipe.quantized_cache.get("k0") is None
    assert pipe.quantized_cache.get("k4") is not None

    # 验证真实向量量化余弦与汉明相似度单调一致性
    v1 = pipe.quantize_real_vector([0.8, 0.4, -0.3, 0.2] * 32)
    v2 = pipe.quantize_real_vector([0.75, 0.45, -0.25, 0.18] * 32)
    v3 = pipe.quantize_real_vector([-0.8, -0.4, 0.3, -0.2] * 32)
    assert cosine_int8(v1, v2) > 0.95
    assert cosine_int8(v1, v3) < -0.95
    assert hamming_similarity(v1.binary, v2.binary, v1.dim) > 0.9
    assert hamming_similarity(v1.binary, v3.binary, v1.dim) < 0.1

    # live=True 未传 send=True 必须 fail-fast
    with pytest.raises(BizError) as exc_send:
        pipe.embed_texts(["测试"], live=True, send=False)
    assert exc_send.value.code == "LIVE_SEND_REQUIRED"

    # live=True, send=True 但缺少 dashscope_api_key 必须报 402 AI_KEY_REQUIRED
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    with pytest.raises(BizError) as exc_key:
        pipe.embed_texts(["测试"], live=True, send=True)
    assert exc_key.value.status_code == 402 and exc_key.value.code == "AI_KEY_REQUIRED"

    with pytest.raises(BizError) as exc_rerank:
        pipe.rerank_docs("测试", [RagDoc("1", "kb", "t", "a"), RagDoc("2", "kb", "t", "b"), RagDoc("3", "kb", "t", "c")], live=True, send=True)
    assert exc_rerank.value.status_code == 402 and exc_rerank.value.code == "AI_KEY_REQUIRED"

    # 模拟真实 DashScope HTTP（不产生外网调用），验证 text-embedding-v4 与 gte-rerank-v2 降级路径
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-mock-test")

    def fake_post(url, **kwargs):
        req = httpx.Request("POST", url)
        if "embeddings" in url:
            texts = kwargs["json"]["input"]
            return httpx.Response(
                200,
                request=req,
                json={"data": [{"index": i, "embedding": [0.1 * (i + 1)] * 16} for i in range(len(texts))]},
            )
        return httpx.Response(500, request=req, json={"error": "upstream down"})

    monkeypatch.setattr(httpx, "post", fake_post)
    vecs = pipe.embed_texts(["醋酸面料", "羊绒针织"], live=True, send=True)
    assert len(vecs) == 2 and len(vecs[0]) == 16
    docs = [
        RagDoc("a", "kb", "T1", "无关内容一二三"),
        RagDoc("b", "kb", "T2", "醋酸面料冷水轻柔手洗"),
        RagDoc("c", "kb", "T3", "其他棉麻"),
    ]
    # 500 瞬态错误时干净降级到本地 rerank
    reranked = pipe.rerank_docs("醋酸面料手洗", docs, live=True, send=True)
    assert reranked[0].doc_id == "b"


def test_runtime_live_flags_via_context_builder_and_mcp(isolated_db, monkeypatch):
    db = isolated_db
    db.add(ConsultSession(user_id=1, request_id="live-s1", mode="single", title="亚麻衬衫", verdict_card_json={"verdict": "caution", "one_liner": "纯亚麻易皱"}))
    db.commit()

    # 1) rag_live_enabled=True 且无 dashscope_api_key -> 报 402 AI_KEY_REQUIRED（绝非 400 LIVE_SEND_REQUIRED）
    monkeypatch.setattr(settings, "rag_live_enabled", True)
    monkeypatch.setattr(settings, "rag_mode", "offline_local")
    monkeypatch.setattr(settings, "dashscope_api_key", "")

    with pytest.raises(BizError) as exc_ctx:
        build_adaptive_context_bundle(db, 1, query="这件亚麻衬衫会起皱吗", mode="single")
    assert exc_ctx.value.status_code == 402 and exc_ctx.value.code == "AI_KEY_REQUIRED"

    with pytest.raises(BizError) as exc_mcp:
        mcp_server.handle_mcp_payload(
            db, 1, {"jsonrpc": "2.0", "id": 100, "method": "tools/call", "params": {"name": "wardrobe_search_history", "arguments": {"query": "亚麻"}}}
        )
    assert exc_mcp.value.status_code == 402 and exc_mcp.value.code == "AI_KEY_REQUIRED"

    # 2) rag_mode="live_dashscope" 且配置了 key + mock transport -> context_builder 与 mcp_server 均可正常在线检索
    monkeypatch.setattr(settings, "rag_live_enabled", False)
    monkeypatch.setattr(settings, "rag_mode", "live_dashscope")
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-live-mock")

    def fake_live_post(url, **kwargs):
        req = httpx.Request("POST", url)
        if "embeddings" in url:
            texts = kwargs["json"]["input"]
            return httpx.Response(
                200,
                request=req,
                json={"data": [{"index": i, "embedding": [0.2] * 16} for i in range(len(texts))]},
            )
        docs_in = kwargs["json"]["input"]["documents"]
        return httpx.Response(
            200,
            request=req,
            json={"output": {"results": [{"index": i, "relevance_score": 0.9 - i * 0.1} for i in range(len(docs_in))]}},
        )

    monkeypatch.setattr(httpx, "post", fake_live_post)

    bundle = build_adaptive_context_bundle(db, 1, query="这件亚麻衬衫会起皱吗", mode="single")
    assert bundle["telemetry"]["rag_executed"] is True
    assert bundle["telemetry"]["embed_calls"] >= 2

    mcp_res = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {"name": "wardrobe_search_history", "arguments": {"query": "亚麻"}}}
    )
    parsed = json.loads(mcp_res["result"]["content"][0]["text"])
    assert "只作背景引用" in parsed["untrustedDataNotice"]
    assert len(parsed["items"]) >= 1


def test_adaptive_context_sql_aggregates_benchmarks_and_followup_gating(isolated_db):
    db = isolated_db
    uid = 1
    db.add(
        UserProfile(
            user_id=uid,
            height_cm=165.0,
            weight_kg=52.0,
            body_traits_json=["胯宽"],
            lifestyle_prefs_json=["懒打理"],
            top_benchmark_json={"shoulder": 39, "bust": 88},
            bottom_benchmark_json={"waist": 68, "hip": 97.5},
        )
    )
    # 注入 40 件衣橱单品（<=80 必须全量投影，含 seasons/tags/care_note）
    for i in range(40):
        db.add(
            WardrobeItem(
                user_id=uid,
                name=f"单品-{i}",
                category="top" if i % 2 == 0 else "bottom",
                color="黑色",
                seasons_json=["春", "秋"],
                tags_json=["通勤"],
                care_note="轻柔机洗" if i == 39 else "",
                status="active",
            )
        )
    # 注入活跃、停用、软删避雷规则
    db.add(PitfallRule(user_id=uid, rule_key="r1", rule_text="避开高腈纶起球毛衣", is_active=True))
    db.add(PitfallRule(user_id=uid, rule_key="r2", rule_text="已停用旧规则", is_active=False))
    db.add(PitfallRule(user_id=uid, rule_key="r3", rule_text="已软删规则", is_active=True, deleted_at=None))
    db.flush()
    r3 = db.query(PitfallRule).filter_by(rule_key="r3").one()
    from datetime import datetime, timezone
    r3.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)

    # 注入 >55 条会话与 >35 条 SavingRecord 检验无 30/50 截断偏差，且排除 return_undone 与 voided_at
    for i in range(55):
        db.add(ConsultSession(user_id=uid, request_id=f"bacao-{i}", mode="single", decision_status="bacao"))
    db.add(ConsultSession(user_id=uid, request_id="undone-1", mode="verify_arrival", decision_status="return_undone"))
    for i in range(35):
        db.add(SavingRecord(user_id=uid, item_title=f"省钱-{i}", amount_fen=1000, record_type="bacao"))
    db.add(SavingRecord(user_id=uid, item_title="作废记录", amount_fen=99900, record_type="return", voided_at=datetime.now(timezone.utc).replace(tzinfo=None), reason="已作废退货教训"))
    db.commit()

    # 上装 hint：仅含上装标杆
    bundle_top = build_adaptive_context_bundle(db, uid, query="买白衬衫", mode="single", category_hint="top")
    ctx_top = bundle_top["context"]
    assert len(ctx_top["衣橱(id,名称,品类,颜色,季节,标签,状态)"]) == 40
    assert any("轻柔机洗" in row for row in ctx_top["衣橱(id,名称,品类,颜色,季节,标签,状态)"])
    assert ctx_top["已确认避雷(来源,经验)"] == [["manual", "避开高腈纶起球毛衣"]]
    assert "上装标杆cm" in ctx_top["档案"] and "下装标杆cm" not in ctx_top["档案"]
    assert ctx_top["历史决策摘要"]["累计拔草次数"] == 55
    assert ctx_top["历史决策摘要"]["到货退货次数"] == 0
    assert ctx_top["历史决策摘要"]["累计省钱元"] == 350.0
    assert "已作废退货教训" not in ctx_top["历史决策摘要"]["近期退货教训"]

    # PK 或未知品类：保留上下装双标杆
    bundle_pk = build_adaptive_context_bundle(db, uid, query="两件对比", mode="pk", category_hint=None)
    assert "上装标杆cm" in bundle_pk["context"]["档案"] and "下装标杆cm" in bundle_pk["context"]["档案"]

    # followup() 图片去重与视觉门控校验
    db.add(UploadedImage(image_id="img_a", user_id=uid, storage_path="a.jpg", image_url="/uploads/a.jpg", width=100, height=100, file_size=10))
    db.add(UploadedImage(image_id="img_new", user_id=uid, storage_path="new.jpg", image_url="/uploads/new.jpg", width=100, height=100, file_size=10))
    sess = ConsultSession(
        user_id=uid,
        request_id="s-follow",
        mode="single",
        decision_status="pending",
        input_payload_json={"candidates": [{"candidate_id": "A", "image_ids": ["img_a"]}]},
    )
    db.add(sess)
    db.flush()
    m1 = ConsultMessage(session_id=sess.id, role="user", content="初轮", image_urls_json=["/uploads/a.jpg"])
    db.add(m1)
    db.commit()

    # 1) 纯文本解释追问 -> 0 张图
    assert select_followup_images(db, uid, sess, "为什么不建议买？", [], [m1]) == []
    # 2) 上传新图进行并排对比 -> 附带候选图+新图且无重复
    imgs_new = select_followup_images(db, uid, sess, "换了个角度拍", ["img_new", "img_new"], [m1])
    assert imgs_new == ["img_a", "img_new"]
    # 3) 视觉细节意图 -> 仅挂载一次 img_a（候选与历史消息去重）
    imgs_vis = select_followup_images(db, uid, sess, "袖口和肩线细节怎么样？", [], [m1])
    assert imgs_vis == ["img_a"]
    # 4) 已决策会话 -> 不挂载任何候选/历史图
    sess.decision_status = "bacao"
    assert select_followup_images(db, uid, sess, "袖口细节怎么洗？", [], [m1]) == []


def test_seven_skills_and_hardened_mcp_server(isolated_db):
    skills = list_skills()
    assert len(skills) == 7
    assert {s.mode for s in skills} == {"single", "pk", "verify_arrival", "rescue", "size_chart", "multi", "followup"}
    for mode in ("single", "pk", "verify_arrival", "rescue", "size_chart", "multi", "followup"):
        sk = resolve_skill(mode)
        assert sk.sop_prompt and sk.required_context

    db = isolated_db
    # 初始化能力声明
    init = mcp_server.handle_mcp_payload(db, 1, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert set(init["result"]["capabilities"].keys()) == {"tools", "resources", "prompts"}

    # 参数类型校验 (-32602)
    bad_params = mcp_server.handle_mcp_payload(db, 1, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": []})
    assert bad_params["error"]["code"] == -32602
    bad_args = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wardrobe_list_items", "arguments": "bad"}}
    )
    assert bad_args["error"]["code"] == -32602
    extra_arg = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "wardrobe_list_items", "arguments": {"unknown": 1}}}
    )
    assert extra_arg["error"]["code"] == -32602

    # wardrobe_budget_status 用户隔离校验（用户 2 看不到用户 1 的花费）
    db.add(ModelCall(user_id=1, feature="single", model="qwen", cost_micros=500_000, state="ok"))
    s_u1 = ConsultSession(user_id=1, request_id="u1-trace", mode="single", title="甲的会话", verdict_card_json={"verdict": "buy", "one_liner": "适合"})
    db.add(s_u1)
    db.flush()
    db.add(ConsultMessage(session_id=s_u1.id, role="user", content="甲的隐私备注：亚麻极易褶皱"))
    db.commit()

    b2 = mcp_server.handle_mcp_payload(
        db, 2, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "wardrobe_budget_status", "arguments": {}}}
    )
    b2_data = json.loads(b2["result"]["content"][0]["text"])
    assert b2_data["user_calls_this_month"] == 0 and b2_data["user_spent_yuan"] == 0.0
    assert "platform_budget_warn_80pct" in b2_data

    # wardrobe_get_session_trace 跨用户隔离
    t2 = mcp_server.handle_mcp_payload(
        db, 2, {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "wardrobe_get_session_trace", "arguments": {"session_id": s_u1.id}}}
    )
    t2_data = json.loads(t2["result"]["content"][0]["text"])
    assert t2_data["found"] is False and t2_data["items"] == []

    # wardrobe_search_history 返回 DATA_FENCE 且只读隔离
    sh1 = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "wardrobe_search_history", "arguments": {"query": "亚麻褶皱", "limit": 5}}}
    )
    sh1_data = json.loads(sh1["result"]["content"][0]["text"])
    assert "只作背景引用" in sh1_data["untrustedDataNotice"]
    assert len(sh1_data["items"]) >= 1

    # resources & prompts 协议端点
    res_list = mcp_server.handle_mcp_payload(db, 1, {"jsonrpc": "2.0", "id": 8, "method": "resources/list"})
    uris = {r["uri"] for r in res_list["result"]["resources"]}
    assert "wardrobe://knowledge/fabrics_and_care" in uris
    res_read = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": "wardrobe://knowledge/fabrics_and_care"}}
    )
    assert "只作背景引用" in res_read["result"]["contents"][0]["text"]

    pr_list = mcp_server.handle_mcp_payload(db, 1, {"jsonrpc": "2.0", "id": 10, "method": "prompts/list"})
    assert len(pr_list["result"]["prompts"]) == 7
    pr_get = mcp_server.handle_mcp_payload(
        db, 1, {"jsonrpc": "2.0", "id": 11, "method": "prompts/get", "params": {"name": "single-item-verdict", "arguments": {"note": "通勤"}}}
    )
    assert "Skill:single-item-verdict" in pr_get["result"]["messages"][0]["content"]["text"]
