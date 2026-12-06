from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from whatsapp_assistant.db.business import Product, User
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.inventory import StockMovement
from whatsapp_assistant.db.models import Message
from whatsapp_assistant.schemas.finance import Confirmation, DocumentInput
from whatsapp_assistant.schemas.inventory import StockAdjustment
from whatsapp_assistant.services.common import DomainError
from whatsapp_assistant.services.finance import confirm_document, create_draft
from whatsapp_assistant.services.inventory import adjust_stock

pytestmark = pytest.mark.integration


@pytest.fixture
def pg_data(postgres_client):
    client = postgres_client
    response = client.post(
        "/api/v1/businesses",
        json={
            "code": "pg-test",
            "name": "PG test",
            "owner_name": "Owner",
            "email": "owner@example.test",
            "password": "test-password-123!",
        },
    )
    assert response.status_code == 201, response.text
    auth = response.json()
    headers = {"Authorization": "Bearer " + auth["access_token"]}
    product = client.post(
        "/api/v1/products", headers=headers, json={"sku": "PG", "name": "PG", "sale_price": "10"}
    ).json()
    return auth, headers, product


@pytest.mark.parametrize("same_key", [False, True])
def test_concurrent_adjustments_and_idempotency(postgres_client, pg_data, same_key):
    client = postgres_client
    auth, headers, product = pg_data
    if not same_key:
        response = client.post(
            "/api/v1/inventory/adjustments",
            headers={
                **headers,
                "Idempotency-Key": "initial-stock-key",
            },
            json={"product_id": product["id"], "delta": "100", "reason": "Initial count"},
        )
        assert response.status_code == 201
    barrier = Barrier(2)

    def worker(index):
        with Session(client.app.state.engine, expire_on_commit=False) as session:
            user = session.get(User, UUID(auth["user"]["id"]))
            barrier.wait(timeout=10)
            try:
                result = adjust_stock(
                    session,
                    user,
                    StockAdjustment(
                        product_id=product["id"],
                        delta="1" if same_key else "-60",
                        reason="Count",
                    ),
                    "concurrent-key" if same_key else f"concurrent-key-{index}",
                )
                return 201, result.id
            except DomainError as exc:
                return exc.status, None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, [1, 2]))
    if same_key:
        assert results[0] == results[1]
        expected = Decimal("1")
    else:
        assert sorted(result[0] for result in results) == [201, 409]
        expected = Decimal("40")
    with Session(client.app.state.engine) as session:
        assert session.get(Product, UUID(product["id"])).stock_quantity == expected


def test_database_rejects_cross_tenant_stock_reference(postgres_client, pg_data):
    auth, _, product = pg_data
    other = postgres_client.post(
        "/api/v1/businesses",
        json={
            "code": "other",
            "name": "Other",
            "owner_name": "Owner",
            "email": "owner@example.test",
            "password": "test-password-123!",
        },
    ).json()
    with Session(postgres_client.app.state.engine) as session:
        session.add(
            StockMovement(
                business_id=UUID(other["business"]["id"]),
                product_id=UUID(product["id"]),
                created_by=UUID(other["user"]["id"]),
                delta=Decimal("1"),
                quantity_before=Decimal("0"),
                quantity_after=Decimal("1"),
                reason="Invalid link",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def pg_draft(client, headers, payload, key="financial-draft-key"):
    response = client.post(
        "/api/v1/finance/documents",
        headers={
            **headers,
            "Idempotency-Key": key,
        },
        json=payload,
    )
    assert response.status_code == 201, response.text
    return response.json()


def pg_confirm(client, headers, document):
    response = client.post(
        f"/api/v1/finance/documents/{document['id']}/confirm",
        headers=headers,
        json={
            "confirmed": True,
            "expected_total": document["amount"],
            "expected_currency": document["currency"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def concurrent_postings(client, auth, documents):
    barrier = Barrier(2)

    def worker(document):
        with Session(client.app.state.engine, expire_on_commit=False) as session:
            user = session.get(User, UUID(auth["user"]["id"]))
            # Exercise an identity map populated before acquiring the tenant write lock.
            cached = session.get(FinancialDocument, UUID(document["id"]))
            barrier.wait(timeout=10)
            try:
                result = confirm_document(
                    session,
                    user,
                    cached.id,
                    Confirmation(
                        confirmed=True,
                        expected_total=document["amount"],
                        expected_currency="PKR",
                    ),
                )
                return 200, result.id
            except DomainError as exc:
                return exc.status, None

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(worker, documents))


@pytest.mark.parametrize("same_document", [False, True])
def test_concurrent_sale_confirmation(postgres_client, pg_data, same_document):
    client = postgres_client
    auth, headers, product = pg_data
    customer = client.post(
        "/api/v1/customers", headers=headers, json={"code": "C", "name": "Customer"}
    ).json()
    assert (
        client.post(
            "/api/v1/inventory/adjustments",
            headers={
                **headers,
                "Idempotency-Key": "sale-opening-stock",
            },
            json={"product_id": product["id"], "delta": "10", "reason": "Opening"},
        ).status_code
        == 201
    )
    payload = {
        "kind": "sale",
        "reference": "S1",
        "description": "Concurrent sale",
        "customer_id": customer["id"],
        "lines": [{"product_id": product["id"], "quantity": "6", "unit_price": "10"}],
    }
    first = pg_draft(client, headers, payload)
    second = (
        first
        if same_document
        else pg_draft(client, headers, {**payload, "reference": "S2"}, "second-sale-key")
    )
    results = concurrent_postings(client, auth, [first, second])
    if same_document:
        assert results[0] == results[1]
    else:
        assert sorted(result[0] for result in results) == [200, 409]
    with Session(client.app.state.engine) as session:
        assert session.get(Product, UUID(product["id"])).stock_quantity == Decimal("4")
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
        assert session.scalar(select(func.count()).select_from(StockMovement)) == 2


@pytest.mark.parametrize("party_kind", ["customer", "supplier"])
def test_concurrent_payments_cannot_overpay(postgres_client, pg_data, party_kind):
    client = postgres_client
    auth, headers, product = pg_data
    party = client.post(
        f"/api/v1/{party_kind}s", headers=headers, json={"code": "P", "name": "Party"}
    ).json()
    if party_kind == "customer":
        assert (
            client.post(
                "/api/v1/inventory/adjustments",
                headers={
                    **headers,
                    "Idempotency-Key": "payment-opening-stock",
                },
                json={"product_id": product["id"], "delta": "1", "reason": "Opening"},
            ).status_code
            == 201
        )
    trade = pg_draft(
        client,
        headers,
        {
            "kind": "sale" if party_kind == "customer" else "purchase",
            "reference": "T1",
            "description": "Credit trade",
            f"{party_kind}_id": party["id"],
            "lines": [{"product_id": product["id"], "quantity": "1", "unit_price": "10"}],
        },
    )
    pg_confirm(client, headers, trade)
    payload = {
        "kind": party_kind + "_payment",
        "reference": "PAY1",
        "description": "Payment",
        f"{party_kind}_id": party["id"],
        "amount": "6",
    }
    first = pg_draft(client, headers, payload, "payment-key-1")
    second = pg_draft(client, headers, {**payload, "reference": "PAY2"}, "payment-key-2")
    results = concurrent_postings(client, auth, [first, second])
    assert sorted(result[0] for result in results) == [200, 409]
    response = client.get(f"/api/v1/finance/{party_kind}s/{party['id']}/balance", headers=headers)
    assert Decimal(response.json()["balance"]) == Decimal("4")


def test_concurrent_draft_keys(postgres_client, pg_data):
    auth, _, _ = pg_data
    barrier = Barrier(2)
    payload = DocumentInput(
        kind="expense", reference="E1", description="Concurrent draft", amount="1"
    )

    def worker(_):
        with Session(postgres_client.app.state.engine, expire_on_commit=False) as session:
            user = session.get(User, UUID(auth["user"]["id"]))
            barrier.wait(timeout=10)
            return create_draft(session, user, payload, "same-financial-key").id

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, [1, 2]))
    assert results[0] == results[1]
    with Session(postgres_client.app.state.engine) as session:
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 1


def test_postgres_constraints_and_migration_roundtrip(postgres_client, pg_data):
    from alembic import command
    from alembic.config import Config

    _, _, product = pg_data
    engine = postgres_client.app.state.engine
    with Session(engine) as session:
        with pytest.raises(IntegrityError):
            session.execute(
                update(Product)
                .where(Product.id == UUID(product["id"]))
                .values(stock_quantity=Decimal("-1"))
            )
        session.rollback()
        sentinel = Message(
            recipient="+12025550100",
            language="en",
            incoming_text="Migration sentinel",
            reply_text="Mock",
            delivery_status="mock_sent",
            provider_message_id="mock-sentinel",
        )
        session.add(sentinel)
        session.commit()
    # This schema belongs only to this test. No public schema downgrade occurs.
    with engine.begin() as connection:
        config = Config("alembic.ini")
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
        assert connection.scalar(text("SELECT count(*) FROM messages")) == 1
        command.upgrade(config, "head")
        from alembic.script import ScriptDirectory

        expected = ScriptDirectory.from_config(config).get_current_head()
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == expected
        assert connection.scalar(text("SELECT count(*) FROM messages")) == 1
