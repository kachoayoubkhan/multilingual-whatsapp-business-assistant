from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from whatsapp_assistant.db.business import Business


class DomainError(Exception):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail


@contextmanager
def atomic(session: Session):
    """Includes authentication's existing read transaction; commit exactly once."""
    if session.info.get("managed_worker_transaction"):
        # Worker owns the outer unit of work; nested services must not commit independently.
        yield
        return
    try:
        yield
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise DomainError(409, "Duplicate record or conflicting operation") from exc
    except Exception:
        session.rollback()
        raise


def lock_business(session: Session, business_id: UUID) -> Business:
    # All tenant writes take the same lock first. This also serializes first-time keys.
    return session.scalar(
        select(Business)
        .where(Business.id == business_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def owned(session: Session, model, business_id: UUID, record_id: UUID, *, active=False):
    statement = select(model).where(model.business_id == business_id, model.id == record_id)
    statement = statement.execution_options(populate_existing=True)
    if active:
        statement = statement.where(model.active.is_(True))
    record = session.scalar(statement)
    if record is None:
        raise DomainError(404, "Record not found")
    return record
