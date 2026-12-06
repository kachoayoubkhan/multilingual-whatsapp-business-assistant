from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import func, select

from whatsapp_assistant.api.auth import DB, Owner
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.conversations import AssistantConversation, AssistantTurn, ProductAlias
from whatsapp_assistant.db.speech import ProviderUsage, SpeechTranscript
from whatsapp_assistant.db.whatsapp import WhatsAppInbound
from whatsapp_assistant.schemas.business import Input, Output
from whatsapp_assistant.services.common import atomic, lock_business, owned
from whatsapp_assistant.services.conversations import normalize_alias

router = APIRouter(prefix="/api/v1/assistant", tags=["Assistant owner configuration and audit"])


@router.get("/usage")
def usage(request: Request, session: DB, user: Owner):
    from whatsapp_assistant.services.outbox import now_utc

    start = now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
    calls, reserved = session.execute(
        select(func.count(), func.coalesce(func.sum(ProviderUsage.reserved_usd), 0)).where(
            ProviderUsage.business_id == user.business_id, ProviderUsage.created_at >= start
        )
    ).one()
    settings = request.app.state.settings
    return {
        "utc_day": start.date(),
        "calls_reserved": calls,
        "reserved_usd": str(reserved),
        "daily_call_limit": settings.paid_daily_call_limit,
        "daily_budget_usd": str(settings.paid_daily_budget_usd),
        "paid_apis_enabled": settings.paid_apis_enabled,
    }


@router.get("/transcripts/{inbound_id}")
def transcript(inbound_id: UUID, session: DB, user: Owner):
    owned(session, WhatsAppInbound, user.business_id, inbound_id)
    row = session.scalar(
        select(SpeechTranscript).where(
            SpeechTranscript.business_id == user.business_id,
            SpeechTranscript.inbound_id == inbound_id,
        )
    )
    return (
        {"status": "pending"}
        if row is None
        else {"original_text": row.original_text, "metadata": row.result}
    )


class AliasInput(Input):
    product_id: UUID
    alias: str = Field(min_length=1, max_length=160)

    @field_validator("alias")
    @classmethod
    def normalized(cls, value):
        value = normalize_alias(value)
        if not value:
            raise ValueError("Alias cannot be empty")
        return value


class AliasOut(Output):
    id: UUID
    product_id: UUID
    alias: str


@router.post("/product-aliases", response_model=AliasOut, status_code=201)
def alias(payload: AliasInput, session: DB, user: Owner):
    with atomic(session):
        lock_business(session, user.business_id)
        owned(session, Product, user.business_id, payload.product_id, active=True)
        record = ProductAlias(business_id=user.business_id, **payload.model_dump())
        session.add(record)
        session.flush()
    return record


@router.get("/product-aliases", response_model=list[AliasOut])
def aliases(session: DB, user: Owner, limit: int = Query(100, ge=1, le=200)):
    return session.scalars(
        select(ProductAlias)
        .where(ProductAlias.business_id == user.business_id)
        .order_by(ProductAlias.id)
        .limit(limit)
    ).all()


@router.get("/conversations/{conversation_id}/audit")
def audit(
    conversation_id: UUID,
    session: DB,
    user: Owner,
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    owned(session, AssistantConversation, user.business_id, conversation_id)
    rows = session.scalars(
        select(AssistantTurn)
        .where(
            AssistantTurn.business_id == user.business_id,
            AssistantTurn.conversation_id == conversation_id,
        )
        .order_by(AssistantTurn.created_at, AssistantTurn.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        {
            "inbound_id": row.inbound_id,
            "utterance": row.utterance,
            "extraction": row.extraction,
            "decision": row.decision,
            "reply": row.reply,
        }
        for row in rows
    ]
