"""买前拔草 APP_ENV=beta 端到端全业务流程仿真测试（子进程隔离，零外网调用）。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from fastapi.testclient import TestClient
import httpx
from openai import OpenAI
from PIL import Image
import pytest


def _png_bytes(color: str = "navy") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (240, 320), color).save(buf, "PNG")
    return buf.getvalue()


def test_business_flow_beta_simulation_subprocess(tmp_path):
    """外层 pytest 用例：在子进程中以 APP_ENV=beta & BETA_DATA_DIR=tmp_path 启动完整真实链路。"""
    if os.environ.get("WARDROBE_SIM_SUBPROCESS") == "1":
        _run_beta_business_flow_inner(tmp_path)
        return

    (tmp_path / ".isolated-sim").touch()
    env = dict(
        os.environ,
        PYTHONUTF8="1",
        WARDROBE_SIM_SUBPROCESS="1",
        APP_ENV="beta",
        BETA_DATA_DIR=str(tmp_path),
        MOCK_LLM="false",
        SEED_DEMO_DATA="false",
        WX_APP_ID="wx-offline",
        WX_APP_SECRET="unused-sim-only",
        INVITE_CODE="sim-invite-2026",
        LLM_API_KEY="sim-only-key",
        LLM_BASE_URL="https://unused.invalid/v1",
        LLM_MODEL="qwen3.7-flash",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        DAILY_CALLS_PER_USER="50",
        MAX_MEMBERS="30",
        MONTHLY_BUDGET_YUAN="10",
    )
    res = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", "--tb=short", __file__],
        cwd=Path(__file__).parents[1],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
    )
    print(res.stdout.decode(errors="replace"))
    assert res.returncode == 0


def _run_beta_business_flow_inner(tmp_path: Path):
    from app.config import settings
    from app.database import engine
    from app.models import Base
    from app.main import app
    from app.services import llm_agent

    assert not settings.demo_mode
    Base.metadata.drop_all(engine)

    captured_prompts: list[list[dict]] = []
    queued_answers: list[dict] = []

    def fake_wx_get(url, params, **kwargs):
        return httpx.Response(
            200,
            json={"openid": params["js_code"], "session_key": "sim-secret"},
            request=httpx.Request("GET", url),
        )

    def fake_model_transport(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        parts = body["messages"][1]["content"]
        captured_prompts.append(parts)
        ans = queued_answers.pop(0) if queued_answers else {
            "verdict": "caution",
            "one_liner": "需要对照衣橱与尺码标杆综合评估",
            "candidate_meta": {"A": {"name": "通勤针织开衫", "category": "top", "color": "米白"}},
        }
        return httpx.Response(
            200,
            json={
                "id": "sim",
                "created": 1,
                "object": "chat.completion",
                "model": settings.llm_model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(ans, ensure_ascii=False)},
                    }
                ],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
            },
        )

    orig_wx_get = httpx.get
    orig_client = llm_agent._client
    httpx.get = fake_wx_get
    llm_agent._client = lambda: OpenAI(
        api_key="sim-only",
        base_url=settings.llm_base_url,
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(fake_model_transport)),
    )

    try:
        with TestClient(app) as client:
            def login_user(code: str) -> dict[str, str]:
                r = client.post("/api/account/login", json={"code": code, "invite": settings.invite_code})
                assert r.status_code == 200, r.text
                return {"Authorization": f"Bearer {r.json()['token']}"}

            def upload_img(hdrs: dict[str, str], color: str = "navy") -> dict:
                r = client.post("/api/upload", files={"file": ("item.png", _png_bytes(color), "image/png")}, headers=hdrs)
                assert r.status_code == 200, r.text
                return r.json()

            hdr_a = login_user("beta_user_a")
            hdr_b = login_user("beta_user_b")

            # 1. Onboarding 档案更新 + 尺码表提取预览
            prof = client.put(
                "/api/profile",
                headers=hdr_a,
                json={
                    "height_cm": 164,
                    "weight_kg": 53,
                    "body_traits": ["胯宽"],
                    "lifestyle_prefs": ["懒打理"],
                    "top_benchmark": {"shoulder": 39, "bust": 88},
                    "bottom_benchmark": {"waist": 68, "hip": 97.5},
                },
            )
            assert prof.status_code == 200
            queued_answers.append({"matched_size": "M", "values": {"shoulder": 39, "bust": 92, "length": 58, "sleeve": 57}, "warnings": []})
            chart = client.post(
                "/api/profile/extract-size-chart",
                headers=hdr_a,
                data={"target_type": "top"},
                files={"file": ("chart.png", _png_bytes("white"), "image/png")},
            )
            assert chart.status_code == 200 and chart.json()["matched_size"] == "M"
            assert "[Skill:size-chart-fit]" in captured_prompts[-1][0]["text"]

            # 2. 播种 15 件衣橱单品 + 1 条有效避雷 + 1 条软删避雷
            for idx in range(15):
                im = upload_img(hdr_a, "gray" if idx % 2 else "blue")
                w = client.post(
                    "/api/wardrobe",
                    headers=hdr_a,
                    json={
                        "name": f"衣橱基础款-{idx}",
                        "image_id": im["image_id"],
                        "category": "top" if idx % 2 == 0 else "bottom",
                        "color": "黑色" if idx % 2 else "白色",
                        "seasons": ["春", "秋"],
                        "tags": ["通勤"],
                        "care_note": "机洗套袋" if idx == 14 else "",
                        "status": "active",
                    },
                )
                assert w.status_code == 200

            client.post("/api/profile/pitfall-rules", headers=hdr_a, json={"rule_text": "避开高腈纶粗针毛衣"})
            del_rule = client.post("/api/profile/pitfall-rules", headers=hdr_a, json={"rule_text": "已软删规则不可见"}).json()
            client.delete(f"/api/profile/pitfall-rules/{del_rule['id']}", headers=hdr_a)

            # 3. 发起单件鉴款（验证 15 件全注入 + Skill 注入 + 软删过滤）
            cand_img = upload_img(hdr_a, "red")
            queued_answers.append(
                {
                    "verdict": "caution",
                    "one_liner": "版型尚可但建议到货试穿确认袖长",
                    "candidate_meta": {"A": {"name": "米白通勤衬衫", "category": "top", "color": "米白"}},
                }
            )
            s1 = client.post(
                "/api/consult/analyze",
                headers=hdr_a,
                json={
                    "request_id": "sim-analyze-1",
                    "mode": "single",
                    "quick_tags": ["通勤穿", "懒打理怕吃灰"],
                    "note": "这件米白亚麻衬衫会起皱吗",
                    "candidates": [{"candidate_id": "A", "image_ids": [cand_img["image_id"]], "price_fen": 29900}],
                },
            )
            assert s1.status_code == 200, s1.text
            sid1 = s1.json()["id"]
            prompt_text_1 = captured_prompts[-1][0]["text"]
            assert "[Skill:single-item-verdict]" in prompt_text_1
            assert "衣橱基础款-0" in prompt_text_1 and "衣橱基础款-14" in prompt_text_1
            assert "机洗套袋" in prompt_text_1
            assert "避开高腈纶粗针毛衣" in prompt_text_1
            assert "已软删规则不可见" not in prompt_text_1
            assert "参考资料(仅作背景引用)" in prompt_text_1

            # 4. 购买入库待核验 -> 到货试穿终审 -> 确认退货（写入 '袖口偏紧'）
            buy = client.post(
                f"/api/consult/{sid1}/decision",
                headers={**hdr_a, "Idempotency-Key": secrets.token_hex(8)},
                json={
                    "action": "buy",
                    "expected_version": 1,
                    "choices": [{"candidate_id": "A", "status": "pending_verify", "paid_price_fen": 29900}],
                },
            )
            assert buy.status_code == 200, buy.text
            item_id = buy.json()["created_item_ids"][0]

            tryon_img = upload_img(hdr_a, "green")
            queued_answers.append({"verdict": "return", "one_liner": "袖口偏紧且面料偏透建议退货"})
            ver = client.post(
                "/api/consult/verify-arrival",
                headers=hdr_a,
                json={
                    "request_id": "sim-verify-1",
                    "wardrobe_item_id": item_id,
                    "tryon_image_ids": [tryon_img["image_id"]],
                    "note": "实拍袖口有点紧",
                },
            )
            assert ver.status_code == 200, ver.text
            vsid = ver.json()["id"]

            ret = client.post(
                f"/api/consult/{vsid}/decision",
                headers={**hdr_a, "Idempotency-Key": secrets.token_hex(8)},
                json={
                    "action": "return_arrival",
                    "expected_version": 1,
                    "expected_item_version": 1,
                    "amount_fen": 29900,
                    "confirmed_pitfalls": ["袖口偏紧"],
                },
            )
            assert ret.status_code == 200, ret.text

            # 5. 退货后再次鉴款：确认 '袖口偏紧' 进入上下文
            queued_answers.append({"verdict": "caution", "one_liner": "已参考袖口偏紧历史避雷"})
            re1 = client.post(
                "/api/consult/analyze",
                headers=hdr_a,
                json={
                    "request_id": "sim-reconsult-after-return",
                    "mode": "single",
                    "note": "再看另一件长袖衬衫",
                    "candidates": [{"candidate_id": "A", "image_ids": [upload_img(hdr_a, "yellow")["image_id"]]}],
                },
            )
            assert re1.status_code == 200, re1.text
            re1_text = captured_prompts[-1][0]["text"]
            assert "袖口偏紧" in re1_text
            assert '"累计省钱元":299.0' in re1_text

            # 6. 撤销退货 -> 再次鉴款：确认 0 '袖口偏紧' 且 0 作废 SavingRecord
            undo = client.post(
                f"/api/wardrobe/{item_id}/undo-return",
                headers={**hdr_a, "Idempotency-Key": secrets.token_hex(8)},
                json={"expected_item_version": 2},
            )
            assert undo.status_code == 200, undo.text

            queued_answers.append({"verdict": "buy", "one_liner": "撤销退货后干净重评"})
            re2_sid = client.post(
                "/api/consult/analyze",
                headers=hdr_a,
                json={
                    "request_id": "sim-reconsult-after-undo",
                    "mode": "single",
                    "note": "重新评估基础衬衫",
                    "candidates": [{"candidate_id": "A", "image_ids": [cand_img["image_id"]]}],
                },
            ).json()["id"]
            re2_text = captured_prompts[-1][0]["text"]
            assert "袖口偏紧" not in re2_text
            assert '"累计省钱元":0.0' in re2_text
            assert '"到货退货次数":0' in re2_text

            # 7. followup 视觉门控与去重校验（pending 会话）
            queued_answers.append({"reply": "因为亚麻容易起皱。", "updated_verdict_card": None, "change_reasons": []})
            f_text = client.post(
                f"/api/consult/{re2_sid}/followup",
                headers=hdr_a,
                json={"expected_version": 1, "content": "为什么不建议买？", "image_ids": []},
            )
            assert f_text.status_code == 200, f_text.text
            assert sum(1 for p in captured_prompts[-1] if p["type"] == "image_url") == 0

            new_tryon = upload_img(hdr_a, "purple")
            queued_answers.append({"reply": "对比实拍后肩线贴合。", "updated_verdict_card": None, "change_reasons": ["补充实拍"]})
            f_vis = client.post(
                f"/api/consult/{re2_sid}/followup",
                headers=hdr_a,
                json={"expected_version": 2, "content": "换个角度对比", "image_ids": [new_tryon["image_id"]]},
            )
            assert f_vis.status_code == 200, f_vis.text
            vis_urls = [p["image_url"]["url"] for p in captured_prompts[-1] if p["type"] == "image_url"]
            assert len(vis_urls) == 2 and len(set(vis_urls)) == 2

            # 8. routers/wardrobe.py 动态 _agent() 修复校验（平铺拆解走真实 llm_agent）
            flatlay_img = upload_img(hdr_a, "teal")
            queued_answers.append(
                {
                    "items": [
                        {
                            "name": "蓝白条纹衬衫",
                            "category": "top",
                            "color": "蓝白",
                            "seasons": ["春", "秋"],
                            "tags": ["通勤"],
                            "bbox": {"left": 50, "top": 50, "right": 450, "bottom": 450},
                            "occluded": False,
                        }
                    ]
                }
            )
            multi = client.post(
                "/api/wardrobe/analyze-multi",
                headers=hdr_a,
                json={"image_id": flatlay_img["image_id"], "note": "平铺拆解"},
            )
            assert multi.status_code == 200 and len(multi.json()["items"]) == 1
            assert "[Skill:multi-item-flatlay]" in captured_prompts[-1][0]["text"]

            # 9. /api/mcp 端到端协议、数据隔离与只读验证
            mcp_init = client.post("/api/mcp", headers=hdr_a, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert set(mcp_init.json()["result"]["capabilities"].keys()) == {"tools", "resources", "prompts"}

            mcp_hist = client.post(
                "/api/mcp",
                headers=hdr_a,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "wardrobe_search_history", "arguments": {"query": "亚麻衬衫"}}},
            )
            hist_data = json.loads(mcp_hist.json()["result"]["content"][0]["text"])
            assert "只作背景引用" in hist_data["untrustedDataNotice"]

            # 用户 B 不能查到用户 A 的会话轨迹与模型消耗
            b_trace = client.post(
                "/api/mcp",
                headers=hdr_b,
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wardrobe_get_session_trace", "arguments": {"session_id": re2_sid}}},
            )
            assert json.loads(b_trace.json()["result"]["content"][0]["text"])["found"] is False

            b_budget = client.post(
                "/api/mcp",
                headers=hdr_b,
                json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "wardrobe_budget_status", "arguments": {}}},
            )
            b_budget_data = json.loads(b_budget.json()["result"]["content"][0]["text"])
            assert b_budget_data["user_calls_this_month"] == 0 and b_budget_data["user_spent_yuan"] == 0.0
    finally:
        httpx.get = orig_wx_get
        llm_agent._client = orig_client
