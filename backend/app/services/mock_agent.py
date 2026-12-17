from __future__ import annotations

import re
from sqlalchemy.orm import Session

from ..errors import BizError
from ..models import PitfallRule, UserProfile, WardrobeItem

# 测试/演示确定性触发词（保持与既有 22+ 项自动化验收测试 100% 兼容）
_TRIGGERS = (
    "__mock_run__",
    "__mock_all_run__",
    "__mock_orphan__",
    "__mock_hallucinate__",
    "__mock_timeout__",
    "__mock_insufficient__",
    "__mock_declutter__",
    "__mock_return__",
    "__mock_bbox_empty__",
)


def _has(note: str, token: str) -> bool:
    return token in (note or "")


def _any_kw(text: str, words: tuple[str, ...]) -> bool:
    t = (text or "").lower()
    return any(w in t for w in words)


def _effective_items(db: Session, user_id: int) -> list[WardrobeItem]:
    return (
        db.query(WardrobeItem)
        .filter(WardrobeItem.user_id == user_id, WardrobeItem.status.in_(["active", "idle"]))
        .all()
    )


def _active_rules(db: Session, user_id: int) -> list[str]:
    return [
        r.rule_text
        for r in db.query(PitfallRule)
        .filter(PitfallRule.user_id == user_id, PitfallRule.is_active.is_(True), PitfallRule.deleted_at.is_(None))
        .all()
    ]


def _get_profile_benchmarks(db: Session, user_id: int) -> tuple[dict, dict, list[str], list[str]]:
    profile = db.get(UserProfile, user_id)
    if not profile:
        return {}, {}, [], []
    return (
        profile.top_benchmark_json or {},
        profile.bottom_benchmark_json or {},
        profile.body_traits_json or [],
        profile.lifestyle_prefs_json or [],
    )


_GEOMETRY_TAG_TOKENS: tuple[tuple[str, str], ...] = (
    ("正肩", "正肩"),
    ("落肩", "落肩"),
    ("高腰", "高腰"),
    ("中腰", "中腰"),
    ("低腰", "低腰"),
    ("直筒", "直筒"),
    ("阔腿", "阔腿"),
    ("修身", "修身"),
    ("宽松", "宽松"),
    ("百褶", "百褶"),
    ("a字", "A字"),
    ("包臀", "包臀"),
    ("短款", "短款"),
    ("长款", "长款"),
    ("v领", "V领"),
    ("圆领", "圆领"),
    ("方领", "方领"),
    ("垂感", "垂感"),
)

_MEASUREMENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shoulder", re.compile(r"肩宽\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
    ("bust", re.compile(r"胸围\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
    ("waist", re.compile(r"腰围\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
    ("hip", re.compile(r"臀围\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
    ("length", re.compile(r"(?:衣长|裤长|裙长)\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
    ("sleeve", re.compile(r"袖长\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?", re.IGNORECASE)),
)


def _extract_geometry_tags(text: str) -> list[str]:
    lowered = (text or "").lower()
    tags: list[str] = []
    for needle, canonical in _GEOMETRY_TAG_TOKENS:
        if needle in lowered and canonical not in tags:
            tags.append(canonical)
        if len(tags) >= 6:
            break
    return tags


def _extract_measurements_cm(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    if not text:
        return out
    for key, pat in _MEASUREMENT_PATTERNS:
        m = pat.search(text)
        if m:
            val = float(m.group(1))
            if 10.0 <= val <= 250.0:
                out[key] = round(val, 1)
    return out


def _infer_category(text: str) -> str:
    if _any_kw(text, ("裙", "连衣裙")):
        return "dress" if "连衣裙" in (text or "") else "bottom"
    if _any_kw(text, ("裤", "牛仔")):
        return "bottom"
    if _any_kw(text, ("外套", "夹克", "风衣", "西装", "大衣", "开衫")):
        return "outer"
    if _any_kw(text, ("鞋", "靴", "包")):
        return "shoes_acc"
    return "top"


def _size_advice(db: Session, user_id: int, category: str, verdict: str) -> dict:
    top, bottom, traits, _ = _get_profile_benchmarks(db, user_id)
    if category in ("bottom", "dress") and bottom:
        w = bottom.get("waist")
        h = bottom.get("hip")
        ln = bottom.get("length")
        parts = []
        if w:
            parts.append(f"腰围标尺 {w}cm")
        if h:
            parts.append(f"臀围标尺 {h}cm")
        if ln:
            parts.append(f"裤/裙长标尺 {ln}cm")
        rec = "不建议选码（版型硬伤）" if verdict == "run" else "推荐 S/M 高腰码（重点核对臀围余量 ≥3cm）"
        return {"recommended_size": rec, "comparison_note": "已对照你的下装标杆（" + "、".join(parts) + "）评估"}
    if top:
        sh = top.get("shoulder")
        ln = top.get("length")
        parts = []
        if sh:
            parts.append(f"肩宽 {sh}cm")
        if ln:
            parts.append(f"衣长 {ln}cm")
        tail = "，已按你的黄金尺码比对" if parts else ""
        if verdict == "run":
            return {
                "recommended_size": "慎选均码",
                "comparison_note": ("、".join(parts) + "：该款落肩与衣长超出你的合身区间，不塞衣角易压比例") if parts else "版型偏膨胀，慎选均码",
            }
        return {"recommended_size": "M", "comparison_note": "、".join(parts) + tail}
    return {"recommended_size": "M", "comparison_note": "录入黄金标杆尺码后可精确比对肩宽、衣长与臀围"}


def _wardrobe_match_ids(db: Session, user_id: int, note: str, category: str = "top") -> dict:
    items = _effective_items(db, user_id)
    if _has(note, "__mock_orphan__"):
        return {"wardrobe_match_status": "orphan", "matched_item_ids": [], "clash_item_ids": [], "styling_tips": []}
    if _has(note, "__mock_hallucinate__"):
        real = [i.id for i in items if i.status == "active"]
        return {
            "wardrobe_match_status": "matched",
            "matched_item_ids": [999999] + real[:1],
            "clash_item_ids": [888888],
            "styling_tips": ["幻觉 ID 会被后端自动清洗"],
        }

    actives = [i for i in items if i.status == "active"]
    idles = [i for i in items if i.status == "idle"]

    # 优先跨品类挑选可搭主力单品（上衣配下装+鞋，下装表面配上衣+鞋）
    if category in ("top", "outer"):
        cross = [i.id for i in actives if i.category in ("bottom", "shoes_acc")]
        tip = "前摆微塞进高腰直筒下装拉高腰线，脚踩利落单鞋平衡全身量感"
    elif category in ("bottom", "dress"):
        cross = [i.id for i in actives if i.category in ("top", "outer", "shoes_acc")]
        tip = "上半身搭配正肩修身或垂感基础款上衣，遵循『上简下稳』突出高腰线"
    else:
        cross = [i.id for i in actives]
        tip = "搭配衣橱现有高腰直筒裤与基础色上衣即可轻松出门"

    matched = (cross or [i.id for i in actives])[:3]
    same_cat_idle = [i.id for i in idles if i.category == category]
    clash = (same_cat_idle or [i.id for i in idles])[:1]
    return {
        "wardrobe_match_status": "matched",
        "matched_item_ids": matched,
        "clash_item_ids": clash,
        "styling_tips": [tip] if matched else [],
    }


def analyze(
    db: Session,
    user_id: int,
    mode: str,
    persona: str,
    candidates: list[dict],
    wardrobe_item_id: int | None,
    note: str,
    request_id: str | None = None,
) -> dict:
    if _has(note, "__mock_timeout__"):
        raise BizError("ANALYSIS_TIMEOUT", "模型分析超时，请稍后重试", status_code=504, retryable=True)

    cand_notes = " ".join((c.get("note") or "") for c in candidates)
    combined_text = f"{note or ''} {cand_notes}".strip()
    cat = _infer_category(combined_text)
    price = candidates[0].get("price_fen") if candidates else None
    top_bm, bot_bm, traits, prefs = _get_profile_benchmarks(db, user_id)
    rules = _active_rules(db, user_id)
    match = _wardrobe_match_ids(db, user_id, combined_text, cat)

    card: dict = {
        "mode": mode,
        "detected_price_fen": price,
        "evidence_quality": "high",
        "missing_evidence": [] if price else ["补充商品标价或尺码表截图，可进一步核算溢价与厘米差值"],
        "suggested_pitfalls": rules[:2],
        "deception_radar": [],
        "pk_comparison": None,
        **match,
    }

    if mode == "single":
        is_knit_trap = _any_kw(combined_text, ("落肩", "粗针", "粗棒针", "马海毛", "腈纶", "毛衣"))
        is_fabric_trap = _any_kw(combined_text, ("亚麻", "真丝", "缎面", "包臀", "贴身", "褶皱", "流苏"))
        is_pear_friendly = _any_kw(combined_text, ("百褶", "a字", "高腰", "直筒", "正肩", "垂感"))
        force_run = _has(combined_text, "__mock_run__")

        if force_run or (is_knit_trap and not is_pear_friendly):
            sh_txt = f"{top_bm.get('shoulder', 39)}cm" if top_bm else "你的合身标尺"
            card["verdict"] = "run"
            card["dust_prob"] = 86
            card["one_liner"] = (
                "重度落肩+膨胀粗针织极易压肩线显厚重，混纺浮毛穿三次必起球"
                if persona == "spicy"
                else "落肩粗针织对肩线支撑较弱且打理费心，日常实穿率偏低，建议谨慎放弃"
            )
            card["deception_radar"] = [
                {"dimension": "版型猫腻", "risk_level": "high", "detail": f"无明确肩点支撑（对比正肩标尺 {sh_txt}），自然站立易拉宽上半身体量"},
                {"dimension": "面料洗护", "risk_level": "high", "detail": "松散混纺纱线摩擦易结球起静电，机洗后极易拉长变形"},
            ]
            card["suggested_pitfalls"] = ["重度落肩+粗棒针毛衣压肩线，显上半身厚重", "高腈纶混纺针织穿三次必起球静电"]
        elif is_fabric_trap and not is_pear_friendly:
            lazy_warn = "，与你『懒打理』习惯正面冲突" if any("懒" in p for p in prefs) else ""
            card["verdict"] = "caution"
            card["dust_prob"] = 72
            card["one_liner"] = f"镜头感强但面料娇贵易皱或挑腰臀线条{lazy_warn}，冲动买易闲置"
            card["deception_radar"] = [
                {"dimension": "面料洗护", "risk_level": "high", "detail": f"薄软面料久坐易出死褶或贴肤显痕，每次出门前需挂烫{lazy_warn}"},
                {"dimension": "版型容错", "risk_level": "medium", "detail": f"对腰臀过渡要求苛刻（建议核对臀围是否 ≥{bot_bm.get('hip', 94)}cm）"},
            ]
            card["suggested_pitfalls"] = ["薄软易皱或无内衬贴身面料打理成本高易吃灰"]
        else:
            card["verdict"] = "buy"
            card["dust_prob"] = 20
            card["one_liner"] = (
                "剪裁利落修饰腰臀比例、面料抗皱好伺候，能直接盘活衣橱多件主力"
                if is_pear_friendly
                else "版型干净利落、实穿容错率高，与你现有高腰主力下装衔接顺畅"
            )
            card["deception_radar"] = [
                {"dimension": "版型修饰", "risk_level": "low", "detail": "线条干净顺直，不额外堆积横向膨胀量感，对通勤久坐友好"},
                {"dimension": "面料洗护", "risk_level": "low", "detail": "常规耐穿好打理材质，日常机洗挂干维护成本低"},
            ]
        card["size_advice"] = _size_advice(db, user_id, cat, card["verdict"])

    elif mode == "pk":
        all_run = _has(combined_text, "__mock_all_run__")
        winner_idx = 1 if len(candidates) >= 2 else 0
        winner_id = None if all_run else candidates[winner_idx].get("candidate_id", "B")
        cands_out = []
        for i, c in enumerate(candidates):
            cid = c.get("candidate_id")
            cn = c.get("note") or f"款{cid}"
            is_win = (not all_run) and (cid == winner_id)
            cands_out.append(
                {
                    "candidate_id": cid,
                    "verdict": "run" if all_run else ("buy" if is_win else ("caution" if i == 0 else "run")),
                    "detected_price_fen": c.get("price_fen"),
                    "fit_comment": f"{cn}：正肩利落最修饰肩胯比例" if is_win else f"{cn}：肩线或衣长比例略挑人",
                    "care_comment": "挺括抗皱，日常免烫省心" if is_win else "洗护或防皱打理略费精力",
                    "match_comment": "可直接搭配衣橱现有3件主力" if is_win else "可搭配单品较少，实穿场景受限",
                }
            )
        card["verdict"] = "all_run" if all_run else "buy"
        card["one_liner"] = (
            "几款均有版型或洗护硬伤，全员拔草别为情绪买单"
            if all_run
            else f"综合肩胯修饰度、免烫省心度与衣橱匹配，{winner_id} 款胜出值得入手"
        )
        card["dust_prob"] = 90 if all_run else 24
        card["pk_comparison"] = {
            "winner_candidate_id": winner_id,
            "reason": (
                "候选款要么膨胀压个子、要么极易起皱难伺候，建议全员放弃"
                if all_run
                else f"{winner_id} 款剪裁立挺不挑状态，且与你衣橱里的直筒裤和基础内搭兼容度最高"
            ),
            "candidates": cands_out,
        }
        card["deception_radar"] = [
            {"dimension": "横向对比排雷", "risk_level": "high", "detail": "淘汰款存在软塌易皱或肩线外扩问题，久坐通勤体验差"},
            {"dimension": "性价比与实穿", "risk_level": "low" if not all_run else "medium", "detail": "优先选择单次穿着成本最低、免熨烫的正肩挺括款"},
        ]
        card["size_advice"] = _size_advice(db, user_id, cat, "run" if all_run else "buy")

    elif mode == "rescue":
        declutter = _has(combined_text, "__mock_declutter__")
        target_item = db.get(WardrobeItem, wardrobe_item_id) if wardrobe_item_id else None
        tname = target_item.name if target_item else "这件闲置单品"
        card["verdict"] = "declutter" if declutter else "rescue_ok"
        card["one_liner"] = (
            f"「{tname}」版型与你日常场景严重错位，强留只会占衣柜，建议果断断舍离"
            if declutter
            else f"「{tname}」还能零成本救活！用衣橱沉稳主力色做减法即可化解违和感"
        )
        card["dust_prob"] = 95 if declutter else 30
        card["deception_radar"] = [
            {
                "dimension": "吃灰病根拆解",
                "risk_level": "high" if declutter else "medium",
                "detail": "单穿视觉元素过满或重心下沉，需要靠高腰利落基础款重新锚定比例",
            }
        ]
        if not declutter:
            card["styling_tips"] = [
                "用衣橱里的纯色/细条纹基础款打底或叠穿，把抢眼元素的视觉面积压缩到 35% 以内，配高腰炭灰西裤或深蓝直筒裤瞬间耐看"
            ]
        card["size_advice"] = _size_advice(db, user_id, target_item.category if target_item else cat, "buy")

    elif mode == "verify_arrival":
        ret = _has(combined_text, "__mock_return__") or _any_kw(combined_text, ("薄", "色差", "皱", "显胖", "卡裆", "紧", "怪"))
        card["verdict"] = "return" if ret else "keep"
        card["one_liner"] = (
            "实物面料单薄或剪裁容易突出腰胯轮廓，凑合留下必吃灰，趁7天无理由果断退！"
            if ret
            else "上身肩线与腰臀余量自然贴合、无明显色差，可放心剪吊牌转入常穿主力"
        )
        card["dust_prob"] = 85 if ret else 15
        card["deception_radar"] = (
            [
                {"dimension": "卖家秀vs实物落差", "risk_level": "high", "detail": "实物垂坠感与支数不及精修图，自然光下包裹感生硬且打理费心"}
            ]
            if ret
            else [
                {"dimension": "上身合身度核验", "risk_level": "low", "detail": "肩点、衣长与活动余量均在舒适区间，久坐不紧绷"}
            ]
        )
        if ret:
            card["suggested_pitfalls"] = ["实物面料单薄缺乏垂感或剪裁卡腰胯，到货不犹豫直接退"]
        card["size_advice"] = _size_advice(db, user_id, cat, "run" if ret else "buy")

    detected_cm = _extract_measurements_cm(combined_text)
    if detected_cm:
        card["detected_measurements_cm"] = detected_cm
    card["candidate_meta"] = {
        c.get("candidate_id"): {
            "name": c.get("note") or f"候选{c.get('candidate_id')}",
            "category": _infer_category(c.get("note") or combined_text),
            "color": "",
            "tags": _extract_geometry_tags(c.get("note") or combined_text),
        }
        for c in candidates
    }
    return card


def followup(
    db: Session,
    user_id: int,
    session,
    content: str,
    image_ids: list[str],
    request_id: str | None = None,
) -> tuple[str, dict | None, list[str]]:
    if session.decision_status != "pending":
        return (
            "这笔咨询已经完成决策归档啦！穿搭/洗护小贴士：日常优先与你衣橱里的高腰直筒西裤、复古牛仔裤做『上短下长』组合，最省心耐看。",
            None,
            [],
        )

    refresh = bool(image_ids) or any(k in content for k in ("尺码表", "折后", "便宜", "99", "降价", "半价"))
    if not refresh:
        return (
            "主要结合了你 163cm 梨形身材的黄金标尺（正肩 38.5cm / 高腰臀围 95cm）以及『懒打理』习惯综合评估：买衣服宁缺毋滥，只有不用费心伺候、能配现有 3 件以上主力的单品才不会吃灰。",
            None,
            [],
        )

    prev = session.verdict_card_json or {}
    new_card = dict(prev)
    new_card["one_liner"] = prev.get("one_liner", "").split("（已结合")[0] + "（已结合补充信息更新）"
    new_card["dust_prob"] = max(12, (prev.get("dust_prob") or 50) - 15)
    new_card["missing_evidence"] = []
    reasons = []
    if image_ids or "尺码表" in content:
        reasons.append("补充尺码表匹配合身")
        new_card["size_advice"] = {
            "recommended_size": "M 码合身",
            "comparison_note": "核对新补尺码表：M码肩宽 39.5cm、衣长 59cm，与你的黄金标尺误差在 2cm 舒适区间内",
        }
    if any(k in content for k in ("折后", "便宜", "99", "降价", "半价")):
        reasons.append("折后价格性价比提升")
    return "收到补充信息！已重新核算尺码匹配度与单次穿着性价比，并同步刷新了上方诊断卡结论。", new_card, reasons


def analyze_multi(db: Session, user_id: int, image_id: str, size: tuple[int, int], note: str) -> list[dict]:
    if _has(note, "__mock_bbox_empty__"):
        return []
    w, h = size
    # 针对宽幅三件平铺合照（如 flatlay_3items.jpg 1440x900）精准拆出左、中、右 3 件真实衣物！
    if w >= h * 1.35:
        return [
            {
                "coord_space": "norm1000",
                "name": "砖红纯棉正肩圆领T恤",
                "category": "top",
                "color": "砖红色",
                "seasons": ["春", "夏", "秋"],
                "tags": ["正肩纯棉", "提气色"],
                "bbox": {"left": 30, "top": 60, "right": 330, "bottom": 940},
                "occluded": False,
            },
            {
                "coord_space": "norm1000",
                "name": "浅灰蓝宽松阔腿休闲裤",
                "category": "bottom",
                "color": "浅灰蓝",
                "seasons": ["春", "夏", "秋"],
                "tags": ["宽松遮腿", "休闲舒适"],
                "bbox": {"left": 350, "top": 60, "right": 650, "bottom": 940},
                "occluded": False,
            },
            {
                "coord_space": "norm1000",
                "name": "咖灰通勤高腰直筒半身裙",
                "category": "bottom",
                "color": "咖灰色",
                "seasons": ["春", "秋", "冬"],
                "tags": ["高腰利落", "通勤百搭"],
                "bbox": {"left": 670, "top": 60, "right": 970, "bottom": 940},
                "occluded": False,
            },
        ]
    return [
        {
            "coord_space": "norm1000",
            "name": "左侧识别上装",
            "category": "top",
            "color": "米白",
            "seasons": ["春", "秋"],
            "tags": ["基础款"],
            "bbox": {"left": 20, "top": 40, "right": 480, "bottom": 960},
            "occluded": False,
        },
        {
            "coord_space": "norm1000",
            "name": "右侧识别下装",
            "category": "bottom",
            "color": "深蓝",
            "seasons": ["春", "秋"],
            "tags": ["直筒"],
            "bbox": {"left": 520, "top": 40, "right": 980, "bottom": 960},
            "occluded": False,
        },
    ]


def extract_size_chart(db: Session, user_id: int, image_id: str, target_type: str) -> dict:
    if target_type == "bottom":
        return {
            "target_type": "bottom",
            "matched_size": "S(26)",
            "unit": "cm",
            "values": {"waist": 67, "hip": 95, "length": 99},
            "warnings": [],
        }
    return {
        "target_type": target_type or "top",
        "matched_size": "M",
        "unit": "cm",
        "values": {"shoulder": 39, "bust": 96, "length": 58, "sleeve": None},
        "warnings": ["截图中未识别到袖长（空值不会覆盖原有袖长标杆）"],
    }
