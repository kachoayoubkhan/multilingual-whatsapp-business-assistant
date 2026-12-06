from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKeyConstraint, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import TenantRecord


class SpeechTranscript(TenantRecord, Base):
    __tablename__ = "speech_transcripts"
    __table_args__ = (
        UniqueConstraint("inbound_id"),
        ForeignKeyConstraint(
            ["business_id", "inbound_id"], ["whatsapp_inbound.business_id", "whatsapp_inbound.id"]
        ),
    )
    inbound_id: Mapped[UUID]
    original_text: Mapped[str] = mapped_column(Text)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ProviderUsage(TenantRecord, Base):
    __tablename__ = "provider_usage"
    __table_args__ = (UniqueConstraint("business_id", "request_key"),)
    request_key: Mapped[str] = mapped_column(String(160))
    request_hash: Mapped[str] = mapped_column(String(64))
    stage: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(24))
    model: Mapped[str] = mapped_column(String(128))
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    state: Mapped[str] = mapped_column(String(16), default="reserved")
    result: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
