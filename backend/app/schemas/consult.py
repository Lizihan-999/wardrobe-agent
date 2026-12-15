from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field


class CandidateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    image_ids: list[str]
    note: str = ""
    price_fen: int | None = None


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    mode: Literal["single", "pk", "rescue"]
    persona: Literal["spicy", "gentle"] = "spicy"
    candidates: list[CandidateIn] = []
    wardrobe_item_id: int | None = None
    quick_tags: list[str] = []
    note: str = ""


class VerifyArrivalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    wardrobe_item_id: int
    tryon_image_ids: list[str] = []
    persona: Literal["spicy", "gentle"] = "spicy"
    note: str = ""


class FollowupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    content: str
    image_ids: list[str] = []


# --- 决策判别联合（action 为判别字段） ---


class BacaoDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["bacao"]
    expected_version: int
    reference_candidate_id: str = "A"
    amount_fen: int | None = None
    item_title: str = ""
    confirmed_pitfalls: list[str] = []


class BuyChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    status: Literal["pending_verify", "active"]
    paid_price_fen: int | None = None
    return_deadline: str | None = None


class BuyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["buy"]
    expected_version: int
    choices: list[BuyChoice]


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
    amount_fen: int | None = None
    confirmed_pitfalls: list[str] = []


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
    risk_level: str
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
    verdict: str
    detected_price_fen: int | None = None
    fit_comment: str = ""
    care_comment: str = ""
    match_comment: str = ""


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
    detected_price_fen: int | None = None
    evidence_quality: str = "high"
    missing_evidence: list[str] = []
    size_advice: SizeAdvice | None = None
    deception_radar: list[DeceptionRadarItem] = []
    wardrobe_match: WardrobeMatch
    pk_comparison: PkComparison | None = None
    suggested_pitfalls: list[str] = []
