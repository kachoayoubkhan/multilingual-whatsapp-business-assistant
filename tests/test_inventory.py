from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.inventory import StockMovement


@pytest.fixture
def product(client, tenant):
    _, headers = tenant
    response = client.post(
        "/api/v1/products",
        headers=headers,
        json={
            "sku": "RICE",
            "name": "Rice",
            "sale_price": "10.00",
            "reorder_level": "2.500",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def adjust(client, headers, product_id, delta, key="test-adjust-0001", reason="Count correction"):
    return client.post(
        "/api/v1/inventory/adjustments",
        headers={**headers, "Idempotency-Key": key},
        json={"product_id": product_id, "delta": delta, "reason": reason},
    )


def test_exact_adjustment_history_and_low_stock(client, tenant, product):
    _, headers = tenant
    assert len(client.get("/api/v1/inventory/low-stock", headers=headers).json()) == 1
    first = adjust(client, headers, product["id"], "2.501")
    assert first.status_code == 201, first.text
    assert Decimal(first.json()["quantity_after"]) == Decimal("2.501")
    assert client.get("/api/v1/inventory/low-stock", headers=headers).json() == []
    second = adjust(client, headers, product["id"], "-0.001", "test-adjust-0002")
    assert Decimal(second.json()["quantity_after"]) == Decimal("2.500")
    assert len(client.get("/api/v1/inventory/low-stock", headers=headers).json()) == 1
    history = client.get("/api/v1/inventory/movements", headers=headers).json()
    assert len(history) == 2
    assert all(row["created_by"] == tenant[0]["user"]["id"] for row in history)


def test_idempotency_replay_mismatch_and_failed_key_retry(client, tenant, product, session):
    _, headers = tenant
    first = adjust(client, headers, product["id"], "3")
    replay = adjust(client, headers, product["id"], "3.000")
    assert replay.json()["id"] == first.json()["id"]
    assert adjust(client, headers, product["id"], "4").status_code == 409
    assert adjust(client, headers, product["id"], "-4", "not-enough-key").status_code == 409
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 1
    assert adjust(client, headers, product["id"], "3", "restock-key-01").status_code == 201
    assert adjust(client, headers, product["id"], "-4", "not-enough-key").status_code == 201


def test_inventory_isolation_and_archived_product(client, tenant_factory):
    _, a = tenant_factory()
    _, b = tenant_factory()
    product = client.post(
        "/api/v1/products", headers=a, json={"sku": "A", "name": "A", "sale_price": "1"}
    ).json()
    assert adjust(client, b, product["id"], "10").status_code == 404
    assert adjust(client, a, product["id"], "10").status_code == 201
    assert client.get("/api/v1/inventory/movements", headers=b).json() == []
    assert (
        client.get(f"/api/v1/inventory/movements?product_id={product['id']}", headers=b).status_code
        == 404
    )
    client.delete(f"/api/v1/products/{product['id']}", headers=a)
    assert adjust(client, a, product["id"], "1", "archive-key-01").status_code == 404


@pytest.mark.parametrize("delta", ["0", "0.0001", "NaN", "-Infinity", 0.1, True])
def test_invalid_adjustment(client, tenant, product, delta):
    assert adjust(client, tenant[1], product["id"], delta).status_code == 422


def test_cannot_set_stock_through_master_data(client, tenant, product, session):
    assert (
        client.put(
            f"/api/v1/products/{product['id']}",
            headers=tenant[1],
            json={
                "sku": "RICE",
                "name": "Rice",
                "sale_price": "10",
                "stock_quantity": "50",
            },
        ).status_code
        == 422
    )
    target = session.scalar(select(Product))
    target.stock_quantity = Decimal("-1")
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
