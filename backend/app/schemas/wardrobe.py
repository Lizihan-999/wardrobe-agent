from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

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
    paid_price_fen: int | None = None
    return_deadline: str | None = None


class WardrobeItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    category: Literal["top", "bottom", "outer", "dress", "shoes_acc"] | None = None
    color: str | None = None
    seasons: list[str] | None = None
    tags: list[str] | None = None
    care_note: str | None = None
    status: Literal["pending_verify", "active", "idle", "returned", "archived"] | None = None
    paid_price_fen: int | None = None
    return_deadline: str | None = None


class AnalyzeMultiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_id: str
    note: str = ""


class MultiConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_ids: list[str]


class UndoReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_item_version: int
