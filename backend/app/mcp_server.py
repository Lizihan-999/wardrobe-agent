"""买前拔草标准 MCP Server（JSON-RPC 2.0 HTTP `/api/mcp` 与 stdio 模式，严格只读与用户隔离）。"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .database import SessionLocal
from .deps import get_current_user_id, get_db
from .errors import BizError
from .models import ConsultMessage, ConsultSession, ModelCall, PitfallRule, SavingRecord, UserProfile, WardrobeItem
from .services.metering import is_budget_warn_active, periods
from .services.rag_pipeline import DATA_FENCE, KNOWLEDGE_DIR, WardrobeRagPipeline
from .services.skill_registry import list_skills, resolve_skill

router = APIRouter(tags=["mcp"])

READ_ONLY_MODE = True
_MAX_SNIPPET_CHARS = 350
_MAX_PAYLOAD_CHARS = 16_000
_rag = WardrobeRagPipeline()


class _InvalidParamsError(ValueError):
    pass


def _truncate_snippet(text: str, limit: int = _MAX_SNIPPET_CHARS) -> str:
    s = (text or "").replace("\x00", "").strip()
    if len(s) <= limit:
        return s
    return s[: limit - 3] + "..."


def _bounded_json_text(data: dict[str, Any], max_chars: int = _MAX_PAYLOAD_CHARS) -> str:
    encoded = json.dumps(data, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return encoded
    # 逐步裁剪列表字段，确保始终返回合法 JSON
    trimmed = dict(data)
    for key in ("items", "rules", "return_lessons", "skills"):
        if isinstance(trimmed.get(key), list):
            arr = list(trimmed[key])
            while arr and len(json.dumps({**trimmed, key: arr, "truncated": True}, ensure_ascii=False)) > max_chars:
                arr.pop()
            trimmed[key] = arr
            trimmed["truncated"] = True
    encoded = json.dumps(trimmed, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return encoded
    return json.dumps(
        {
            "untrustedDataNotice": DATA_FENCE,
            "truncated": True,
            "summary": encoded[: max(200, max_chars - 200)],
        },
        ensure_ascii=False,
    )


MCP_TOOLS = [
    {
        "name": "wardrobe_list_items",
        "description": "查询当前用户衣橱单品摘要（含在役、吃灰、待核验单品）。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["active", "idle", "pending_verify", "returned", "archived"],
                    "description": "可选状态过滤 active/idle/pending_verify/returned/archived",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "wardrobe_get_pitfalls",
        "description": "查询当前用户已启用的避雷规则经验列表。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "wardrobe_get_profile_benchmarks",
        "description": "获取用户身高体重、身材特征与上装/下装尺码标杆。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "wardrobe_decision_memory",
        "description": "获取用户历史买前拔草、入手、到货退货决策次数、累计省钱金额与近期退货教训。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "wardrobe_budget_status",
        "description": "查询当前用户本月模型调用情况与平台 80% 预算预警标志（不含其他用户明细或任何密钥）。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "wardrobe_search_history",
        "description": "按需混合检索当前用户历史鉴款结论、退货教训与服饰面料/版型知识库（只读、带数据隔离围栏）。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 200},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                "include_kb": {"type": "boolean"},
            },
        },
    },
    {
        "name": "wardrobe_get_session_trace",
        "description": "查询当前用户指定鉴款会话的决策状态与历史消息轨迹（严格 user_id 隔离）。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["session_id"],
            "properties": {
                "session_id": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "wardrobe_list_skills",
        "description": "列出买前拔草支持的全部 7 个模态 Skill 定义与上下文/输出契约。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
]

_TOOL_MAP = {t["name"]: t for t in MCP_TOOLS}


def _validate_tool_args(tool_name: str, args: dict[str, Any]) -> None:
    tool = _TOOL_MAP.get(tool_name)
    if not tool:
        return
    schema = tool["inputSchema"]
    props = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        extra = set(args.keys()) - set(props.keys())
        if extra:
            raise _InvalidParamsError(f"Unexpected arguments: {sorted(extra)}")
    for req in schema.get("required", []):
        if req not in args or args[req] is None:
            raise _InvalidParamsError(f"Missing required argument: {req}")
    for key, val in args.items():
        spec = props.get(key)
        if not spec:
            continue
        expected_type = spec.get("type")
        if expected_type == "string":
            if not isinstance(val, str):
                raise _InvalidParamsError(f"Argument '{key}' must be a string")
            if "minLength" in spec and len(val.strip()) < spec["minLength"]:
                raise _InvalidParamsError(f"Argument '{key}' is too short")
            if "maxLength" in spec and len(val) > spec["maxLength"]:
                raise _InvalidParamsError(f"Argument '{key}' exceeds maxLength")
            if "enum" in spec and val not in spec["enum"]:
                raise _InvalidParamsError(f"Argument '{key}' must be one of {spec['enum']}")
        elif expected_type == "integer":
            if not isinstance(val, int) or isinstance(val, bool):
                raise _InvalidParamsError(f"Argument '{key}' must be an integer")
            if "minimum" in spec and val < spec["minimum"]:
                raise _InvalidParamsError(f"Argument '{key}' must be >= {spec['minimum']}")
            if "maximum" in spec and val > spec["maximum"]:
                raise _InvalidParamsError(f"Argument '{key}' must be <= {spec['maximum']}")
        elif expected_type == "boolean":
            if not isinstance(val, bool):
                raise _InvalidParamsError(f"Argument '{key}' must be a boolean")


def _decision_memory_payload(db: Session, uid: int) -> dict[str, Any]:
    bacao_cnt = (
        db.query(func.count(ConsultSession.id))
        .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "bacao")
        .scalar()
        or 0
    )
    bought_cnt = (
        db.query(func.count(ConsultSession.id))
        .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "bought")
        .scalar()
        or 0
    )
    returned_cnt = (
        db.query(func.count(ConsultSession.id))
        .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "returned")
        .scalar()
        or 0
    )
    undone_sids = {
        sid
        for (sid,) in db.query(ConsultSession.id)
        .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "return_undone")
        .all()
    }
    saving_q = db.query(func.coalesce(func.sum(SavingRecord.amount_fen), 0)).filter(
        SavingRecord.user_id == uid,
        SavingRecord.voided_at.is_(None),
        SavingRecord.record_type.in_(["bacao", "return"]),
    )
    if undone_sids:
        saving_q = saving_q.filter((SavingRecord.session_id.is_(None)) | (~SavingRecord.session_id.in_(undone_sids)))
    saved_fen = int(saving_q.scalar() or 0)

    ret_q = (
        db.query(SavingRecord)
        .filter(
            SavingRecord.user_id == uid,
            SavingRecord.voided_at.is_(None),
            SavingRecord.record_type == "return",
            SavingRecord.reason != "",
        )
        .order_by(SavingRecord.id.desc())
    )
    if undone_sids:
        ret_q = ret_q.filter((SavingRecord.session_id.is_(None)) | (~SavingRecord.session_id.in_(undone_sids)))
    ret_sessions = (
        db.query(ConsultSession)
        .filter(ConsultSession.user_id == uid, ConsultSession.decision_status == "returned")
        .order_by(ConsultSession.id.desc())
        .limit(10)
        .all()
    )
    lessons: list[str] = []
    seen_lessons: set[str] = set()
    for raw_txt in (
        [s.reason for s in ret_q.limit(10).all() if s.reason]
        + [
            str((cs.verdict_card_json or {}).get("one_liner", "")).strip()
            for cs in ret_sessions
            if cs.id not in undone_sids and str((cs.verdict_card_json or {}).get("one_liner", "")).strip()
        ]
    ):
        snippet = _truncate_snippet(raw_txt, 200)
        if snippet and snippet not in seen_lessons:
            seen_lessons.add(snippet)
            lessons.append(snippet)
        if len(lessons) >= 5:
            break
    return {
        "bacao_count": int(bacao_cnt),
        "bought_count": int(bought_cnt),
        "returned_count": int(returned_cnt),
        "saved_yuan": round(saved_fen / 100, 2),
        "return_lessons": lessons,
    }


def _call_tool(db: Session, uid: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name not in _TOOL_MAP:
        raise KeyError(name)
    if not READ_ONLY_MODE or not _TOOL_MAP[name].get("annotations", {}).get("readOnlyHint", False):
        raise PermissionError("MCP server is strictly read-only")
    _validate_tool_args(name, args)

    if name == "wardrobe_list_items":
        q = select(WardrobeItem).where(WardrobeItem.user_id == uid)
        status = args.get("status")
        if isinstance(status, str) and status:
            q = q.where(WardrobeItem.status == status)
        limit = min(50, int(args.get("limit", 50)))
        rows = db.scalars(q.order_by(WardrobeItem.id.desc()).limit(limit)).all()
        return {
            "items": [
                {
                    "id": r.id,
                    "name": _truncate_snippet(r.name, 128),
                    "category": r.category,
                    "color": _truncate_snippet(r.color, 64),
                    "seasons": r.seasons_json or [],
                    "tags": r.tags_json or [],
                    "status": r.status,
                }
                for r in rows
            ]
        }

    if name == "wardrobe_get_pitfalls":
        rows = db.scalars(
            select(PitfallRule)
            .where(PitfallRule.user_id == uid, PitfallRule.is_active.is_(True), PitfallRule.deleted_at.is_(None))
            .order_by(PitfallRule.id.desc())
            .limit(50)
        ).all()
        return {
            "rules": [
                {"id": r.id, "rule_text": _truncate_snippet(r.rule_text, _MAX_SNIPPET_CHARS), "source": r.source}
                for r in rows
            ]
        }

    if name == "wardrobe_get_profile_benchmarks":
        p = db.get(UserProfile, uid)
        return {
            "profile": None
            if not p
            else {
                "height_cm": p.height_cm,
                "weight_kg": p.weight_kg,
                "skin_tone": p.skin_tone,
                "body_traits": p.body_traits_json or [],
                "lifestyle_prefs": p.lifestyle_prefs_json or [],
                "top_benchmark": p.top_benchmark_json or {},
                "bottom_benchmark": p.bottom_benchmark_json or {},
            }
        }

    if name == "wardrobe_decision_memory":
        return _decision_memory_payload(db, uid)

    if name == "wardrobe_budget_status":
        _, month = periods()
        calls = db.scalars(
            select(ModelCall).where(ModelCall.user_id == uid, ModelCall.started_at >= month)
        ).all()
        user_yuan = round(sum(c.cost_micros for c in calls) / 1e6, 6)
        warn_active = is_budget_warn_active(db)
        return {
            "user_calls_this_month": len(calls),
            "user_spent_yuan": user_yuan,
            "monthly_budget_yuan": settings.monthly_budget_yuan,
            "platform_budget_warn_80pct": warn_active,
        }

    if name == "wardrobe_search_history":
        query = str(args["query"]).strip()
        limit = min(20, int(args.get("limit", 5)))
        include_kb = bool(args.get("include_kb", True))
        res = _rag.retrieve(
            db,
            uid,
            mode="followup",
            note=query,
            has_past_reference=True,
            top_k=limit,
            live=False,
            send=False,
            include_kb=include_kb,
            include_history=True,
            bypass_gate=True,
        )
        items = [
            {
                "doc_id": ex["doc_id"],
                "source_type": ex["source_type"],
                "title": _truncate_snippet(ex["title"], 120),
                "excerpt": _truncate_snippet(ex["excerpt"], _MAX_SNIPPET_CHARS),
            }
            for ex in res["excerpts"][:limit]
        ]
        return {"untrustedDataNotice": DATA_FENCE, "items": items}

    if name == "wardrobe_get_session_trace":
        sid = int(args["session_id"])
        session = db.scalars(
            select(ConsultSession).where(ConsultSession.id == sid, ConsultSession.user_id == uid)
        ).first()
        if not session:
            return {"untrustedDataNotice": DATA_FENCE, "found": False, "session": None, "items": []}
        msgs = db.scalars(
            select(ConsultMessage)
            .where(ConsultMessage.session_id == session.id)
            .order_by(ConsultMessage.id.asc())
            .limit(20)
        ).all()
        card = session.verdict_card_json or {}
        return {
            "untrustedDataNotice": DATA_FENCE,
            "found": True,
            "session": {
                "id": session.id,
                "mode": session.mode,
                "title": _truncate_snippet(session.title, 128),
                "decision_status": session.decision_status,
                "verdict": card.get("verdict"),
                "one_liner": _truncate_snippet(str(card.get("one_liner") or ""), _MAX_SNIPPET_CHARS),
                "verdict_revision": session.verdict_revision,
            },
            "items": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": _truncate_snippet(m.content, _MAX_SNIPPET_CHARS),
                    "verdict_revision_after": m.verdict_revision_after,
                }
                for m in msgs
            ],
        }

    if name == "wardrobe_list_skills":
        return {
            "skills": [
                {
                    "id": s.id,
                    "mode": s.mode,
                    "name": s.name,
                    "description": s.description,
                    "required_context": list(s.required_context),
                    "output_schema": s.output_schema,
                    "inject_history": s.inject_history,
                }
                for s in list_skills()
            ]
        }

    raise KeyError(name)


def _list_resources() -> list[dict[str, str]]:
    resources = [
        {"uri": "wardrobe://items/active", "name": "在役与吃灰衣橱清单", "mimeType": "application/json"},
        {"uri": "wardrobe://pitfalls/active", "name": "当前生效避雷规则", "mimeType": "application/json"},
        {"uri": "wardrobe://profile/benchmarks", "name": "身形与尺码标杆档案", "mimeType": "application/json"},
        {"uri": "wardrobe://knowledge/index", "name": "领域知识库目录", "mimeType": "application/json"},
    ]
    if KNOWLEDGE_DIR.is_dir():
        for md in sorted(KNOWLEDGE_DIR.glob("*.md")):
            resources.append(
                {
                    "uri": f"wardrobe://knowledge/{md.stem}",
                    "name": f"领域知识：{md.stem}",
                    "mimeType": "text/markdown",
                }
            )
    return resources


def _read_resource(db: Session, uid: int, uri: str) -> dict[str, Any]:
    if uri == "wardrobe://items/active":
        text = _bounded_json_text(_call_tool(db, uid, "wardrobe_list_items", {}))
        return {"uri": uri, "mimeType": "application/json", "text": text}
    if uri == "wardrobe://pitfalls/active":
        text = _bounded_json_text(_call_tool(db, uid, "wardrobe_get_pitfalls", {}))
        return {"uri": uri, "mimeType": "application/json", "text": text}
    if uri == "wardrobe://profile/benchmarks":
        text = _bounded_json_text(_call_tool(db, uid, "wardrobe_get_profile_benchmarks", {}))
        return {"uri": uri, "mimeType": "application/json", "text": text}
    if uri == "wardrobe://knowledge/index":
        files = [md.stem for md in sorted(KNOWLEDGE_DIR.glob("*.md"))] if KNOWLEDGE_DIR.is_dir() else []
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps({"files": files}, ensure_ascii=False)}
    if uri.startswith("wardrobe://knowledge/"):
        stem = uri.removeprefix("wardrobe://knowledge/")
        if not stem or "/" in stem or "\\" in stem or ".." in stem:
            raise KeyError(uri)
        target = (KNOWLEDGE_DIR / f"{stem}.md").resolve()
        if not target.is_relative_to(KNOWLEDGE_DIR.resolve()) or not target.is_file():
            raise KeyError(uri)
        content = target.read_text(encoding="utf-8")[: _MAX_PAYLOAD_CHARS - 128]
        return {"uri": uri, "mimeType": "text/markdown", "text": f"{DATA_FENCE}\n{content}"}
    raise KeyError(uri)


def _list_prompts() -> list[dict[str, Any]]:
    return [
        {
            "name": s.id,
            "description": s.description,
            "arguments": [{"name": "note", "description": "用户备注或关注点", "required": False}],
        }
        for s in list_skills()
    ]


def _get_prompt(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    skill = resolve_skill(name)
    note = str(arguments.get("note") or "").strip()
    text = f"[Skill:{skill.id} mode={skill.mode} output={skill.output_schema}]\n{skill.sop_prompt}"
    if note:
        text += f"\n用户关注：{note[:200]}"
    return {
        "description": skill.description,
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_mcp_payload(db: Session, uid: int, payload: Any) -> dict | None:
    if not isinstance(payload, dict):
        return _err(None, -32600, "Invalid Request: payload must be an object")

    req_id = payload.get("id")
    method = payload.get("method", "")
    if not isinstance(method, str) or not method:
        return _err(req_id, -32600, "Invalid Request: missing method")

    raw_params = payload.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _err(req_id, -32602, "Invalid params: params must be an object")

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "wardrobe-agent-mcp", "version": "2.1"},
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        if not isinstance(tool_name, str) or not tool_name:
            return _err(req_id, -32602, "Invalid params: tool name must be a non-empty string")
        raw_args = params.get("arguments")
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return _err(req_id, -32602, "Invalid params: arguments must be an object")
        try:
            data = _call_tool(db, uid, tool_name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": _bounded_json_text(data)}]},
            }
        except _InvalidParamsError as exc:
            return _err(req_id, -32602, str(exc))
        except BizError:
            raise
        except KeyError:
            return _err(req_id, -32601, f"Unknown tool: {tool_name}")
        except PermissionError as exc:
            return _err(req_id, -32001, str(exc))

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": _list_resources()}}
    if method == "resources/read":
        uri = params.get("uri", "")
        if not isinstance(uri, str) or not uri:
            return _err(req_id, -32602, "Invalid params: uri must be a non-empty string")
        try:
            content = _read_resource(db, uid, uri)
            return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [content]}}
        except BizError:
            raise
        except KeyError:
            return _err(req_id, -32602, f"Unknown resource uri: {uri}")

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": _list_prompts()}}
    if method == "prompts/get":
        name = params.get("name", "")
        if not isinstance(name, str) or not name:
            return _err(req_id, -32602, "Invalid params: prompt name must be a non-empty string")
        raw_args = params.get("arguments")
        if raw_args is None:
            p_args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            p_args = raw_args
        else:
            return _err(req_id, -32602, "Invalid params: arguments must be an object")
        try:
            return {"jsonrpc": "2.0", "id": req_id, "result": _get_prompt(name, p_args)}
        except KeyError:
            return _err(req_id, -32602, f"Unknown prompt: {name}")

    return _err(req_id, -32601, f"Method not found: {method}")


@router.post("/api/mcp")
async def mcp_http(request: Request, uid: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    try:
        payload = await request.json()
    except ValueError:
        return _err(None, -32700, "Parse error")
    resp = handle_mcp_payload(db, uid, payload)
    return resp or {"ok": True}


def main():
    parser = argparse.ArgumentParser(description="Wardrobe Agent MCP Server")
    parser.add_argument("--stdio", action="store_true")
    parser.add_argument("--user-id", type=int, default=1)
    args = parser.parse_args()
    if not args.stdio:
        print(json.dumps({"tools": [t["name"] for t in MCP_TOOLS]}, ensure_ascii=False))
        return
    with SessionLocal() as db:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except ValueError:
                out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            else:
                try:
                    out = handle_mcp_payload(db, args.user_id, payload)
                except BizError as exc:
                    req_id = payload.get("id") if isinstance(payload, dict) else None
                    out = _err(req_id, -32000, exc.message)
            if out is not None:
                sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    main()
