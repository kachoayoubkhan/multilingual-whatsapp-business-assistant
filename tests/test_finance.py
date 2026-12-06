from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.inventory import StockMovement

pytestmark = pytest.mark.parametrize(
    "client",
    [
        "sqlite",
        pytest.param("postgres", marks=pytest.mark.integration),
    ],
    indirect=True,
)


def draft(client, headers, payload, key=None):
    return client.post(
        "/api/v1/finance/documents",
        json=payload,
        headers={**headers, "Idempotency-Key": key or uuid4().hex},
    )


def confirm(client, headers, document, **changes):
    return client.post(
        f"/api/v1/finance/documents/{document['id']}/confirm",
        headers=headers,
        json={
            "confirmed": True,
            "expected_total": document["amount"],
            "expected_currency": document["currency"],
            **changes,
        },
    )


def adjust(client, headers, product_id, quantity):
    response = client.post(
        "/api/v1/inventory/adjustments",
        headers={
            **headers,
            "Idempotency-Key": uuid4().hex,
        },
        json={"product_id": product_id, "delta": quantity, "reason": "Opening count"},
    )
    assert response.status_code == 201, response.text


@pytest.fixture
def finance_data(client, tenant):
    _, headers = tenant

    def create(path, body):
        response = client.post(f"/api/v1/{path}", headers=headers, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    return {
        "headers": headers,
        "customer": create("customers", {"code": "C1", "name": "Customer"}),
        "supplier": create("suppliers", {"code": "S1", "name": "Supplier"}),
        "products": [
            create(
                "products",
                {
                    "sku": f"P{index}",
                    "name": f"Product {index}",
                    "sale_price": "4.00",
                },
            )
            for index in [1, 2]
        ],
    }


def trade(data, kind, quantity="1", price="4", paid="0", reference=None, product=None):
    party = "customer" if kind == "sale" else "supplier"
    return {
        "kind": kind,
        "reference": reference or uuid4().hex,
        "description": "Test trade",
        f"{party}_id": data[party]["id"],
        "paid_amount": paid,
        "lines": [
            {
                "product_id": (product or data["products"][0])["id"],
                "quantity": quantity,
                "unit_price": price,
            }
        ],
    }


def payment(data, kind, amount):
    party = "customer" if kind == "customer_payment" else "supplier"
    return {
        "kind": kind,
        "reference": uuid4().hex,
        "description": "Account settlement",
        f"{party}_id": data[party]["id"],
        "amount": amount,
    }


def post(client, headers, payload):
    response = draft(client, headers, payload)
    assert response.status_code == 201, response.text
    confirmed = confirm(client, headers, response.json())
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


def balance(client, data, party):
    return Decimal(
        client.get(
            f"/api/v1/finance/{party}s/{data[party]['id']}/balance", headers=data["headers"]
        ).json()["balance"]
    )


def test_complete_purchase_sale_expense_and_settlements(client, finance_data):
    data = finance_data
    headers = data["headers"]
    purchase = post(client, headers, trade(data, "purchase", "10.250", "2", "5"))
    sale = post(client, headers, trade(data, "sale", "2.125", "4", "1.50"))
    assert Decimal(purchase["amount"]) == Decimal("20.50")
    assert Decimal(sale["amount"]) == Decimal("8.50")
    assert balance(client, data, "customer") == Decimal("7.00")
    assert balance(client, data, "supplier") == Decimal("15.50")
    post(client, headers, payment(data, "customer_payment", "3"))
    post(client, headers, payment(data, "customer_payment", "4"))
    post(client, headers, payment(data, "supplier_payment", "10"))
    post(client, headers, payment(data, "supplier_payment", "5.50"))
    post(
        client,
        headers,
        {"kind": "expense", "reference": "RENT", "description": "Local expense", "amount": "1.25"},
    )
    assert balance(client, data, "customer") == balance(client, data, "supplier") == 0
    summary = client.get("/api/v1/finance/summary", headers=headers).json()
    for key, expected in {
        "sales": "8.50",
        "purchases": "20.50",
        "expenses": "1.25",
        "cash_net": "-13.25",
        "customer_credit": "0",
        "supplier_balance": "0",
    }.items():
        assert Decimal(summary[key]) == Decimal(expected)
    product = client.get(f"/api/v1/products/{data['products'][0]['id']}", headers=headers).json()
    assert Decimal(product["stock_quantity"]) == Decimal("8.125")
    journal = client.get("/api/v1/finance/journal", headers=headers).json()
    for document_id in {entry["document_id"] for entry in journal}:
        entries = [entry for entry in journal if entry["document_id"] == document_id]
        assert sum(Decimal(e["debit"]) for e in entries) == sum(
            Decimal(e["credit"]) for e in entries
        )


def test_explicit_confirmation_and_duplicate_posting(client, finance_data, session):
    headers = finance_data["headers"]
    document = draft(
        client,
        headers,
        {"kind": "expense", "reference": "E1", "description": "Expense", "amount": "10.50"},
    ).json()
    assert document["status"] == "draft"
    assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
    for flag in [False, "yes", 1]:
        assert confirm(client, headers, document, confirmed=flag).status_code == 422
    assert confirm(client, headers, document, expected_total="10.49").status_code == 409
    assert confirm(client, headers, document, expected_currency="USD").status_code == 409
    posted = confirm(client, headers, document)
    assert posted.status_code == 200
    assert posted.json()["posted_by"] is not None and posted.json()["posted_at"] is not None
    assert confirm(client, headers, document).json()["posted_at"] == posted.json()["posted_at"]
    assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
    assert (
        client.post(
            f"/api/v1/finance/documents/{document['id']}/cancel",
            headers=headers,
            json={"reason": "Too late"},
        ).status_code
        == 409
    )


def test_draft_idempotency_reference_duplicates_and_no_inline_post(client, finance_data):
    headers = finance_data["headers"]
    payload = {"kind": "expense", "reference": "EXP-1", "description": "Expense", "amount": "2.00"}
    first = draft(client, headers, payload, "finance-test-key").json()
    assert (
        draft(client, headers, {**payload, "amount": "2"}, "finance-test-key").json()["id"]
        == first["id"]
    )
    assert draft(client, headers, {**payload, "amount": "3"}, "finance-test-key").status_code == 409
    assert draft(client, headers, payload).status_code == 409
    assert draft(client, headers, {**payload, "status": "posted"}).status_code == 422
    assert confirm(client, headers, first).status_code == 200
    assert draft(client, headers, payload, "finance-test-key").json()["status"] == "posted"


def test_failed_multiline_sale_rolls_back_every_change(client, finance_data, session):
    data, headers = finance_data, finance_data["headers"]
    first, second = sorted(data["products"], key=lambda p: p["id"])
    adjust(client, headers, first["id"], "10")
    payload = trade(data, "sale", "2", product=first)
    payload["lines"].append({"product_id": second["id"], "quantity": "2", "unit_price": "4"})
    document = draft(client, headers, payload).json()
    assert confirm(client, headers, document).status_code == 409
    assert (
        Decimal(
            client.get(f"/api/v1/products/{first['id']}", headers=headers).json()["stock_quantity"]
        )
        == 10
    )
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 1
    assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
    assert (
        client.get(f"/api/v1/finance/documents/{document['id']}", headers=headers).json()["status"]
        == "draft"
    )
    adjust(client, headers, second["id"], "5")
    assert confirm(client, headers, document).status_code == 200
    assert confirm(client, headers, document).status_code == 200
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 4


def test_journal_failure_rolls_back_stock_and_document(client, finance_data, session):
    data, headers = finance_data, finance_data["headers"]
    adjust(client, headers, data["products"][0]["id"], "10")
    document = draft(client, headers, trade(data, "sale", "2")).json()

    def fail_journal(db_session, context, instances):
        if any(isinstance(row, JournalEntry) for row in db_session.new):
            raise IntegrityError("injected private SQL", {}, Exception("injected failure"))

    event.listen(Session, "before_flush", fail_journal)
    try:
        failed = confirm(client, headers, document)
        assert failed.status_code == 409
        assert "private" not in failed.text
    finally:
        event.remove(Session, "before_flush", fail_journal)
    assert session.scalar(select(func.count()).select_from(StockMovement)) == 1
    assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
    assert session.scalar(select(FinancialDocument.status)) == "draft"
    assert confirm(client, headers, document).status_code == 200


@pytest.mark.parametrize("kind", ["customer_payment", "supplier_payment"])
def test_payment_overpayment_is_rejected_and_retryable(client, finance_data, kind):
    data, headers = finance_data, finance_data["headers"]
    party = "customer" if kind == "customer_payment" else "supplier"
    document = draft(client, headers, payment(data, kind, "5")).json()
    assert confirm(client, headers, document).status_code == 409
    if party == "customer":
        adjust(client, headers, data["products"][0]["id"], "10")
    post(client, headers, trade(data, "sale" if party == "customer" else "purchase", "2", "5"))
    assert confirm(client, headers, document).status_code == 200
    assert balance(client, data, party) == 5
    too_much = draft(client, headers, payment(data, kind, "5.01")).json()
    assert confirm(client, headers, too_much).status_code == 409
    assert balance(client, data, party) == 5


def test_cancel_draft_and_reject_posting(client, finance_data, session):
    headers = finance_data["headers"]
    document = draft(client, headers, trade(finance_data, "purchase")).json()
    path = f"/api/v1/finance/documents/{document['id']}/cancel"
    assert (
        client.post(path, headers=headers, json={"reason": "Wrong purchase"}).json()["status"]
        == "cancelled"
    )
    assert (
        client.post(path, headers=headers, json={"reason": "Retry"}).json()["cancellation_reason"]
        == "Wrong purchase"
    )
    assert confirm(client, headers, document).status_code == 409
    assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0


def test_finance_tenant_isolation(client, finance_data, tenant_factory):
    data, a = finance_data, finance_data["headers"]
    _, b = tenant_factory()
    document = draft(client, a, trade(data, "purchase")).json()
    path = f"/api/v1/finance/documents/{document['id']}"
    assert client.get(path, headers=b).status_code == 404
    assert confirm(client, b, document).status_code == 404
    assert client.post(path + "/cancel", headers=b, json={"reason": "Foreign"}).status_code == 404
    assert draft(client, b, trade(data, "purchase")).status_code == 404
    assert client.get("/api/v1/finance/documents", headers=b).json() == []
    assert client.get("/api/v1/finance/journal", headers=b).json() == []
    assert (
        client.get(f"/api/v1/finance/journal?document_id={document['id']}", headers=b).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/finance/customers/{data['customer']['id']}/balance", headers=b
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/finance/suppliers/{data['supplier']['id']}/balance", headers=b
        ).status_code
        == 404
    )
    assert Decimal(client.get("/api/v1/finance/summary", headers=b).json()["purchases"]) == 0


def test_rounding_snapshot_and_unit_protection(client, finance_data):
    data, headers = finance_data, finance_data["headers"]
    product = data["products"][0]
    document = draft(client, headers, trade(data, "purchase", "0.015", "1.00")).json()
    assert Decimal(document["amount"]) == Decimal("0.02")
    assert (
        client.put(
            f"/api/v1/products/{product['id']}",
            headers=headers,
            json={
                "sku": "CHANGED",
                "name": "Changed name",
                "sale_price": "9.00",
                "unit": "kg",
            },
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/api/v1/products/{product['id']}",
            headers=headers,
            json={
                "sku": "CHANGED",
                "name": "Changed name",
                "sale_price": "9.00",
            },
        ).status_code
        == 200
    )
    posted = confirm(client, headers, document).json()
    assert posted["lines"][0]["product_name"] == product["name"]
    assert Decimal(posted["amount"]) == Decimal("0.02")


@pytest.mark.parametrize(
    "mutation",
    [
        {"paid_amount": "5"},
        {"amount": "4"},
        {"lines": []},
        {"lines": [{"product_id": str(uuid4()), "quantity": "0", "unit_price": "1"}]},
    ],
)
def test_invalid_financial_payloads(client, finance_data, mutation):
    payload = {**trade(finance_data, "purchase"), **mutation}
    assert draft(client, finance_data["headers"], payload).status_code == 422


def test_duplicate_lines_and_overflow(client, finance_data):
    payload = trade(finance_data, "purchase")
    payload["lines"] *= 2
    assert draft(client, finance_data["headers"], payload).status_code == 422
    payload = trade(finance_data, "purchase", "999999999999999.999", "9999999999999999.99")
    assert draft(client, finance_data["headers"], payload).status_code == 422


def test_archived_product_blocks_posting_but_history_remains(client, finance_data):
    data, headers = finance_data, finance_data["headers"]
    document = draft(client, headers, trade(data, "purchase")).json()
    client.delete(f"/api/v1/products/{data['products'][0]['id']}", headers=headers)
    assert confirm(client, headers, document).status_code == 404
    assert (
        client.get(f"/api/v1/finance/documents/{document['id']}", headers=headers).status_code
        == 200
    )


def test_owner_authorization_and_required_keys(client, finance_data, tenant):
    data, headers = finance_data, finance_data["headers"]
    user = {"name": "Staff", "email": "staff@example.test", "password": "staff-password!"}
    assert client.post("/api/v1/users", headers=headers, json=user).status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={
            "business_id": tenant[0]["business"]["id"],
            "email": user["email"],
            "password": user["password"],
        },
    ).json()
    staff = {"Authorization": "Bearer " + login["access_token"]}
    payload = trade(data, "purchase")
    document = draft(client, headers, payload).json()
    assert draft(client, staff, payload).status_code == 403
    assert confirm(client, staff, document).status_code == 403
    assert (
        client.post(
            f"/api/v1/finance/documents/{document['id']}/cancel",
            headers=staff,
            json={"reason": "Unauthorized"},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/finance/summary", headers=staff).status_code == 200
    assert client.get("/api/v1/finance/summary").status_code == 401
    assert (
        client.post("/api/v1/finance/documents", headers=headers, json=payload).status_code == 422
    )


def test_idempotency_scope_and_cross_operation_conflict(client, finance_data, tenant_factory):
    data, headers = finance_data, finance_data["headers"]
    response = client.post(
        "/api/v1/inventory/adjustments",
        headers={
            **headers,
            "Idempotency-Key": "shared-operation-key",
        },
        json={"product_id": data["products"][0]["id"], "delta": "1", "reason": "Count"},
    )
    assert response.status_code == 201
    payload = {"kind": "expense", "reference": "E1", "description": "Expense", "amount": "1"}
    assert draft(client, headers, payload, "shared-operation-key").status_code == 409
    first = draft(client, headers, payload, "tenant-specific-key").json()
    _, other = tenant_factory()
    second = draft(client, other, payload, "tenant-specific-key").json()
    assert first["id"] != second["id"]


def test_archived_customer_can_settle_existing_credit(client, finance_data):
    data, headers = finance_data, finance_data["headers"]
    adjust(client, headers, data["products"][0]["id"], "10")
    post(client, headers, trade(data, "sale", "2", "5"))
    client.delete(f"/api/v1/customers/{data['customer']['id']}", headers=headers)
    assert draft(client, headers, trade(data, "sale")).status_code == 404
    post(client, headers, payment(data, "customer_payment", "10"))
    assert balance(client, data, "customer") == 0
