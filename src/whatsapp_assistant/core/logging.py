import json
import logging

logger = logging.getLogger("whatsapp_assistant.jobs")


def log_event(event, *, business_id=None, resource_id=None, attempt=None, code=None):
    # Strict allowlist: never include exception strings, tokens, URLs, recipients, or bodies.
    values = {
        "event": event,
        "business_id": str(business_id) if business_id else None,
        "resource_id": str(resource_id) if resource_id else None,
        "attempt": attempt,
        "code": code,
    }
    logger.info(json.dumps({key: value for key, value in values.items() if value is not None}))


def configure_logging():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def log_webhook(stage, *, trace=None, status=None, code=None, kind=None, count=None):
    """Only caller-generated correlation IDs and bounded classifications, never payload IDs."""
    import re

    stages = {
        "gateway_received",
        "gateway_response",
        "api_received",
        "api_response",
        "signature",
        "event",
        "routing",
        "duplicate",
        "persisted",
        "queue",
        "worker_started",
        "worker_result",
        "sender",
    }
    codes = {
        "valid",
        "invalid",
        "secret_missing",
        "channel_unmapped",
        "unsupported_field",
        "duplicate_message",
        "duplicate_status",
        "committed",
        "enqueued",
        "deferred",
        "owner_unlinked",
        "owner_linked",
        "accepted",
        "rejected",
        "upstream_unavailable",
        "succeeded",
        "idle",
        "retry",
        "failed",
        "stale",
        "uncertain",
    }
    kinds = {"text", "audio", "interactive", "button", "status", "other", "GET", "POST"}
    if stage not in stages:
        return
    values = {"event": "webhook_trace", "stage": stage}
    if trace and re.fullmatch(r"[a-f0-9]{32}", trace):
        values["trace"] = trace
    if status is not None and isinstance(status, int) and 100 <= status <= 599:
        values["status"] = status
    if code in codes:
        values["code"] = code
    if kind in kinds:
        values["kind"] = kind
    if isinstance(count, int) and 0 <= count <= 100000:
        values["count"] = count
    logger.info(json.dumps(values))
