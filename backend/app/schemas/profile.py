from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    height_cm: float | None = None
    weight_kg: float | None = None
    skin_tone: str | None = None
    body_traits: list[str] | None = None
    lifestyle_prefs: list[str] | None = None
    top_benchmark: dict | None = None
    bottom_benchmark: dict | None = None
    default_persona: Literal["spicy", "gentle"] | None = None


class SizeChartPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["top", "bottom"]
    matched_size: str | None = None
    unit: str = "cm"
    values: dict
    warnings: list[str] = []


class SavingRecordCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_title: str
    image_url: str | None = None
    amount_fen: int | None = None
    reason: str = ""
    record_type: Literal["bacao", "return"] = "bacao"


class PitfallRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_text: str


class PitfallRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
