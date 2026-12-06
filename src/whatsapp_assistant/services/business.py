import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from whatsapp_assistant.core.security import hash_password, token_hash, verify_password
from whatsapp_assistant.db.business import AccessToken, Business, Product, User
from whatsapp_assistant.schemas.business import AuthOut, BusinessOut, UserOut
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned


def issue_token(session, user, business):
    token = secrets.token_urlsafe(32)
    session.add(
        AccessToken(
            business_id=business.id,
            user_id=user.id,
            token_hash=token_hash(token),
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
    )
    return AuthOut(
        access_token=token,
        business=BusinessOut.model_validate(business),
        user=UserOut.model_validate(user),
    )


def register(session: Session, payload):
    with atomic(session):
        business = Business(code=payload.code, name=payload.name, currency=payload.currency)
        session.add(business)
        session.flush()
        user = User(
            business_id=business.id,
            name=payload.owner_name,
            email=payload.email,
            password_hash=hash_password(payload.password.get_secret_value()),
            role="owner",
        )
        session.add(user)
        session.flush()
        result = issue_token(session, user, business)
    return result


def login(session, payload):
    with atomic(session):
        user = session.scalar(
            select(User).where(
                User.business_id == payload.business_id,
                User.email == payload.email.lower(),
                User.active.is_(True),
            )
        )
        # Dummy hash avoids a fast nonexistent-user path.
        stored = user.password_hash if user else hash_password("invalid-login-placeholder")
        valid = verify_password(payload.password.get_secret_value(), stored)
        if not user or not valid:
            raise DomainError(401, "Invalid credentials")
        business = session.get(Business, user.business_id)
        result = issue_token(session, user, business)
    return result


def create_record(session, model, business_id, values):
    with atomic(session):
        lock_business(session, business_id)
        record = model(business_id=business_id, **values)
        session.add(record)
        session.flush()
    return record


def update_record(session, model, business_id, record_id, values):
    with atomic(session):
        lock_business(session, business_id)
        record = owned(session, model, business_id, record_id)
        if model is Product and values.get("unit", record.unit) != record.unit:
            from whatsapp_assistant.db.finance import DocumentLine
            from whatsapp_assistant.db.inventory import StockMovement

            used = any(
                session.scalar(
                    select(reference.id)
                    .where(
                        reference.business_id == business_id,
                        reference.product_id == record_id,
                    )
                    .limit(1)
                )
                is not None
                for reference in (StockMovement, DocumentLine)
            )
            if used:
                raise DomainError(409, "A product's unit cannot change after stock or document use")
        for key, value in values.items():
            setattr(record, key, value)
        session.flush()
    return record
