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


class MutationKey(TenantRecord, Base):
    __tablename__ = "mutation_keys"
    __table_args__ = (UniqueConstraint("business_id", "key"),)
    key: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[UUID]


class StockMovement(TenantRecord, Base):
    __tablename__ = "stock_movements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["business_id", "product_id"], ["products.business_id", "products.id"]
        ),
        ForeignKeyConstraint(["business_id", "created_by"], ["users.business_id", "users.id"]),
        ForeignKeyConstraint(
            ["business_id", "source_id"],
            ["financial_documents.business_id", "financial_documents.id"],
        ),
        UniqueConstraint("business_id", "source_id", "product_id"),
        CheckConstraint("delta != 0", name="nonzero_delta"),
        CheckConstraint(
            "quantity_before >= 0 AND quantity_after >= 0", name="nonnegative_balances"
        ),
        CheckConstraint("source_type IN ('adjustment', 'sale', 'purchase')", name="valid_source"),
    )
    product_id: Mapped[UUID] = mapped_column(index=True)
    delta: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    quantity_before: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    quantity_after: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    reason: Mapped[str] = mapped_column(String(500))
    source_type: Mapped[str] = mapped_column(String(16), default="adjustment")
    source_id: Mapped[UUID | None]
    created_by: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
