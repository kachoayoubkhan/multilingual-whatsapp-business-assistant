from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal

from sqlalchemy import func, select

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.db.speech import ProviderUsage
from whatsapp_assistant.services.common import atomic, lock_business
from whatsapp_assistant.services.idempotency import fingerprint


def guarded_call(
    factory, business_id, settings, key, stage, provider, model, cost, payload, invoke
):
    """Reserve before spending; never automatically repeat an ambiguous paid request."""
    if provider == "mock":
        return invoke()
    if not settings.paid_apis_enabled:
        raise ProviderError("paid_apis_disabled")
    digest = fingerprint(stage, payload)
    cost = cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)
    with factory() as session, atomic(session):
        lock_business(session, business_id)
        previous = session.scalar(
            select(ProviderUsage).where(
                ProviderUsage.business_id == business_id,
                ProviderUsage.request_key == key,
            )
        )
        if previous:
            if (
                previous.request_hash != digest
                or previous.provider != provider
                or previous.model != model
            ):
                raise ProviderError("paid_request_configuration_changed")
            if previous.state == "completed":
                return previous.result
            raise ProviderError("paid_request_needs_review")
        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        count, total = session.execute(
            select(func.count(), func.coalesce(func.sum(ProviderUsage.reserved_usd), 0)).where(
                ProviderUsage.business_id == business_id, ProviderUsage.created_at >= start
            )
        ).one()
        if count >= settings.paid_daily_call_limit or total + cost > settings.paid_daily_budget_usd:
            raise ProviderError("daily_usage_limit")
        record = ProviderUsage(
            business_id=business_id,
            request_key=key,
            request_hash=digest,
            stage=stage,
            provider=provider,
            model=model,
            reserved_usd=cost,
        )
        session.add(record)
        session.flush()
        record_id = record.id
    try:
        result = invoke()
    except Exception:
        with factory() as session, atomic(session):
            record = session.get(ProviderUsage, record_id)
            record.state, record.error_code = "failed", "provider_call_failed"
        raise ProviderError("provider_call_failed") from None
    with factory() as session, atomic(session):
        record = session.get(ProviderUsage, record_id)
        record.result, record.state = result, "completed"
    return result
