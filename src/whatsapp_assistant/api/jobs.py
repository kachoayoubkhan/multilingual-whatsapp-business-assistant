import base64
from uuid import UUID

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from whatsapp_assistant.api.auth import DB, Owner
from whatsapp_assistant.api.inventory import IdempotencyKey
from whatsapp_assistant.db.jobs import ProcessingJob, WhatsAppOutbound
from whatsapp_assistant.db.whatsapp import WhatsAppChannel
from whatsapp_assistant.schemas.jobs import (
    ConfirmationRequest,
    OutboundInput,
    OutboundOut,
    WorkAction,
    WorkOut,
)
from whatsapp_assistant.services.common import atomic, lock_business, owned
from whatsapp_assistant.services.confirmations import request_confirmation
from whatsapp_assistant.services.outbox import add_outbound, manual_action

router = APIRouter(prefix="/api/v1/whatsapp", tags=["WhatsApp queue operations"])


@router.post("/outbound", response_model=OutboundOut, status_code=202)
def outbound(
    payload: OutboundInput, request: Request, session: DB, user: Owner, key: IdempotencyKey
):
    audio = base64.b64decode(payload.audio_base64) if payload.audio_base64 else None
    with atomic(session):
        lock_business(session, user.business_id)
        channel = owned(session, WhatsAppChannel, user.business_id, payload.channel_id, active=True)
        record = add_outbound(
            session, channel, payload.recipient, payload.text, f"manual:{key}", audio=audio
        )
    request.app.state.dispatch_business(user.business_id)
    return record


@router.post("/confirmations", status_code=202)
def confirmation(
    payload: ConfirmationRequest, request: Request, session: DB, user: Owner, key: IdempotencyKey
):
    result = request_confirmation(session, user, payload.channel_id, payload.document_id, key)
    request.app.state.dispatch_business(user.business_id)
    return result


def work_router(path, model, schema):
    routes = APIRouter(prefix=f"/{path}")

    @routes.get("", response_model=list[schema])
    def listing(
        session: DB,
        user: Owner,
        state: str | None = Query(None, max_length=16),
        limit: int = Query(100, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ):
        statement = select(model).where(model.business_id == user.business_id)
        if state:
            statement = statement.where(model.state == state)
        return session.scalars(statement.order_by(model.sequence).offset(offset).limit(limit)).all()

    @routes.post("/{record_id}/action", response_model=schema)
    def action(record_id: UUID, payload: WorkAction, request: Request, session: DB, user: Owner):
        record = manual_action(session, user, model, record_id, payload.action, payload.reason)
        request.app.state.dispatch_business(user.business_id)
        return record

    return routes


router.include_router(work_router("jobs", ProcessingJob, WorkOut))
router.include_router(work_router("outbound", WhatsAppOutbound, OutboundOut))
