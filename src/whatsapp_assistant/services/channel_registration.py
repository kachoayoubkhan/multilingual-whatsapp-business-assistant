"""Explicit owner registration only; no incoming event may call these functions."""

from sqlalchemy import select

from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppIdentity
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned


def register_channel(session, user, payload, mode):
    with atomic(session):
        lock_business(session, user.business_id)
        row = session.scalar(
            select(WhatsAppChannel).where(
                WhatsAppChannel.phone_number_id == payload.phone_number_id
            )
        )
        if row:
            if (
                row.business_id != user.business_id
                or row.waba_id != payload.waba_id
                or row.integration_mode != mode
                or not row.active
            ):
                raise DomainError(
                    409, "Channel registration conflicts; reviewed transition required"
                )
            return row
        row = WhatsAppChannel(
            business_id=user.business_id, **payload.model_dump(), integration_mode=mode
        )
        session.add(row)
        session.flush()
        return row


def register_identity(session, user, payload):
    with atomic(session):
        lock_business(session, user.business_id)
        owned(session, WhatsAppChannel, user.business_id, payload.channel_id, active=True)
        rows = session.scalars(
            select(WhatsAppIdentity).where(
                WhatsAppIdentity.business_id == user.business_id,
                WhatsAppIdentity.channel_id == payload.channel_id,
            )
        ).all()
        for row in rows:
            if row.wa_id == payload.wa_id or row.user_id == user.id:
                if row.wa_id == payload.wa_id and row.user_id == user.id:
                    return row
                raise DomainError(409, "Identity already linked; explicit revocation required")
        row = WhatsAppIdentity(
            business_id=user.business_id, user_id=user.id, **payload.model_dump()
        )
        session.add(row)
        session.flush()
        return row
