from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import TenantRecord


class FinancialDocument(TenantRecord, Base):
    __tablename__ = "financial_documents"
    __table_args__ = (
        UniqueConstraint("business_id", "id"),
        UniqueConstraint("business_id", "kind", "reference"),
        ForeignKeyConstraint(
            ["business_id", "customer_id"], ["customers.business_id", "customers.id"]
        ),
        ForeignKeyConstraint(
            ["business_id", "supplier_id"], ["suppliers.business_id", "suppliers.id"]
        ),
        ForeignKeyConstraint(
            ["business_id", "created_by"],
            ["users.business_id", "users.id"],
            name="fk_financial_documents_created_by_user",
        ),
        ForeignKeyConstraint(
            ["business_id", "posted_by"],
            ["users.business_id", "users.id"],
            name="fk_financial_documents_posted_by_user",
        ),
        CheckConstraint(
            "kind IN ('sale','purchase','expense','customer_payment','supplier_payment')",
            name="valid_kind",
        ),
        CheckConstraint("status IN ('draft','posted','cancelled')", name="valid_status"),
        CheckConstraint(
            "amount > 0 AND paid_amount >= 0 AND paid_amount <= amount", name="valid_amounts"
        ),
        CheckConstraint(
            "kind IN ('sale','purchase') OR paid_amount = 0", name="payment_field_usage"
        ),
        CheckConstraint(
            "(kind IN ('sale','customer_payment')"
            " AND customer_id IS NOT NULL AND supplier_id IS NULL)"
            " OR (kind IN ('purchase','supplier_payment')"
            " AND supplier_id IS NOT NULL AND customer_id IS NULL)"
            " OR (kind = 'expense' AND customer_id IS NULL AND supplier_id IS NULL)",
            name="party_kind",
        ),
        CheckConstraint(
            "status != 'posted' OR (posted_by IS NOT NULL AND posted_at IS NOT NULL)",
            name="posted_audit",
        ),
    )
    kind: Mapped[str] = mapped_column(String(16))
    reference: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(500))
    currency: Mapped[str] = mapped_column(String(3))
    customer_id: Mapped[UUID | None]
    supplier_id: Mapped[UUID | None]
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_by: Mapped[UUID]
    posted_by: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(String(500))


class DocumentLine(TenantRecord, Base):
    __tablename__ = "document_lines"
    __table_args__ = (
        UniqueConstraint("business_id", "document_id", "product_id"),
        ForeignKeyConstraint(
            ["business_id", "document_id"],
            ["financial_documents.business_id", "financial_documents.id"],
        ),
        ForeignKeyConstraint(
            ["business_id", "product_id"], ["products.business_id", "products.id"]
        ),
        CheckConstraint(
            "quantity > 0 AND unit_price >= 0 AND line_total >= 0", name="valid_values"
        ),
    )
    document_id: Mapped[UUID] = mapped_column(index=True)
    product_id: Mapped[UUID]
    product_name: Mapped[str] = mapped_column(String(160))
    product_sku: Mapped[str] = mapped_column(String(64))
    unit: Mapped[str] = mapped_column(String(24))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    line_total: Mapped[Decimal] = mapped_column(Numeric(18, 2))


class JournalEntry(TenantRecord, Base):
    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("business_id", "document_id", "account"),
        ForeignKeyConstraint(
            ["business_id", "document_id"],
            ["financial_documents.business_id", "financial_documents.id"],
        ),
        ForeignKeyConstraint(
            ["business_id", "customer_id"], ["customers.business_id", "customers.id"]
        ),
        ForeignKeyConstraint(
            ["business_id", "supplier_id"], ["suppliers.business_id", "suppliers.id"]
        ),
        CheckConstraint(
            "account IN ('cash','receivable','payable','sales','purchases','expenses')",
            name="valid_account",
        ),
        CheckConstraint(
            "(debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)", name="one_side"
        ),
        CheckConstraint(
            "(account = 'receivable' AND customer_id IS NOT NULL AND supplier_id IS NULL)"
            " OR (account = 'payable' AND supplier_id IS NOT NULL AND customer_id IS NULL)"
            " OR (account NOT IN ('receivable','payable')"
            " AND customer_id IS NULL AND supplier_id IS NULL)",
            name="party_account",
        ),
    )
    document_id: Mapped[UUID] = mapped_column(index=True)
    account: Mapped[str] = mapped_column(String(16))
    debit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    customer_id: Mapped[UUID | None]
    supplier_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
