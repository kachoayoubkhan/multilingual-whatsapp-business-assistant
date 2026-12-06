from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query
from sqlalchemy import select

from whatsapp_assistant.api.auth import DB, Actor, Owner
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.inventory import StockMovement
from whatsapp_assistant.schemas.business import ProductOut
from whatsapp_assistant.schemas.inventory import MovementOut, StockAdjustment
from whatsapp_assistant.services.common import owned
from whatsapp_assistant.services.inventory import adjust_stock

IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"),
]
router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"])


@router.post("/adjustments", response_model=MovementOut, status_code=201)
def adjustment(payload: StockAdjustment, session: DB, user: Owner, key: IdempotencyKey):
    return adjust_stock(session, user, payload, key)


@router.get("/low-stock", response_model=list[ProductOut])
def low_stock(
    session: DB, user: Actor, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)
):
    return session.scalars(
        select(Product)
        .where(
            Product.business_id == user.business_id,
            Product.active.is_(True),
            Product.stock_quantity <= Product.reorder_level,
        )
        .order_by(Product.id)
        .offset(offset)
        .limit(limit)
    ).all()


@router.get("/movements", response_model=list[MovementOut])
def movements(
    session: DB,
    user: Actor,
    product_id: UUID | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    statement = select(StockMovement).where(StockMovement.business_id == user.business_id)
    if product_id:
        owned(session, Product, user.business_id, product_id)
        statement = statement.where(StockMovement.product_id == product_id)
    return session.scalars(
        statement.order_by(StockMovement.created_at, StockMovement.id).offset(offset).limit(limit)
    ).all()
