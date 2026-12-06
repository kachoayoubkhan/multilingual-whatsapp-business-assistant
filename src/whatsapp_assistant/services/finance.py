from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import func, select

from whatsapp_assistant.db.business import Business, Customer, Product, Supplier
from whatsapp_assistant.db.finance import DocumentLine, FinancialDocument, JournalEntry
from whatsapp_assistant.schemas.finance import DocumentOut, LineOut
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned
from whatsapp_assistant.services.idempotency import remember, replay
from whatsapp_assistant.services.inventory import move_stock

MAX_MONEY = Decimal("9999999999999999.99")
ZERO = Decimal("0.00")


def money(value):
    with localcontext() as ctx:
        ctx.prec = 50
        result = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if result < 0 or result > MAX_MONEY:
        raise DomainError(422, "Calculated amount exceeds supported precision")
    return result


def document_view(session, document):
    result = DocumentOut.model_validate(document)
    lines = session.scalars(
        select(DocumentLine)
        .where(
            DocumentLine.business_id == document.business_id,
            DocumentLine.document_id == document.id,
        )
        .order_by(DocumentLine.id)
    ).all()
    result.lines = [LineOut.model_validate(line) for line in lines]
    return result


def validate_party(session, business_id, kind, customer_id, supplier_id):
    if customer_id:
        owned(session, Customer, business_id, customer_id, active=kind == "sale")
    if supplier_id:
        owned(session, Supplier, business_id, supplier_id, active=kind == "purchase")


def create_draft(session, user, payload, key):
    values = payload.model_dump()
    with atomic(session):
        business = lock_business(session, user.business_id)
        previous = replay(session, user.business_id, key, "financial_document", values)
        if previous:
            document = owned(session, FinancialDocument, user.business_id, previous)
        else:
            validate_party(
                session, user.business_id, payload.kind, payload.customer_id, payload.supplier_id
            )
            lines = []
            with localcontext() as ctx:
                ctx.prec = 50
                for item in payload.lines:
                    product = owned(
                        session, Product, user.business_id, item.product_id, active=True
                    )
                    lines.append(
                        DocumentLine(
                            business_id=user.business_id,
                            product_id=product.id,
                            product_name=product.name,
                            product_sku=product.sku,
                            unit=product.unit,
                            quantity=item.quantity,
                            unit_price=item.unit_price,
                            line_total=money(item.quantity * item.unit_price),
                        )
                    )
                total = (
                    money(sum((line.line_total for line in lines), ZERO))
                    if lines
                    else payload.amount
                )
            if total <= 0:
                raise DomainError(422, "Document total must be positive after rounding")
            if payload.paid_amount > total:
                raise DomainError(422, "Paid amount cannot exceed the document total")
            document = FinancialDocument(
                business_id=user.business_id,
                kind=payload.kind,
                reference=payload.reference,
                description=payload.description,
                currency=business.currency,
                customer_id=payload.customer_id,
                supplier_id=payload.supplier_id,
                amount=total,
                paid_amount=payload.paid_amount,
                created_by=user.id,
            )
            session.add(document)
            session.flush()
            for line in lines:
                line.document_id = document.id
                session.add(line)
            remember(session, user.business_id, key, "financial_document", values, document.id)
            session.flush()
        result = document_view(session, document)
    return result


def account_balance(session, business_id, account, party_id=None):
    amount = (
        JournalEntry.credit - JournalEntry.debit
        if account in {"payable", "sales"}
        else (JournalEntry.debit - JournalEntry.credit)
    )
    statement = select(func.coalesce(func.sum(amount), 0)).where(
        JournalEntry.business_id == business_id,
        JournalEntry.account == account,
    )
    if party_id is not None:
        column = JournalEntry.customer_id if account == "receivable" else JournalEntry.supplier_id
        statement = statement.where(column == party_id)
    return session.scalar(statement)


def post_journal(session, document):
    entries = []

    def add(account, debit=ZERO, credit=ZERO):
        if debit == credit == 0:
            return
        entries.append(
            JournalEntry(
                business_id=document.business_id,
                document_id=document.id,
                account=account,
                debit=debit,
                credit=credit,
                customer_id=document.customer_id if account == "receivable" else None,
                supplier_id=document.supplier_id if account == "payable" else None,
            )
        )

    total, paid = document.amount, document.paid_amount
    if document.kind == "sale":
        add("cash", debit=paid)
        add("receivable", debit=total - paid)
        add("sales", credit=total)
    elif document.kind == "purchase":
        add("purchases", debit=total)
        add("cash", credit=paid)
        add("payable", credit=total - paid)
    elif document.kind == "expense":
        add("expenses", debit=total)
        add("cash", credit=total)
    elif document.kind == "customer_payment":
        balance = account_balance(session, document.business_id, "receivable", document.customer_id)
        if total > balance:
            raise DomainError(409, "Payment exceeds outstanding customer credit")
        add("cash", debit=total)
        add("receivable", credit=total)
    elif document.kind == "supplier_payment":
        balance = account_balance(session, document.business_id, "payable", document.supplier_id)
        if total > balance:
            raise DomainError(409, "Payment exceeds outstanding supplier balance")
        add("payable", debit=total)
        add("cash", credit=total)
    if sum((entry.debit for entry in entries), ZERO) != sum(
        (entry.credit for entry in entries), ZERO
    ):
        raise DomainError(409, "Journal is not balanced")
    session.add_all(entries)
    session.flush()


def confirm_document(session, user, document_id, confirmation):
    with atomic(session):
        lock_business(session, user.business_id)
        document = owned(session, FinancialDocument, user.business_id, document_id)
        if (
            document.amount != confirmation.expected_total
            or document.currency != confirmation.expected_currency
        ):
            raise DomainError(409, "Confirmation does not match the reviewed total and currency")
        if document.status == "cancelled":
            raise DomainError(409, "Cancelled documents cannot be posted")
        if document.status == "draft":
            validate_party(
                session, user.business_id, document.kind, document.customer_id, document.supplier_id
            )
            lines = session.scalars(
                select(DocumentLine)
                .where(
                    DocumentLine.business_id == user.business_id,
                    DocumentLine.document_id == document.id,
                )
                .order_by(DocumentLine.product_id)
            ).all()
            for line in lines:
                product = owned(session, Product, user.business_id, line.product_id, active=True)
                delta = -line.quantity if document.kind == "sale" else line.quantity
                move_stock(
                    session,
                    user,
                    product,
                    delta,
                    document.description,
                    source_type=document.kind,
                    source_id=document.id,
                )
            post_journal(session, document)
            document.status = "posted"
            document.posted_by = user.id
            document.posted_at = datetime.now(UTC)
            session.flush()
        result = document_view(session, document)
    return result


def cancel_document(session, user, document_id, reason):
    with atomic(session):
        lock_business(session, user.business_id)
        document = owned(session, FinancialDocument, user.business_id, document_id)
        if document.status == "posted":
            raise DomainError(409, "Posted documents are immutable")
        if document.status == "draft":
            document.status = "cancelled"
            document.cancellation_reason = reason
        result = document_view(session, document)
    return result


def party_balance(session, user, party_id, party_kind):
    model, account = (Customer, "receivable") if party_kind == "customer" else (Supplier, "payable")
    owned(session, model, user.business_id, party_id)
    business = session.get(Business, user.business_id)
    return {
        "party_id": party_id,
        "currency": business.currency,
        "balance": account_balance(session, user.business_id, account, party_id),
    }


def summary(session, user):
    business = session.get(Business, user.business_id)
    rows = session.execute(
        select(JournalEntry.account, func.sum(JournalEntry.debit), func.sum(JournalEntry.credit))
        .where(JournalEntry.business_id == user.business_id)
        .group_by(JournalEntry.account)
    ).all()
    balances = {
        account: credit - debit if account in {"payable", "sales"} else debit - credit
        for account, debit, credit in rows
    }
    return {
        "currency": business.currency,
        **{
            label: balances.get(account, ZERO)
            for label, account in {
                "cash_net": "cash",
                "customer_credit": "receivable",
                "supplier_balance": "payable",
                "sales": "sales",
                "purchases": "purchases",
                "expenses": "expenses",
            }.items()
        },
    }
