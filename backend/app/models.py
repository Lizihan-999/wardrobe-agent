from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class UploadedImage(Base):
    __tablename__ = "uploaded_images"

    image_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    storage_path: Mapped[str] = mapped_column(String(512))
    image_url: Mapped[str] = mapped_column(String(512))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    file_size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    height_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    skin_tone: Mapped[str] = mapped_column(String(64), default="")
    body_traits_json: Mapped[list] = mapped_column(JSON, default=list)
    lifestyle_prefs_json: Mapped[list] = mapped_column(JSON, default=list)
    top_benchmark_json: Mapped[dict] = mapped_column(JSON, default=dict)
    bottom_benchmark_json: Mapped[dict] = mapped_column(JSON, default=dict)
    default_persona: Mapped[str] = mapped_column(String(16), default="spicy")
    sizing_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive, onupdate=now_utc_naive)


class PitfallRule(Base):
    __tablename__ = "pitfall_rules"
    __table_args__ = (UniqueConstraint("user_id", "rule_key", name="uq_user_rule_key_orm"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    rule_key: Mapped[str] = mapped_column(String(256))
    rule_text: Mapped[str] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(16), default="manual")
    source_session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class WardrobeItem(Base):
    __tablename__ = "wardrobe_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(128))
    image_id: Mapped[str | None] = mapped_column(
        ForeignKey("uploaded_images.image_id"), nullable=True
    )
    image_url: Mapped[str] = mapped_column(String(512), default="")
    category: Mapped[str] = mapped_column(String(24))
    color: Mapped[str] = mapped_column(String(64), default="")
    seasons_json: Mapped[list] = mapped_column(JSON, default=list)
    tags_json: Mapped[list] = mapped_column(JSON, default=list)
    care_note: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(24), default="active")
    paid_price_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    candidate_id: Mapped[str | None] = mapped_column(String(8), nullable=True)
    return_deadline: Mapped[str | None] = mapped_column(String(16), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive, onupdate=now_utc_naive)


class ConsultSession(Base):
    __tablename__ = "consult_sessions"
    __table_args__ = (UniqueConstraint("user_id", "request_id", name="uq_user_request_id_orm"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    request_id: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(24))
    persona: Mapped[str] = mapped_column(String(16), default="spicy")
    title: Mapped[str] = mapped_column(String(256), default="")
    cover_image_url: Mapped[str] = mapped_column(String(512), default="")
    input_payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict_card_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verdict_revision: Mapped[int] = mapped_column(Integer, default=1)
    decision_status: Mapped[str] = mapped_column(String(24), default="pending")
    decision_payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    parent_session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive, onupdate=now_utc_naive)


class ConsultMessage(Base):
    __tablename__ = "consult_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("consult_sessions.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    image_urls_json: Mapped[list] = mapped_column(JSON, default=list)
    verdict_revision_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class SavingRecord(Base):
    __tablename__ = "saving_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    item_title: Mapped[str] = mapped_column(String(256), default="")
    image_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    amount_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(String(512), default="")
    record_type: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16), default="decision")
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wardrobe_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_orm"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class MultiCropDraft(Base):
    __tablename__ = "multi_crop_drafts"

    draft_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    analysis_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    source_image_id: Mapped[str] = mapped_column(String(64))
    crop_image_id: Mapped[str] = mapped_column(String(64))
    crop_image_url: Mapped[str] = mapped_column(String(512))
    bbox_norm_json: Mapped[list] = mapped_column(JSON, default=list)
    draft_item_json: Mapped[dict] = mapped_column(JSON, default=dict)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class Member(Base):
    __tablename__ = "members"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    identity_hash: Mapped[str] = mapped_column(String(64), unique=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Feedback(Base):
    __tablename__ = "feedback"

    session_id: Mapped[int] = mapped_column(ForeignKey("consult_sessions.id"), primary_key=True)
    helpful: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive, onupdate=now_utc_naive)


class ModelCall(Base):
    __tablename__ = "model_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, index=True)
    feature: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive, index=True)
    state: Mapped[str] = mapped_column(String(32), default="reserved")
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_micros: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    telemetry_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class AppFeedback(Base):
    __tablename__ = "app_feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    category: Mapped[str] = mapped_column(String(32), default="suggestion")
    content: Mapped[str] = mapped_column(String(1000))
    contact: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc_naive)
