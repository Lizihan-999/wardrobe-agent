from __future__ import annotations

from datetime import date
import math
from typing import Annotated, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


def _deadline(value: str) -> str:
    return date.fromisoformat(value).isoformat()


Deadline = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(_deadline)]


class FeedbackRequest(BaseModel):
    helpful: bool


class CandidateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    image_ids: list[str]
    note: str = Field("", max_length=1200)
    price_fen: int | None = Field(None, ge=0, le=1000000000)


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=64)
    mode: Literal["single", "pk", "rescue"]
    persona: Literal["spicy", "gentle"] = "spicy"
    candidates: list[CandidateIn] = []
    wardrobe_item_id: int | None = None
    quick_tags: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=12)
    note: str = Field("", max_length=1200)


class VerifyArrivalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=64)
    wardrobe_item_id: int
    tryon_image_ids: list[str] = []
    persona: Literal["spicy", "gentle"] = "spicy"
    note: str = Field("", max_length=1200)


class FollowupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    content: str = Field(max_length=1500)
    image_ids: list[str] = Field(default_factory=list, max_length=3)


# --- 决策判别联合（action 为判别字段） ---


class BacaoDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["bacao"]
    expected_version: int
    reference_candidate_id: str = "A"
    amount_fen: int | None = Field(None, ge=0, le=1000000000)
    item_title: str = ""
    reason: str = Field("", max_length=200)
    confirmed_pitfalls: list[Annotated[str, Field(max_length=512)]] = Field(default_factory=list, max_length=20)


class BuyChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    status: Literal["pending_verify", "active"]
    paid_price_fen: int | None = Field(None, ge=0, le=1000000000)
    return_deadline: Deadline | None = None
    category: Literal["top", "bottom", "outer", "dress", "shoes_acc"] | None = None


class BuyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["buy"]
    expected_version: int
    choices: list[BuyChoice] = Field(min_length=1, max_length=3)


class KeepArrivalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["keep_arrival"]
    expected_version: int
    expected_item_version: int


class ReturnArrivalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["return_arrival"]
    expected_version: int
    expected_item_version: int
    amount_fen: int | None = Field(None, ge=0, le=1000000000)
    reason: str = Field("", max_length=200)
    confirmed_pitfalls: list[Annotated[str, Field(max_length=512)]] = Field(default_factory=list, max_length=20)


class ConfirmRescueDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["confirm_rescue"]
    expected_version: int
    expected_item_version: int


class DeclutterItemDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["declutter_item"]
    expected_version: int
    expected_item_version: int


DecisionRequest = Annotated[
    Union[
        BacaoDecision,
        BuyDecision,
        KeepArrivalDecision,
        ReturnArrivalDecision,
        ConfirmRescueDecision,
        DeclutterItemDecision,
    ],
    Field(discriminator="action"),
]


# --- VerdictCard 输出契约 ---


class DeceptionRadarItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: str
    risk_level: Literal["high", "medium", "low"]
    detail: str


class MatchedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    image_url: str
    category: str
    color: str
    status: str


class WardrobeMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    matched_items: list[MatchedItem] = []
    clash_items: list[MatchedItem] = []
    styling_tips: list[str] = []


class SizeAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommended_size: str | None = None
    comparison_note: str = ""


class PkCandidateVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    verdict: Literal["buy", "caution", "run"]
    detected_price_fen: int | None = Field(None, ge=0)
    fit_comment: str = ""
    care_comment: str = ""
    match_comment: str = ""

    @field_validator("detected_price_fen", mode="before")
    @classmethod
    def _coerce_price(cls, v):
        if v is None or isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            if not math.isfinite(float(v)) or v < 0:
                return None
            return int(round(v))
        return None


class PkComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    winner_candidate_id: str | None
    reason: str
    candidates: list[PkCandidateVerdict] = []


class VerdictCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str
    verdict: str
    one_liner: str
    dust_prob: int | None = None
    dust_risk: Literal["high", "medium", "low", "unknown"] = "unknown"
    detected_price_fen: int | None = None
    evidence_quality: str = "low"
    missing_evidence: list[str] = []
    size_advice: SizeAdvice | None = None
    deception_radar: list[DeceptionRadarItem] = []
    wardrobe_match: WardrobeMatch
    pk_comparison: PkComparison | None = None
    suggested_pitfalls: list[str] = []
