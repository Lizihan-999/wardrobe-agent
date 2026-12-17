"""买前拔草 7 模态 Skill 注册表：从 `app/skills/*/SKILL.md` 加载并内置安全回退。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"


@dataclass(frozen=True)
class WardrobeSkill:
    id: str
    mode: str
    name: str
    description: str
    required_context: tuple[str, ...]
    output_schema: Literal["Card", "Answer", "Chart", "Flatlay"]
    inject_history: bool
    sop_prompt: str


_BUILTIN_SKILLS: tuple[WardrobeSkill, ...] = (
    WardrobeSkill(
        id="single-item-verdict",
        mode="single",
        name="单件鉴款与防吃灰评估",
        description="结合已有衣橱、身形标杆、避雷本与面料知识，对单件待购商品给出买/谨慎/拔草判决。",
        required_context=("wardrobe", "pitfalls", "benchmarks", "history_summary", "rag_kb"),
        output_schema="Card",
        inject_history=True,
        sop_prompt="核查证据清晰度，对照完整衣橱识别搭配与重复，严格依据标杆与避雷规则给出判决。",
    ),
    WardrobeSkill(
        id="multi-item-pk",
        mode="pk",
        name="多款横向 PK 选款",
        description="在 2~3 件候选商品之间进行面料、版型、价格、尺码标杆与衣橱复用率的横向对比决策。",
        required_context=("wardrobe", "pitfalls", "benchmarks", "history_summary", "rag_kb"),
        output_schema="Card",
        inject_history=True,
        sop_prompt="逐一评估全部候选并给出 pk_comparison，必要时返回 all_run 且保留上下装双标杆。",
    ),
    WardrobeSkill(
        id="arrival-verification",
        mode="verify_arrival",
        name="到货试穿终审复核",
        description="对照电商原款图与用户到货试穿/细节实拍，评估色差、版型还原度、合身度与去留建议。",
        required_context=("wardrobe", "pitfalls", "benchmarks", "history_summary", "rag_kb"),
        output_schema="Card",
        inject_history=True,
        sop_prompt="对照原款与实拍核查肩线、臀胯、长度与色差变化，区分已确认证据与无法确认项。",
    ),
    WardrobeSkill(
        id="wardrobe-rescue",
        mode="rescue",
        name="旧衣盘活与断舍离评估",
        description="针对衣橱吃灰单品给出在役主力单品的低成本穿搭组合，或判断是否建议断舍离。",
        required_context=("wardrobe", "pitfalls", "benchmarks", "history_summary", "rag_kb"),
        output_schema="Card",
        inject_history=True,
        sop_prompt="优先复用 active 主力单品盘活旧衣；存在硬伤或高维护冲突时建议 declutter。",
    ),
    WardrobeSkill(
        id="size-chart-fit",
        mode="size_chart",
        name="尺码表结构化提取",
        description="从商品尺码表截图中高精度提取对应上装或下装的唯一明确厘米尺码标杆。",
        required_context=("benchmarks",),
        output_schema="Chart",
        inject_history=False,
        sop_prompt="只读取唯一或明确选中的厘米数值行，模糊或多行未标选时填 null 并给出 warnings。",
    ),
    WardrobeSkill(
        id="multi-item-flatlay",
        mode="multi",
        name="一图多件平铺拆解",
        description="从换季整理或多件平铺实拍合照中定位至多 12 件独立衣物并输出归一化坐标框与元数据。",
        required_context=("wardrobe",),
        output_schema="Flatlay",
        inject_history=False,
        sop_prompt="识别独立完整衣物，输出 0~1000 归一化 bbox 与品类/颜色/季节/标签，禁止拆分部件。",
    ),
    WardrobeSkill(
        id="consult-followup",
        mode="followup",
        name="多轮追问与证据修订",
        description="基于既有鉴款会话、历史对话与按需图像/证据，解答用户疑问并在出现有效新证据时修订 VerdictCard。",
        required_context=("wardrobe", "pitfalls", "benchmarks", "history_summary", "rag_kb"),
        output_schema="Answer",
        inject_history=True,
        sop_prompt="无新证据时不改卡片；仅在 pending 状态且出现有效新证据时修订 updated_verdict_card。",
    ),
)

_MODE_ORDER = ("single", "pk", "verify_arrival", "rescue", "size_chart", "multi", "followup")


def _parse_skill_md(path: Path) -> WardrobeSkill | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not raw.startswith("---"):
        return None
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return None
    frontmatter, body = parts[1], parts[2].strip()
    meta: dict[str, str] = {}
    for line in frontmatter.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip()
    skill_id = meta.get("id") or path.parent.name
    mode = meta.get("mode", "")
    name = meta.get("name", skill_id)
    description = meta.get("description", "")
    req_ctx = tuple(x.strip() for x in meta.get("required_context", "").split(",") if x.strip())
    output_schema = meta.get("output_schema", "Card")
    if output_schema not in ("Card", "Answer", "Chart", "Flatlay"):
        output_schema = "Card"
    inject_history = meta.get("inject_history", "true").lower() in ("true", "1", "yes")
    if not mode:
        return None
    return WardrobeSkill(
        id=skill_id,
        mode=mode,
        name=name,
        description=description,
        required_context=req_ctx,
        output_schema=output_schema,  # type: ignore[arg-type]
        inject_history=inject_history,
        sop_prompt=body,
    )


def _load_registry() -> tuple[WardrobeSkill, ...]:
    by_id: dict[str, WardrobeSkill] = {s.id: s for s in _BUILTIN_SKILLS}
    if SKILLS_DIR.is_dir():
        for md_path in sorted(SKILLS_DIR.glob("*/SKILL.md")):
            parsed = _parse_skill_md(md_path)
            if parsed is not None:
                by_id[parsed.id] = parsed
    order_index = {m: idx for idx, m in enumerate(_MODE_ORDER)}
    return tuple(sorted(by_id.values(), key=lambda s: (order_index.get(s.mode, 99), s.id)))


_SKILLS: tuple[WardrobeSkill, ...] = _load_registry()
_BY_MODE: dict[str, WardrobeSkill] = {s.mode: s for s in _SKILLS}
_BY_ID: dict[str, WardrobeSkill] = {s.id: s for s in _SKILLS}


def list_skills() -> list[WardrobeSkill]:
    return list(_SKILLS)


def resolve_skill(mode_or_id: str) -> WardrobeSkill:
    if mode_or_id in _BY_MODE:
        return _BY_MODE[mode_or_id]
    if mode_or_id in _BY_ID:
        return _BY_ID[mode_or_id]
    raise KeyError(f"Unknown skill or mode: {mode_or_id}")
