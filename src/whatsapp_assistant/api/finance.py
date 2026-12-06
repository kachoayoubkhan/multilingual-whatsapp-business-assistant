from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import select

from whatsapp_assistant.api.auth import DB, Actor, Owner
from whatsapp_assistant.api.inventory import IdempotencyKey
from whatsapp_assistant.db.business import Customer, Supplier
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.schemas.finance import (
    BalanceOut,
    Cancellation,
    Confirmation,
    DocumentInput,
    DocumentKind,
    DocumentOut,
    DocumentStatus,
    JournalOut,
    SummaryOut,
)
from whatsapp_assistant.services import finance
from whatsapp_assistant.services.common import owned

router = APIRouter(prefix="/api/v1/finance", tags=["financial drafts and posting"])


@router.post("/documents", response_model=DocumentOut, status_code=201)
def draft(payload: DocumentInput, session: DB, user: Owner, key: IdempotencyKey):
    return finance.create_draft(session, user, payload, key)


@router.get("/documents", response_model=list[DocumentOut])
def documents(
    session: DB,
    user: Actor,
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    statement = select(FinancialDocument).where(FinancialDocument.business_id == user.business_id)
    if kind:
        statement = statement.where(FinancialDocument.kind == kind)
    if status:
        statement = statement.where(FinancialDocument.status == status)
    records = session.scalars(
        statement.order_by(FinancialDocument.created_at, FinancialDocument.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [finance.document_view(session, record) for record in records]


@router.get("/documents/{document_id}", response_model=DocumentOut)
def document(document_id: UUID, session: DB, user: Actor):
    return finance.document_view(
        session, owned(session, FinancialDocument, user.business_id, document_id)
    )


@router.post("/documents/{document_id}/confirm", response_model=DocumentOut)
def confirm(document_id: UUID, payload: Confirmation, session: DB, user: Owner):
    return finance.confirm_document(session, user, document_id, payload)


@router.post("/documents/{document_id}/cancel", response_model=DocumentOut)
def cancel(document_id: UUID, payload: Cancellation, session: DB, user: Owner):
    return finance.cancel_document(session, user, document_id, payload.reason)


@router.get("/journal", response_model=list[JournalOut])
def journal(
    session: DB,
    user: Actor,
    document_id: UUID | None = None,
    customer_id: UUID | None = None,
    supplier_id: UUID | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    statement = select(JournalEntry).where(JournalEntry.business_id == user.business_id)
    for record_id, model, column in [
        (document_id, FinancialDocument, JournalEntry.document_id),
        (customer_id, Customer, JournalEntry.customer_id),
        (supplier_id, Supplier, JournalEntry.supplier_id),
    ]:
        if record_id:
            owned(session, model, user.business_id, record_id)
            statement = statement.where(column == record_id)
    return session.scalars(
        statement.order_by(JournalEntry.created_at, JournalEntry.id).offset(offset).limit(limit)
    ).all()


@router.get("/customers/{party_id}/balance", response_model=BalanceOut)
def customer_balance(party_id: UUID, session: DB, user: Actor):
    return finance.party_balance(session, user, party_id, "customer")


@router.get("/suppliers/{party_id}/balance", response_model=BalanceOut)
def supplier_balance(party_id: UUID, session: DB, user: Actor):
    return finance.party_balance(session, user, party_id, "supplier")


@router.get("/summary", response_model=SummaryOut)
def summary(session: DB, user: Actor):
    return finance.summary(session, user)
