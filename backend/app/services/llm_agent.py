from __future__ import annotations

import asyncio
import base64
import json
import re

from sqlalchemy.orm import Session

from ..config import settings
from ..errors import BizError
from ..models import PitfallRule, UploadedImage, UserProfile, WardrobeItem

_SYSTEM = (
    "你是「买前拔草 & 防吃灰买手」的毒舌搭配顾问。"
    "只批评衣服的版型、面料、价格与洗护成本，严禁对用户身材外貌进行羞辱性评价。"
    "只输出合法 JSON，不要输出多余文字。"
)


def _client():
    from openai import AsyncOpenAI

    return AsyncOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url or None,
        timeout=35.0,
        max_retries=0,
    )


def _strip_json(text: str) -> str:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.DOTALL)
    return m.group(0) if m else text


def _image_data_url(db: Session, user_id: int, image_id: str) -> str:
    img = db.query(UploadedImage).filter(
        UploadedImage.image_id == image_id, UploadedImage.user_id == user_id
    ).first()
    if not img:
        raise BizError("IMAGE_NOT_FOUND", "图片不存在", status_code=404)
    from .image_service import uploads_root

    path = uploads_root() / img.storage_path
    if not path.is_file():
        raise BizError("IMAGE_NOT_FOUND", "图片文件不存在", status_code=404)
    b64 = base64.b64encode(path.read_bytes()).decode()
    return f"data:image/jpeg;base64,{b64}"


def _wardrobe_context(db: Session, user_id: int) -> str:
    items = (
        db.query(WardrobeItem)
        .filter(WardrobeItem.user_id == user_id, WardrobeItem.status.in_(["active", "idle"]))
        .all()
    )
    rules = [
        r.rule_text
        for r in db.query(PitfallRule)
        .filter(PitfallRule.user_id == user_id, PitfallRule.is_active.is_(True))
        .all()
    ]
    profile = db.get(UserProfile, user_id)
    lines = [f"衣橱(id,name,category,color,status): {[(i.id, i.name, i.category, i.color, i.status) for i in items]}"]
    lines.append(f"避雷规则: {rules}")
    if profile:
        lines.append(f"黄金尺码(top): {profile.top_benchmark_json}")
    return "\n".join(lines)


def _run(coro):
    return asyncio.run(coro)


async def _chat_json(messages: list[dict], request_id: str | None) -> dict:
    client = _client()
    try:
        resp = await client.chat.completions.create(
            model=settings.llm_model or "gpt-4o",
            messages=messages,
            temperature=0.3,
        )
    except asyncio.TimeoutError:
        raise BizError("ANALYSIS_TIMEOUT", "模型分析超时", status_code=504, retryable=True, request_id=request_id) from None
    except Exception as exc:  # 网络/鉴权等
        raise BizError("MODEL_UNAVAILABLE", f"模型服务不可用：{exc}", status_code=503, retryable=True, request_id=request_id) from None

    text = resp.choices[0].message.content or ""
    for attempt in range(2):
        try:
            return json.loads(_strip_json(text))
        except json.JSONDecodeError:
            if attempt == 0:
                try:
                    resp = await client.chat.completions.create(
                        model=settings.llm_model or "gpt-4o",
                        messages=messages + [{"role": "assistant", "content": text}, {"role": "user", "content": "上面的输出不是合法 JSON，请只输出合法 JSON。"}],
                        temperature=0.0,
                    )
                    text = resp.choices[0].message.content or ""
                except Exception:
                    pass
    raise BizError("INVALID_MODEL_OUTPUT", "模型输出非法 JSON", status_code=502, retryable=True, request_id=request_id)


def analyze(db: Session, user_id: int, mode: str, persona: str, candidates: list[dict], wardrobe_item_id: int | None, note: str, request_id: str | None = None) -> dict:
    ctx = _wardrobe_context(db, user_id)
    image_urls = []
    for c in candidates:
        for iid in c.get("image_ids", []):
            image_urls.append(_image_data_url(db, user_id, iid))
    user_msg = [
        {
            "type": "text",
            "text": (
                f"请对服装进行鉴款分析。模式={mode}，人格={persona}。\n候选={json.dumps(candidates, ensure_ascii=False)}\n"
                f"备注={note}\n\n上下文：\n{ctx}\n\n"
                "请返回：{mode, verdict(按模式枚举), one_liner, dust_prob, detected_price_fen, evidence_quality, "
                "missing_evidence, size_advice, deception_radar, wardrobe_match_status, matched_item_ids, clash_item_ids, "
                "styling_tips, pk_comparison, suggested_pitfalls}"
            ),
        }
    ]
    for u in image_urls:
        user_msg.append({"type": "image_url", "image_url": {"url": u}})
    return _run(_chat_json([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user_msg}], request_id))


def followup(db: Session, user_id: int, session, content: str, image_ids: list[str], request_id: str | None = None) -> tuple[str, dict | None, list[str]]:
    ctx = _wardrobe_context(db, user_id)
    images = [_image_data_url(db, user_id, i) for i in image_ids]
    user_msg = [{"type": "text", "text": f"追问：{content}\n历史结论：{json.dumps(session.verdict_card_json or {}, ensure_ascii=False)}\n上下文：{ctx}\n请返回 JSON：reply、updated_verdict_card（可为 null）、change_reasons"}]
    for u in images:
        user_msg.append({"type": "image_url", "image_url": {"url": u}})
    data = _run(_chat_json([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user_msg}], request_id))
    return data.get("reply", ""), data.get("updated_verdict_card"), data.get("change_reasons", [])


def analyze_multi(db: Session, user_id: int, image_id: str, size: tuple[int, int], note: str, request_id: str | None = None) -> list[dict]:
    url = _image_data_url(db, user_id, image_id)
    prompt = (
        "你是服装目标检测助手。识别图片中可独立录入衣橱的服装，左上角为原点，宽高归一化到 0~1000。"
        "bbox 必须使用具名对象 {left, top, right, bottom}，禁止数组。"
        "不识别衣架/背景/印刷图案，不拆分袖子领口，严重遮挡标 occluded=true。"
        f"只输出 JSON：{{'coord_space':'norm1000','items':[{{'name','category','color','seasons','tags','bbox':{{'left','top','right','bottom'}},'occluded'}}]}}。备注：{note}"
    )
    data = _run(
        _chat_json(
            [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]},
            ],
            request_id,
        )
    )
    return data.get("items", [])
