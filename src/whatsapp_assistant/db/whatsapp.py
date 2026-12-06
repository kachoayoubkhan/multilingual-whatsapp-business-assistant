from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import TenantRecord


class WhatsAppChannel(TenantRecord, Base):
    __tablename__ = "whatsapp_channels"
    __table_args__ = (UniqueConstraint("business_id", "id"),)
    phone_number_id: Mapped[str] = mapped_column(String(64), unique=True)
    waba_id: Mapped[str] = mapped_column(String(64))
    integration_mode: Mapped[str] = mapped_column(String(8))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class WhatsAppIdentity(TenantRecord, Base):
    __tablename__ = "whatsapp_identities"
    __table_args__ = (
        UniqueConstraint("channel_id", "wa_id"),
        UniqueConstraint("business_id", "channel_id", "user_id"),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
        ForeignKeyConstraint(["business_id", "user_id"], ["users.business_id", "users.id"]),
    )
    channel_id: Mapped[UUID]
    user_id: Mapped[UUID]
    wa_id: Mapped[str] = mapped_column(String(16))


class WhatsAppInbound(TenantRecord, Base):
    __tablename__ = "whatsapp_inbound"
    __table_args__ = (
        UniqueConstraint("business_id", "id"),
        UniqueConstraint("channel_id", "provider_message_id"),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
    )
    channel_id: Mapped[UUID]
    provider_message_id: Mapped[str] = mapped_column(String(512))
    sender: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(24))
    text: Mapped[str | None] = mapped_column(Text)
    media_id: Mapped[str | None] = mapped_column(String(128))
    interactive_id: Mapped[str | None] = mapped_column(String(256))
    processed_audio: Mapped[bytes | None] = mapped_column(LargeBinary)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class WhatsAppStatus(TenantRecord, Base):
    __tablename__ = "whatsapp_statuses"
    __table_args__ = (
        UniqueConstraint("channel_id", "provider_message_id", "status", "event_timestamp"),
        ForeignKeyConstraint(
            ["business_id", "channel_id"], ["whatsapp_channels.business_id", "whatsapp_channels.id"]
        ),
    )
    channel_id: Mapped[UUID]
    provider_message_id: Mapped[str] = mapped_column(String(512))
    recipient: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24))
    event_timestamp: Mapped[str] = mapped_column(String(20))
    callback_id: Mapped[str | None] = mapped_column(String(128))
    error_codes: Mapped[list] = mapped_column(JSON, default=list)
