from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BeforeValidator, Field, field_validator

from whatsapp_assistant.schemas.business import Input, Output, exact_number

Delta = Annotated[
    Decimal,
    BeforeValidator(exact_number),
    Field(max_digits=18, decimal_places=3, allow_inf_nan=False),
]


class StockAdjustment(Input):
    product_id: UUID
    delta: Delta
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("delta")
    @classmethod
    def nonzero(cls, value):
        if value == 0:
            raise ValueError("Adjustment must change stock")
        return value


class MovementOut(Output):
    id: UUID
    business_id: UUID
    product_id: UUID
    delta: Decimal
    quantity_before: Decimal
    quantity_after: Decimal
    reason: str
    source_type: str
    source_id: UUID | None
    created_by: UUID
    created_at: datetime
