from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, field_validator, model_validator

from whatsapp_assistant.schemas.business import Code, Input, Money, Output, Quantity

DocumentKind = Literal["sale", "purchase", "expense", "customer_payment", "supplier_payment"]
DocumentStatus = Literal["draft", "posted", "cancelled"]


class LineInput(Input):
    product_id: UUID
    quantity: Quantity = Field(gt=0)
    unit_price: Money


class DocumentInput(Input):
    kind: DocumentKind
    reference: Code
    description: str = Field(min_length=1, max_length=500)
    customer_id: UUID | None = None
    supplier_id: UUID | None = None
    lines: list[LineInput] = Field(default_factory=list, max_length=100)
    amount: Money | None = None
    paid_amount: Money = Decimal("0")

    @field_validator("reference")
    @classmethod
    def uppercase(cls, value):
        return value.upper()

    @model_validator(mode="after")
    def valid_document(self):
        customer_kind = self.kind in {"sale", "customer_payment"}
        supplier_kind = self.kind in {"purchase", "supplier_payment"}
        if (self.customer_id is not None) != customer_kind:
            raise ValueError("This document kind requires only its matching customer")
        if (self.supplier_id is not None) != supplier_kind:
            raise ValueError("This document kind requires only its matching supplier")
        if self.kind in {"sale", "purchase"}:
            if not self.lines or self.amount is not None:
                raise ValueError("Sales and purchases require lines; the server calculates amount")
            ids = [line.product_id for line in self.lines]
            if len(ids) != len(set(ids)):
                raise ValueError("A product may appear only once per document")
        elif self.lines or self.amount is None or self.amount <= 0 or self.paid_amount != 0:
            raise ValueError(
                "Expenses and payments require a positive amount and no lines/paid_amount"
            )
        return self


class Confirmation(Input):
    confirmed: StrictBool
    expected_total: Money
    expected_currency: str = Field(pattern=r"^[A-Z]{3}$")

    @field_validator("confirmed")
    @classmethod
    def explicit_confirmation(cls, value):
        if not value:
            raise ValueError("Explicit confirmation is required to post")
        return value


class Cancellation(Input):
    reason: str = Field(min_length=1, max_length=500)


class LineOut(Output):
    id: UUID
    product_id: UUID
    product_name: str
    product_sku: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal


class DocumentOut(Output):
    id: UUID
    business_id: UUID
    kind: DocumentKind
    reference: str
    description: str
    currency: str
    customer_id: UUID | None
    supplier_id: UUID | None
    amount: Decimal
    paid_amount: Decimal
    status: DocumentStatus
    created_by: UUID
    posted_by: UUID | None
    created_at: datetime
    posted_at: datetime | None
    cancellation_reason: str | None
    lines: list[LineOut] = Field(default_factory=list)


class JournalOut(Output):
    id: UUID
    business_id: UUID
    document_id: UUID
    account: str
    debit: Decimal
    credit: Decimal
    customer_id: UUID | None
    supplier_id: UUID | None
    created_at: datetime


class BalanceOut(Output):
    party_id: UUID
    currency: str
    balance: Decimal


class SummaryOut(Output):
    currency: str
    cash_net: Decimal
    customer_credit: Decimal
    supplier_balance: Decimal
    sales: Decimal
    purchases: Decimal
    expenses: Decimal
