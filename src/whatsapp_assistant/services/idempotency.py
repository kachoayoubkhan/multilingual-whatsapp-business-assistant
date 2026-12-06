import hashlib
import json
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select

from whatsapp_assistant.db.inventory import MutationKey
from whatsapp_assistant.services.common import DomainError


def canonical(value):
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


def fingerprint(operation, payload):
    encoded = json.dumps([operation, canonical(payload)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def replay(session, business_id, key, operation, payload):
    previous = session.scalar(
        select(MutationKey).where(
            MutationKey.business_id == business_id,
            MutationKey.key == key,
        )
    )
    digest = fingerprint(operation, payload)
    if previous is not None:
        if previous.fingerprint != digest or previous.resource_type != operation:
            raise DomainError(409, "Idempotency key already used with a different request")
        return previous.resource_id
    return None


def remember(session, business_id, key, operation, payload, resource_id):
    session.add(
        MutationKey(
            business_id=business_id,
            key=key,
            resource_type=operation,
            fingerprint=fingerprint(operation, payload),
            resource_id=resource_id,
        )
    )
