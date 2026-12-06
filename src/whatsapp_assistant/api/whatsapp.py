import hmac
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from whatsapp_assistant.api.auth import DB, Owner
from whatsapp_assistant.core.logging import log_webhook
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppIdentity
from whatsapp_assistant.schemas.whatsapp import ChannelInput, ChannelOut, IdentityInput, IdentityOut
from whatsapp_assistant.services.business import create_record
from whatsapp_assistant.services.channel_registration import register_channel, register_identity
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned
from whatsapp_assistant.services.outbox import add_job, update_delivery
from whatsapp_assistant.services.webhooks import receive_webhook, verify_signature

router = APIRouter(prefix="/api/v1/whatsapp", tags=["WhatsApp integration"])


@router.put("/channels", response_model=ChannelOut)
def ensure_channel(payload: ChannelInput, request: Request, session: DB, user: Owner):
    return register_channel(session, user, payload, request.app.state.settings.whatsapp_backend)


@router.put("/identities", response_model=IdentityOut)
def ensure_identity(payload: IdentityInput, session: DB, user: Owner):
    return register_identity(session, user, payload)


@router.post("/channels", response_model=ChannelOut, status_code=201)
def channel(payload: ChannelInput, request: Request, session: DB, user: Owner):
    return create_record(
        session,
        WhatsAppChannel,
        user.business_id,
        {
            **payload.model_dump(),
            "integration_mode": request.app.state.settings.whatsapp_backend,
        },
    )


@router.get("/channels", response_model=list[ChannelOut])
def channels(session: DB, user: Owner):
    return session.scalars(
        select(WhatsAppChannel)
        .where(
            WhatsAppChannel.business_id == user.business_id,
        )
        .order_by(WhatsAppChannel.id)
        .limit(200)
    ).all()


@router.post("/identities", response_model=IdentityOut, status_code=201)
def link_identity(payload: IdentityInput, session: DB, user: Owner):
    owned(session, WhatsAppChannel, user.business_id, payload.channel_id, active=True)
    return create_record(
        session,
        WhatsAppIdentity,
        user.business_id,
        {
            **payload.model_dump(),
            "user_id": user.id,
        },
    )


@router.delete("/identities/{identity_id}", status_code=204)
def revoke_identity(identity_id: UUID, session: DB, user: Owner):
    with atomic(session):
        lock_business(session, user.business_id)
        record = owned(session, WhatsAppIdentity, user.business_id, identity_id)
        session.delete(record)


@router.get("/webhook", response_class=PlainTextResponse)
def verify(
    request: Request,
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge", max_length=1024),
):
    expected = request.app.state.settings.whatsapp_verify_token.get_secret_value()
    if not expected:
        raise DomainError(503, "Webhook verification is not configured")
    if (
        mode != "subscribe"
        or not challenge
        or not hmac.compare_digest(token.encode(), expected.encode())
    ):
        raise DomainError(403, "Invalid verification request")
    return challenge


@router.post("/webhook")
async def webhook(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 1024 * 1024:
            raise DomainError(413, "Webhook payload too large")
    raw = bytes(body)
    trace = request.state.webhook_trace
    try:
        verify_signature(
            raw, request.headers.get("X-Hub-Signature-256"), request.app.state.settings
        )
    except DomainError as error:
        log_webhook(
            "signature", trace=trace, code="secret_missing" if error.status == 503 else "invalid"
        )
        raise
    log_webhook("signature", trace=trace, code="valid")

    def persist():
        with request.app.state.session_factory() as session:
            return receive_webhook(
                session, raw, on_message=add_job, on_status=update_delivery, trace=trace
            )

    try:
        result = await run_in_threadpool(persist)
    except DomainError:
        log_webhook("event", trace=trace, code="rejected")
        raise
    for business_id in result["businesses"]:
        dispatched = await run_in_threadpool(request.app.state.dispatch_business, business_id)
        log_webhook("queue", trace=trace, code="enqueued" if dispatched else "deferred")
    return {"status": "accepted", "messages": result["accepted"]}
