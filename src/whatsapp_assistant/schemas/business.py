from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, field_validator


def exact_number(value):
    if isinstance(value, (float, bool)):
        raise ValueError("Use a decimal string or integer, never a floating-point value")
    return value


Money = Annotated[
    Decimal,
    BeforeValidator(exact_number),
    Field(ge=0, max_digits=18, decimal_places=2, allow_inf_nan=False),
]
Quantity = Annotated[
    Decimal,
    BeforeValidator(exact_number),
    Field(ge=0, max_digits=18, decimal_places=3, allow_inf_nan=False),
]
Name = Annotated[str, Field(min_length=1, max_length=160)]
Code = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
Email = Annotated[str, Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("*", mode="after")
    @classmethod
    def utc_timestamps(cls, value):
        # SQLite drops timezone metadata; PostgreSQL preserves it. API dates are always UTC.
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value


class BusinessCreate(Input):
    code: Code
    name: Name
    currency: str = Field(default="PKR", pattern=r"^[A-Z]{3}$")
    owner_name: Name
    email: Email
    password: Password

    @field_validator("email", "code")
    @classmethod
    def lowercase(cls, value):
        return value.lower()


class BusinessUpdate(Input):
    name: Name


class BusinessOut(Output):
    id: UUID
    code: str
    name: str
    currency: str


class UserCreate(Input):
    name: Name
    email: Email
    password: Password

    @field_validator("email")
    @classmethod
    def lowercase(cls, value):
        return value.lower()


class UserUpdate(Input):
    name: Name
    active: bool


class UserOut(Output):
    id: UUID
    business_id: UUID
    name: str
    email: str
    role: Literal["owner", "staff"]
    active: bool


class Login(Input):
    business_id: UUID
    email: Email
    password: Password


class AuthOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 43200
    business: BusinessOut
    user: UserOut


class ProductInput(Input):
    sku: Code
    name: Name
    unit: str = Field(default="item", min_length=1, max_length=24)
    sale_price: Money
    reorder_level: Quantity = Decimal("0")

    @field_validator("sku")
    @classmethod
    def uppercase(cls, value):
        return value.upper()


class ProductOut(Output):
    id: UUID
    business_id: UUID
    sku: str
    name: str
    unit: str
    sale_price: Decimal
    reorder_level: Decimal
    stock_quantity: Decimal
    active: bool


class PartyInput(Input):
    code: Code
    name: Name
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("code")
    @classmethod
    def uppercase(cls, value):
        return value.upper()


class PartyOut(Output):
    id: UUID
    business_id: UUID
    code: str
    name: str
    phone: str | None
    active: bool
