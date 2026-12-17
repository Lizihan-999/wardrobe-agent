from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_BM_MEASUREMENT_KEYS = {"shoulder", "bust", "waist", "hip", "length", "sleeve"}
_BM_NUM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米)?\s*$", re.IGNORECASE)


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    height_cm: float | None = Field(default=None, ge=50, le=260, allow_inf_nan=False)
    weight_kg: float | None = Field(default=None, ge=15, le=300, allow_inf_nan=False)
    skin_tone: str | None = Field(default=None, max_length=64)
    body_traits: list[str] | None = None
    lifestyle_prefs: list[str] | None = None
    top_benchmark: dict | None = None
    bottom_benchmark: dict | None = None
    default_persona: Literal["spicy", "gentle"] | None = None

    @field_validator("top_benchmark", "bottom_benchmark", mode="before")
    @classmethod
    def _normalize_benchmark_dict(cls, v):
        if v is None or not isinstance(v, dict):
            return v
        out: dict = {}
        for k, raw_val in v.items():
            if k in _BM_MEASUREMENT_KEYS and raw_val is not None and not isinstance(raw_val, bool):
                num: float | None = None
                if isinstance(raw_val, (int, float)):
                    num = float(raw_val)
                elif isinstance(raw_val, str):
                    m = _BM_NUM_RE.match(raw_val)
                    if m:
                        num = float(m.group(1))
                min_cm = 4.0 if k == "sleeve" else 10.0
                if num is not None and math.isfinite(num) and min_cm <= num <= 250.0:
                    out[k] = round(num, 1)
                    continue
            out[k] = raw_val
        return out


class SizeChartPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["top", "bottom"]
    matched_size: str | None = None
    unit: str = "cm"
    values: dict
    warnings: list[str] = []


class SavingRecordCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_title: str = Field(min_length=1, max_length=128)
    image_url: str | None = Field(default=None, max_length=256)
    amount_fen: int | None = Field(default=None, ge=0, le=1000000000)
    reason: str = Field("", max_length=300)
    record_type: Literal["bacao", "return"] = "bacao"


class PitfallRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_text: str


class PitfallRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
