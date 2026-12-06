from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKeyConstraint, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import TenantRecord


class ProductAlias(TenantRecord, Base):
    __tablename__ = "product_aliases"
    __table_args__ = (
        UniqueConstraint("business_id", "alias"),
        ForeignKeyConstraint(
            ["business_id", "product_id"], ["products.business_id", "products.id"]
        ),
    )
    product_id: Mapped[UUID]
    alias: Mapped[str] = mapped_column(String(160))


class AssistantConversation(TenantRecord, Base):
    __tablename__ = "assistant_conversations"
    __table_args__ = (
        UniqueConstraint("business_id", "id"),
        UniqueConstraint("channel_id", "sender"),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
        ForeignKeyConstraint(
            ["business_id", "document_id"],
            ["financial_documents.business_id", "financial_documents.id"],
        ),
    )
    channel_id: Mapped[UUID]
    sender: Mapped[str] = mapped_column(String(16))
    language: Mapped[str] = mapped_column(String(8), default="en")
    state: Mapped[str] = mapped_column(String(24), default="collecting")
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    document_id: Mapped[UUID | None]
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class AssistantTurn(TenantRecord, Base):
    __tablename__ = "assistant_turns"
    __table_args__ = (
        UniqueConstraint("inbound_id"),
        ForeignKeyConstraint(
            ["business_id", "conversation_id"],
            ["assistant_conversations.business_id", "assistant_conversations.id"],
        ),
        ForeignKeyConstraint(
            ["business_id", "inbound_id"], ["whatsapp_inbound.business_id", "whatsapp_inbound.id"]
        ),
    )
    conversation_id: Mapped[UUID]
    inbound_id: Mapped[UUID]
    utterance: Mapped[str] = mapped_column(Text)
    extraction: Mapped[dict | None] = mapped_column(JSON)
    decision: Mapped[str] = mapped_column(String(32))
    reply: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
