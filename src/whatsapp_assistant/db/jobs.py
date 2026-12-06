from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import TenantRecord


class WorkState:
    sequence: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    manual_retries: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    last_error_code: Mapped[str | None] = mapped_column(String(64))


class ProcessingJob(WorkState, TenantRecord, Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        UniqueConstraint("business_id", "sequence"),
        UniqueConstraint("inbound_id"),
        ForeignKeyConstraint(
            ["business_id", "inbound_id"], ["whatsapp_inbound.business_id", "whatsapp_inbound.id"]
        ),
        CheckConstraint(
            "state IN ('pending','running','retry','succeeded','failed','skipped')",
            name="valid_state",
        ),
        CheckConstraint("attempts >= 0 AND max_attempts BETWEEN 1 AND 10", name="attempt_limits"),
    )
    inbound_id: Mapped[UUID]


class WhatsAppOutbound(WorkState, TenantRecord, Base):
    __tablename__ = "whatsapp_outbound"
    __table_args__ = (
        UniqueConstraint("business_id", "id"),
        UniqueConstraint("business_id", "sequence"),
        UniqueConstraint("business_id", "request_key"),
        UniqueConstraint("inbound_id"),
        UniqueConstraint("channel_id", "provider_message_id"),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
        ForeignKeyConstraint(
            ["business_id", "inbound_id"], ["whatsapp_inbound.business_id", "whatsapp_inbound.id"]
        ),
        CheckConstraint("kind IN ('text','audio')", name="valid_kind"),
        CheckConstraint(
            "state IN ('pending','running','retry','accepted','delivered','read',"
            "'failed','uncertain','skipped')",
            name="valid_state",
        ),
    )
    channel_id: Mapped[UUID]
    inbound_id: Mapped[UUID | None]
    request_key: Mapped[str] = mapped_column(String(180))
    request_hash: Mapped[str] = mapped_column(String(64))
    recipient: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(8), default="text")
    text: Mapped[str | None] = mapped_column(Text)
    audio: Mapped[bytes | None] = mapped_column(LargeBinary)
    integration_mode: Mapped[str] = mapped_column(String(8))
    provider_message_id: Mapped[str | None] = mapped_column(String(512))
    voice_requested: Mapped[bool] = mapped_column(default=False, server_default="false")
    reply_language: Mapped[str] = mapped_column(String(8), default="en", server_default="en")
    speech_status: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    speech_error_code: Mapped[str | None] = mapped_column(String(64))


class WhatsAppConfirmation(TenantRecord, Base):
    __tablename__ = "whatsapp_confirmations"
    __table_args__ = (
        UniqueConstraint("business_id", "document_id", "channel_id", "user_id"),
        UniqueConstraint("token_hash"),
        ForeignKeyConstraint(
            ["business_id", "document_id"],
            ["financial_documents.business_id", "financial_documents.id"],
        ),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
        ForeignKeyConstraint(["business_id", "user_id"], ["users.business_id", "users.id"]),
    )
    channel_id: Mapped[UUID]
    document_id: Mapped[UUID]
    user_id: Mapped[UUID]
    wa_id: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobAction(TenantRecord, Base):
    __tablename__ = "job_actions"
    __table_args__ = (
        ForeignKeyConstraint(["business_id", "actor_id"], ["users.business_id", "users.id"]),
    )
    resource_id: Mapped[UUID]
    resource_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[UUID]
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
