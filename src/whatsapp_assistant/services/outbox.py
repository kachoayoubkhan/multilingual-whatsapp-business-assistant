import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select

from whatsapp_assistant.core.logging import log_event
from whatsapp_assistant.db.jobs import ProcessingJob, WhatsAppOutbound
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned
from whatsapp_assistant.services.idempotency import fingerprint


def now_utc():
    return datetime.now(UTC)


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def next_sequence(session, model, business_id):
    return (
        session.scalar(
            select(func.coalesce(func.max(model.sequence), 0)).where(
                model.business_id == business_id,
            )
        )
        + 1
    )


def add_job(session, inbound):
    session.add(
        ProcessingJob(
            business_id=inbound.business_id,
            inbound_id=inbound.id,
            sequence=next_sequence(session, ProcessingJob, inbound.business_id),
        )
    )
    session.flush()


def add_outbound(
    session,
    channel,
    recipient,
    text,
    key,
    *,
    inbound_id=None,
    audio=None,
    voice_requested=False,
    reply_language="en",
):
    values = {
        "channel": channel.id,
        "recipient": recipient,
        "text": text,
        "audio_digest": hashlib.sha256(audio).hexdigest() if audio else None,
    }
    digest = fingerprint("outbound", values)
    existing = session.scalar(
        select(WhatsAppOutbound).where(
            WhatsAppOutbound.business_id == channel.business_id,
            WhatsAppOutbound.request_key == key,
        )
    )
    if existing:
        if existing.request_hash != digest:
            raise DomainError(409, "Idempotency key already used with a different outbound request")
        return existing
    if not channel.active:
        raise DomainError(409, "WhatsApp channel is inactive")
    result = WhatsAppOutbound(
        business_id=channel.business_id,
        channel_id=channel.id,
        recipient=recipient,
        text=text,
        audio=audio,
        kind="audio" if audio else "text",
        request_key=key,
        request_hash=digest,
        inbound_id=inbound_id,
        integration_mode=channel.integration_mode,
        sequence=next_sequence(session, WhatsAppOutbound, channel.business_id),
        voice_requested=voice_requested,
        reply_language=reply_language,
    )
    session.add(result)
    session.flush()
    return result


def update_delivery(session, event):
    candidates = select(WhatsAppOutbound).where(
        WhatsAppOutbound.business_id == event.business_id,
        WhatsAppOutbound.channel_id == event.channel_id,
        WhatsAppOutbound.recipient == event.recipient,
    )
    record = session.scalar(
        candidates.where(
            WhatsAppOutbound.provider_message_id == event.provider_message_id,
        )
    )
    if record is None and event.callback_id:
        try:
            record = session.scalar(
                candidates.where(WhatsAppOutbound.id == UUID(event.callback_id))
            )
        except ValueError:
            return
    if record is None:
        return
    if record.provider_message_id and record.provider_message_id != event.provider_message_id:
        return
    record.provider_message_id = event.provider_message_id
    rank = {"accepted": 1, "sent": 1, "delivered": 2, "read": 3}
    target = "accepted" if event.status == "sent" else event.status
    if event.status == "failed":
        if rank.get(record.state, 0) <= 1:
            record.state = "failed"
            record.last_error_code = "delivery_failed"
    elif rank.get(target, 0) >= rank.get(record.state, 0):
        record.state = target
        record.last_error_code = None
    record.lease_until = record.claim_token = None
    if record.state in {"accepted", "delivered", "read", "failed"}:
        record.audio = None  # Do not retain outbound audio after completion.


def claim(session, model, business_id, *, outbound=False, now=None):
    now = now or now_utc()
    terminal = (
        ("accepted", "delivered", "read", "skipped") if outbound else ("succeeded", "skipped")
    )
    with atomic(session):
        lock_business(session, business_id)
        record = session.scalar(
            select(model)
            .where(
                model.business_id == business_id,
                model.state.not_in(terminal),
            )
            .order_by(model.sequence)
            .limit(1)
            .execution_options(populate_existing=True)
        )
        if record is None or record.state in {"failed", "uncertain"}:
            return None
        if record.state == "running" and record.lease_until and utc(record.lease_until) > now:
            return None
        if record.state == "running" and outbound and record.integration_mode == "real":
            record.state, record.last_error_code = "uncertain", "send_lease_expired"
            record.claim_token = record.lease_until = None
            return None
        if utc(record.next_attempt_at) > now:
            return None
        if record.attempts >= record.max_attempts:
            record.state, record.last_error_code = "failed", "attempts_exhausted"
            record.claim_token = record.lease_until = None
            return None
        record.attempts += 1
        record.state, record.claim_token = "running", uuid4()
        record.lease_until = now + timedelta(seconds=300)
        session.flush()
        result = (record.id, record.claim_token)
    log_event("work_claimed", business_id=business_id, resource_id=result[0])
    return result


def fail_claim(session, model, business_id, record_id, token, error):
    with atomic(session):
        lock_business(session, business_id)
        record = owned(session, model, business_id, record_id)
        if record.claim_token != token or record.state != "running":
            return "stale"
        code = error.code if hasattr(error, "code") else "processing_failure"
        retryable = getattr(error, "retryable", True)
        uncertain = getattr(error, "uncertain", False)
        record.last_error_code = code
        record.claim_token = record.lease_until = None
        if uncertain:
            record.state = "uncertain"
        elif retryable and record.attempts < record.max_attempts:
            record.state = "retry"
            record.next_attempt_at = now_utc() + timedelta(seconds=min(2**record.attempts, 300))
        else:
            record.state = "failed"
        state = record.state
    log_event("work_" + state, business_id=business_id, resource_id=record_id, code=code)
    return state


def manual_action(session, user, model, record_id, action, reason):
    from whatsapp_assistant.db.jobs import JobAction

    with atomic(session):
        lock_business(session, user.business_id)
        record = owned(session, model, user.business_id, record_id)
        if record.state not in {"failed", "uncertain"}:
            raise DomainError(409, "Only failed or uncertain work can be managed")
        if record.state == "uncertain" and action == "retry":
            raise DomainError(
                409, "Uncertain sends require delivery reconciliation or explicit skip"
            )
        if (
            model is WhatsAppOutbound
            and action == "retry"
            and record.kind == "audio"
            and not record.voice_requested
            and record.audio is None
        ):
            raise DomainError(409, "Audio was cleared after sending; submit a new audio request")
        record.state = "pending" if action == "retry" else "skipped"
        record.attempts = 0
        record.manual_retries += 1
        record.next_attempt_at = now_utc()
        record.lease_until = record.claim_token = None
        session.add(
            JobAction(
                business_id=user.business_id,
                resource_id=record.id,
                resource_type="outbound" if model is WhatsAppOutbound else "inbound",
                actor_id=user.id,
                action=action,
                reason=reason,
            )
        )
    return record
