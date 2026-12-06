from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Operation = Literal[
    "sale", "purchase", "expense", "customer_payment", "supplier_payment", "stock_report"
]
Number = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,3})?$")]
ShortText = Annotated[str, Field(min_length=1, max_length=160)]


class ExtractedLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    product: ShortText | None
    quantity: Number | None
    unit: ShortText | None
    unit_price: Number | None


class BusinessExtraction(BaseModel):
    """Untrusted model output: no IDs, SQL, tools, posting authority or default payment type."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Operation | None
    lines: list[ExtractedLine] = Field(max_length=20)
    customer: ShortText | None
    supplier: ShortText | None
    amount: Number | None
    total: Number | None
    amount_paid: Number | None
    payment_type: Literal["cash", "credit", "partial", "unknown"]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None
    description: Annotated[str, Field(min_length=1, max_length=500)] | None
    language: Literal["ur", "hi", "en", "unknown"]
    certainty: Literal["high", "uncertain"]


def empty_extraction(**changes):
    return (
        BusinessExtraction(
            operation=None,
            lines=[],
            customer=None,
            supplier=None,
            amount=None,
            total=None,
            amount_paid=None,
            payment_type="unknown",
            currency=None,
            description=None,
            language="unknown",
            certainty="high",
            **changes,
        )
        if not changes
        else BusinessExtraction.model_validate(
            {
                **{
                    key: None
                    for key in (
                        "operation",
                        "customer",
                        "supplier",
                        "amount",
                        "total",
                        "amount_paid",
                        "currency",
                        "description",
                    )
                },
                "lines": [],
                "payment_type": "unknown",
                "language": "unknown",
                "certainty": "high",
                **changes,
            }
        )
    )


class BusinessUnderstandingProvider(Protocol):
    provider: str
    model: str

    def extract(self, text: str, context: dict) -> BusinessExtraction: ...
    def close(self) -> None: ...
