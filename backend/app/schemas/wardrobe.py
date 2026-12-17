from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .consult import Deadline

CATEGORIES = ("top", "bottom", "outer", "dress", "shoes_acc")
STATUSES = ("pending_verify", "active", "idle", "returned", "archived")


class WardrobeItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    image_id: str
    category: Literal["top", "bottom", "outer", "dress", "shoes_acc"]
    color: str = ""
    seasons: list[str] = []
    tags: list[str] = []
    care_note: str = ""
    status: Literal["pending_verify", "active", "idle", "returned", "archived"] = "active"
    paid_price_fen: int | None = Field(default=None, ge=0, le=1000000000)
    return_deadline: Deadline | None = None


class WardrobeItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    category: Literal["top", "bottom", "outer", "dress", "shoes_acc"] | None = None
    color: str | None = None
    seasons: list[str] | None = None
    tags: list[str] | None = None
    care_note: str | None = None
    status: Literal["pending_verify", "active", "idle", "returned", "archived"] | None = None
    paid_price_fen: int | None = Field(default=None, ge=0, le=1000000000)
    return_deadline: Deadline | None = None


class AnalyzeMultiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_id: str
    note: str = Field("", max_length=1200)


class MultiConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_ids: list[str]
    overrides: dict[str, WardrobeItemUpdate] | None = None


class UndoReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_item_version: int
