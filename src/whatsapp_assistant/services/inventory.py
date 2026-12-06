from decimal import Decimal

from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.inventory import StockMovement
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned
from whatsapp_assistant.services.idempotency import remember, replay

MAX_QUANTITY = Decimal("999999999999999.999")


def move_stock(session, user, product, delta, reason, source_type="adjustment", source_id=None):
    # Caller holds the tenant write lock until stock, audit trail and key commit together.
    before = product.stock_quantity
    after = before + delta
    if after < 0:
        raise DomainError(409, "Insufficient stock")
    if after > MAX_QUANTITY:
        raise DomainError(422, "Stock quantity exceeds supported precision")
    movement = StockMovement(
        business_id=user.business_id,
        product_id=product.id,
        delta=delta,
        quantity_before=before,
        quantity_after=after,
        reason=reason,
        created_by=user.id,
        source_type=source_type,
        source_id=source_id,
    )
    product.stock_quantity = after
    session.add(movement)
    session.flush()
    return movement


def adjust_stock(session, user, payload, key):
    values = payload.model_dump()
    with atomic(session):
        lock_business(session, user.business_id)
        previous = replay(session, user.business_id, key, "stock_adjustment", values)
        if previous:
            result = owned(session, StockMovement, user.business_id, previous)
        else:
            product = owned(session, Product, user.business_id, payload.product_id, active=True)
            result = move_stock(session, user, product, payload.delta, payload.reason)
            remember(session, user.business_id, key, "stock_adjustment", values, result.id)
    return result
