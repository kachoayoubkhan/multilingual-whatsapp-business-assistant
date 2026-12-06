from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import httpx
import pytest
from sqlalchemy import func, select
from test_conversations import MANDATORY, run_message
from test_conversations import sugar_shop as _sugar_fixture  # noqa: F401
from test_jobs import business_id

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.understanding import OpenAIUnderstanding
from whatsapp_assistant.db.conversations import AssistantConversation
from whatsapp_assistant.db.finance import FinancialDocument
from whatsapp_assistant.db.speech import ProviderUsage
from whatsapp_assistant.schemas.understanding import empty_extraction
from whatsapp_assistant.services.usage import guarded_call


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
            indirect=True,
        )


class ScriptedUnderstanding:
    provider, model = "mock", "scripted"

    def __init__(self, **values):
        self.values = values

    def extract(self, text, context):
        return empty_extraction(**self.values)

    def close(self):
        pass


@pytest.mark.parametrize(
    "changes,awaiting",
    [
        ({"total": "1799"}, "total"),
        ({"currency": "USD"}, "currency"),
        (
            {
                "lines": [
                    {"product": "cheeni", "quantity": "10", "unit": "item", "unit_price": "180"}
                ]
            },
            "unit",
        ),
        (
            {"lines": [{"product": "cheeni", "quantity": "10", "unit": "kg", "unit_price": None}]},
            "unit_price",
        ),
    ],
)
def test_conflicting_or_missing_facts_require_clarification(
    client, tenant, sugar_shop, changes, awaiting
):
    facts = {
        "operation": "sale",
        "payment_type": "cash",
        "language": "ur",
        "lines": [{"product": "cheeni", "quantity": "10", "unit": "kg", "unit_price": "180"}],
        **changes,
    }
    run_message(
        client,
        tenant,
        MANDATORY + (" " + changes["currency"] if "currency" in changes else ""),
        extraction_factory=lambda _: ScriptedUnderstanding(**facts),
    )
    with client.app.state.session_factory() as session:
        assert session.scalar(select(AssistantConversation.context))["awaiting"] == awaiting
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0


def test_hindi_and_partial_payment_conversation(client, tenant, sugar_shop):
    reply = run_message(client, tenant, "आज 10 किलो चीनी 180 रुपये किलो के हिसाब से बेची है।")
    assert "नकद" in reply
    reply = run_message(client, tenant, "partial")
    assert "भुगतान" in reply
    client.post("/api/v1/customers", headers=tenant[1], json={"code": "ALI", "name": "Ali"})
    reply = run_message(client, tenant, "500")
    assert "ग्राहक" in reply
    reply = run_message(client, tenant, "Ali")
    assert "1800.00" in reply
    with client.app.state.session_factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.paid_amount == Decimal("500")


@pytest.mark.parametrize(
    "operation,party",
    [
        ("purchase", "supplier"),
        ("expense", None),
        ("customer_payment", "customer"),
        ("supplier_payment", "supplier"),
    ],
)
def test_structured_extraction_reuses_other_financial_draft_services(
    client, tenant, sugar_shop, operation, party
):
    facts = {
        "operation": operation,
        "payment_type": "credit",
        "language": "en",
        "description": "Synthetic expense",
    }
    if party:
        client.post(f"/api/v1/{party}s", headers=tenant[1], json={"code": "PARTY", "name": "Party"})
        facts[party] = "Party"
    if operation == "purchase":
        facts["lines"] = [{"product": "cheeni", "quantity": "1", "unit": "kg", "unit_price": "180"}]
    else:
        facts["amount"] = "50"
    reply = run_message(
        client,
        tenant,
        "Synthetic operation",
        extraction_factory=lambda _: ScriptedUnderstanding(**facts),
    )
    assert "confirm" in reply.lower()
    with client.app.state.session_factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.kind == operation and document.status == "draft"


def test_failed_paid_request_consumes_reservation_and_is_not_repeated(client, tenant):
    settings = client.app.state.settings.model_copy(update={"paid_apis_enabled": True})
    calls = []

    def fail():
        calls.append(1)
        raise RuntimeError("sensitive provider response and financial content")

    for _ in range(2):
        with pytest.raises(ProviderError):
            guarded_call(
                client.app.state.session_factory,
                business_id(tenant),
                settings,
                "test-failure",
                "extraction",
                "openai",
                "test",
                Decimal("0.01"),
                {},
                fail,
            )
    assert calls == [1]
    with client.app.state.session_factory() as session:
        row = session.scalar(select(ProviderUsage))
        assert row.state == "failed" and row.error_code == "provider_call_failed"
        assert "sensitive" not in row.error_code


@pytest.mark.integration
def test_daily_usage_reservation_is_atomic_across_concurrent_calls(postgres_client):
    auth = postgres_client.post(
        "/api/v1/businesses",
        json={
            "code": "quota-test",
            "name": "Quota",
            "owner_name": "Owner",
            "email": "owner@example.test",
            "password": "synthetic-password!",
        },
    ).json()
    from uuid import UUID

    business = UUID(auth["business"]["id"])
    settings = postgres_client.app.state.settings.model_copy(
        update={"paid_apis_enabled": True, "paid_daily_call_limit": 1}
    )
    barrier, calls = Barrier(2), []

    def attempt(index):
        barrier.wait(timeout=10)
        try:
            guarded_call(
                postgres_client.app.state.session_factory,
                business,
                settings,
                f"quota-{index}",
                "stt",
                "openai",
                "test",
                Decimal("0.01"),
                {},
                lambda: calls.append(1) or {},
            )
            return "allowed"
        except ProviderError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, [1, 2])) == ["allowed", "daily_usage_limit"]
    assert calls == [1]


@pytest.mark.parametrize(
    "body",
    [
        {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"refusal": "cannot comply"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": '{"sql":"DROP TABLE"}'}}]},
    ],
)
def test_model_refusals_truncation_and_unexpected_fields_fail_closed(body):
    from whatsapp_assistant.core.config import Settings

    settings = Settings(
        _env_file=None, app_env="test", paid_apis_enabled=True, openai_api_key="synthetic"
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    ) as transport:
        with pytest.raises(ProviderError):
            OpenAIUnderstanding(settings, client=transport).extract("synthetic", {})
