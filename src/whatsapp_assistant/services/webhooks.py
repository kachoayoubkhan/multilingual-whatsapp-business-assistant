import hashlib
import hmac
import json
import re

from sqlalchemy import select

from whatsapp_assistant.core.logging import log_webhook
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppInbound, WhatsAppStatus
from whatsapp_assistant.services.common import DomainError, atomic, lock_business


def verify_signature(raw, signature, settings):
    secret = settings.meta_app_secret.get_secret_value()
    if not secret:
        raise DomainError(503, "Webhook secret is not configured")
    if not signature or not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", signature):
        raise DomainError(403, "Invalid webhook signature")
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature[7:].lower()):
        raise DomainError(403, "Invalid webhook signature")


def required_string(value, *, maximum=512, pattern=None):
    if not isinstance(value, str) or not 0 < len(value) <= maximum:
        raise DomainError(400, "Invalid webhook payload")
    if pattern and not re.fullmatch(pattern, value):
        raise DomainError(400, "Invalid webhook payload")
    return value


def receive_webhook(session, raw, *, on_message=None, on_status=None, trace=None):
    try:
        payload = json.loads(raw)
        if payload.get("object") != "whatsapp_business_account":
            raise DomainError(400, "Unsupported webhook object")
        accepted, businesses = 0, set()
        # Batch mapping and persistence are atomic. Duplicate delivery is harmless.
        with atomic(session):
            # Stable lock order avoids deadlocks for a webhook containing multiple businesses.
            changes = []
            for entry in payload.get("entry", []):
                for change in entry.get("changes", []):
                    if change.get("field") != "messages":
                        log_webhook("event", trace=trace, code="unsupported_field")
                        continue
                    value = change["value"]
                    channel = session.scalar(
                        select(WhatsAppChannel).where(
                            WhatsAppChannel.phone_number_id
                            == value.get("metadata", {}).get("phone_number_id"),
                            WhatsAppChannel.waba_id == entry.get("id"),
                            WhatsAppChannel.active.is_(True),
                        )
                    )
                    if channel:
                        changes.append((channel, value))
                    else:
                        for item in value.get("messages", []):
                            reported_kind = item.get("type")
                            log_webhook(
                                "event",
                                trace=trace,
                                kind=reported_kind
                                if reported_kind in {"text", "audio", "interactive", "button"}
                                else "other",
                            )
                        if value.get("statuses"):
                            log_webhook("event", trace=trace, kind="status")
                        log_webhook(
                            "routing",
                            trace=trace,
                            code="channel_unmapped",
                            count=len(value.get("messages", [])),
                        )
            for business_id in sorted({channel.business_id for channel, _ in changes}, key=str):
                lock_business(session, business_id)
            for channel, value in changes:
                for message in value.get("messages", []):
                    message_id = required_string(message["id"])
                    existing = session.scalar(
                        select(WhatsAppInbound).where(
                            WhatsAppInbound.channel_id == channel.id,
                            WhatsAppInbound.provider_message_id == message_id,
                        )
                    )
                    if existing:
                        log_webhook("duplicate", trace=trace, code="duplicate_message")
                        continue
                    kind = required_string(message["type"], maximum=24)
                    log_webhook(
                        "event",
                        trace=trace,
                        kind=kind
                        if kind in {"text", "audio", "interactive", "button"}
                        else "other",
                    )
                    text = media = interactive = None
                    if kind == "text":
                        text = required_string(message["text"]["body"], maximum=4096)
                    elif kind == "audio":
                        media = required_string(
                            message["audio"]["id"], maximum=128, pattern=r"[0-9]+"
                        )
                    elif kind == "interactive":
                        reply = (
                            message["interactive"].get("button_reply")
                            or message["interactive"]["list_reply"]
                        )
                        interactive = required_string(reply["id"], maximum=256)
                        text = required_string(reply.get("title", "Reply"), maximum=4096)
                    elif kind == "button":
                        interactive = required_string(message["button"]["payload"], maximum=256)
                        text = required_string(message["button"].get("text", "Reply"), maximum=4096)
                    record = WhatsAppInbound(
                        business_id=channel.business_id,
                        channel_id=channel.id,
                        provider_message_id=message_id,
                        sender=required_string(
                            message["from"], maximum=16, pattern=r"[1-9][0-9]{6,14}"
                        ),
                        kind=kind,
                        text=text,
                        media_id=media,
                        interactive_id=interactive,
                    )
                    session.add(record)
                    session.flush()
                    if on_message:
                        on_message(session, record)
                    accepted += 1
                    businesses.add(channel.business_id)
                for status in value.get("statuses", []):
                    values = {
                        "provider_message_id": required_string(status["id"]),
                        "status": required_string(
                            status["status"], maximum=24, pattern=r"sent|delivered|read|failed"
                        ),
                        "event_timestamp": required_string(
                            status["timestamp"], maximum=20, pattern=r"[0-9]+"
                        ),
                    }
                    previous = session.scalar(
                        select(WhatsAppStatus).filter_by(channel_id=channel.id, **values)
                    )
                    if previous:
                        log_webhook("duplicate", trace=trace, code="duplicate_status")
                        continue
                    log_webhook("event", trace=trace, kind="status")
                    event = WhatsAppStatus(
                        business_id=channel.business_id,
                        channel_id=channel.id,
                        **values,
                        recipient=required_string(
                            status["recipient_id"], maximum=16, pattern=r"[1-9][0-9]{6,14}"
                        ),
                        callback_id=status.get("biz_opaque_callback_data"),
                        error_codes=[
                            e["code"]
                            for e in status.get("errors", [])
                            if isinstance(e.get("code"), int)
                        ],
                    )
                    session.add(event)
                    session.flush()
                    if on_status:
                        on_status(session, event)
        log_webhook("persisted", trace=trace, code="committed", count=accepted)
        return {"accepted": accepted, "businesses": businesses}
    except (ValueError, KeyError, TypeError, AttributeError):
        session.rollback()
        raise DomainError(400, "Invalid webhook payload") from None
