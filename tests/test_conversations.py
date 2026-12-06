import json
import re
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_jobs import business_id, incoming
from test_whatsapp import payload, signed_post

from whatsapp_assistant.adapters.speech import MockSpeechToTextProvider
from whatsapp_assistant.adapters.understanding import MockUnderstanding, OpenAIUnderstanding
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.conversations import AssistantConversation, AssistantTurn
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.jobs import WhatsAppOutbound
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.schemas.understanding import BusinessExtraction, empty_extraction
from whatsapp_assistant.services.processing import process_inbound

MANDATORY = "Aaj 10 kilo cheeni 180 rupay kilo ke hisaab se bechi hai."


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
            indirect=True,
        )


@pytest.fixture(name="sugar_shop")
def sugar_shop(client, tenant, wa_channel):
    headers = tenant[1]
    response = client.post(
        "/api/v1/whatsapp/identities",
        headers=headers,
        json={"channel_id": wa_channel["id"], "wa_id": "12025550123"},
    )
    assert response.status_code == 201
    product = client.post(
        "/api/v1/products",
        headers=headers,
        json={
            "sku": "SUGAR",
            "name": "Sugar",
            "unit": "kg",
            "sale_price": "180",
        },
    ).json()
    for alias in ["cheeni", "چینی", "चीनी"]:
        assert (
            client.post(
                "/api/v1/assistant/product-aliases",
                headers=headers,
                json={"product_id": product["id"], "alias": alias},
            ).status_code
            == 201
        )
    assert (
        client.post(
            "/api/v1/inventory/adjustments",
            headers={**headers, "Idempotency-Key": "sugar-opening"},
            json={"product_id": product["id"], "delta": "100", "reason": "Opening synthetic stock"},
        ).status_code
        == 201
    )
    return product


def run_message(client, tenant, text, *, speech=None, extraction_factory=None):
    message_id = "wamid." + uuid4().hex
    incoming(
        client,
        message_id,
        text=text if speech is None else None,
        kind="audio" if speech else "text",
    )
    kwargs = {}
    if speech:
        kwargs["speech_factory"] = lambda _: MockSpeechToTextProvider(speech)
    if extraction_factory:
        kwargs["extraction_factory"] = extraction_factory
    status = process_inbound(
        client.app.state.session_factory, business_id(tenant), client.app.state.settings, **kwargs
    )
    assert status == "succeeded", status
    with client.app.state.session_factory() as session:
        return session.scalar(
            select(WhatsAppOutbound)
            .where(WhatsAppOutbound.inbound_id.is_not(None))
            .order_by(WhatsAppOutbound.sequence.desc())
            .limit(1)
        ).text


def test_mandatory_voice_sale_cash_clarification_confirmation_and_dedup(client, tenant, sugar_shop):
    transcript = Transcription(
        text=MANDATORY,
        provider="mock",
        model="urdu-sale-fixture",
        language="ur",
        reported_language="urd",
        language_probability=0.99,
    )
    reply = run_message(client, tenant, None, speech=transcript)
    assert "نقد" in reply and "ادھار" in reply
    factory = client.app.state.session_factory
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
        assert session.get(Product, UUID(sugar_shop["id"])).stock_quantity == 100
        context = session.scalar(select(AssistantConversation.context))
        assert context["lines"][0]["product"] == "cheeni"
        assert (
            context["lines"][0]["quantity"] == "10" and context["lines"][0]["unit_price"] == "180"
        )
    reply = run_message(client, tenant, "cash")
    assert "1800.00 PKR" in reply and "تصدیق" in reply
    with factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.status == "draft" and document.amount == Decimal("1800")
        assert document.paid_amount == document.amount
        review = session.scalar(
            select(WhatsAppOutbound).where(WhatsAppOutbound.request_key.like("review:%"))
        )
        nonce = re.search(r"CONFIRM ([a-f0-9]{32})", review.text).group(1)
        assert "کل رقم" in review.text
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
    reply = run_message(client, tenant, "CONFIRM " + nonce)
    assert "تصدیق" in reply and "ایک مرتبہ" in reply
    run_message(client, tenant, "CONFIRM " + nonce)
    with factory() as session:
        assert session.get(Product, UUID(sugar_shop["id"])).stock_quantity == 90
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 1
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
        assert session.scalar(select(func.count()).select_from(AssistantTurn)) == 4


def test_credit_requires_existing_customer_followup(client, tenant, sugar_shop):
    reply = run_message(client, tenant, MANDATORY)
    assert "نقد" in reply
    reply = run_message(client, tenant, "credit")
    assert "گاہک" in reply
    client.post("/api/v1/customers", headers=tenant[1], json={"code": "ALI", "name": "Ali"})
    reply = run_message(client, tenant, "Ali")
    assert "1800.00" in reply
    with client.app.state.session_factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.paid_amount == 0 and document.customer_id is not None


def test_alias_and_audit_isolation(client, tenant, wa_channel, sugar_shop, tenant_factory):
    other, headers = tenant_factory()
    assert (
        client.post(
            "/api/v1/assistant/product-aliases",
            headers=headers,
            json={"product_id": sugar_shop["id"], "alias": "cheeni"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/assistant/product-aliases", headers=headers).json() == []
    assert client.get("/api/v1/assistant/product-aliases").status_code == 401
    assert (
        client.post(
            "/api/v1/assistant/product-aliases",
            headers=tenant[1],
            json={"product_id": sugar_shop["id"], "alias": " CHEENI "},
        ).status_code
        == 409
    )
    run_message(client, tenant, MANDATORY)
    with client.app.state.session_factory() as session:
        conversation = session.scalar(select(AssistantConversation))
    path = f"/api/v1/assistant/conversations/{conversation.id}/audit"
    assert client.get(path, headers=headers).status_code == 404
    assert len(client.get(path, headers=tenant[1]).json()) == 1


def test_unverified_noisy_mixed_language_audio_never_creates_draft(client, tenant, sugar_shop):
    for language, issues in [
        ("ps", []),
        ("skr", []),
        ("bal", []),
        ("ur", ["mixed_language"]),
        ("hi", ["unclear_audio"]),
    ]:
        reply = run_message(
            client,
            tenant,
            None,
            speech=Transcription(
                text=MANDATORY,
                provider="mock",
                model="unverified-fixture",
                language=language,
                language_probability=0.99,
                issues=issues,
            ),
        )
        assert reply
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0


def test_stock_report_and_unknown_sender_cannot_post(client, tenant, sugar_shop):
    reply = run_message(client, tenant, "stock sugar")
    assert "100.000 kg" in reply
    incoming(client, "wamid.foreign", text=MANDATORY, sender="12025550199")
    assert (
        process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )
        == "succeeded"
    )
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: {**data, "sql": "DROP TABLE products"},
        lambda data: {**data, "business_id": str(uuid4())},
        lambda data: {
            **data,
            "lines": [{"product": "sugar", "quantity": 10.0, "unit": "kg", "unit_price": "180"}],
        },
        lambda data: {
            **data,
            "lines": [{"product": "sugar", "quantity": "-10", "unit": "kg", "unit_price": "180"}],
        },
    ],
)
def test_strict_schema_rejects_sql_ids_floats_and_negative_values(mutate):
    data = empty_extraction().model_dump(mode="json")
    with pytest.raises(ValidationError):
        BusinessExtraction.model_validate(mutate(data))


def test_openai_uses_strict_structured_output_and_no_tools():
    def respond(request):
        body = json.loads(request.content)
        assert body["response_format"]["json_schema"]["strict"] is True
        assert body["store"] is False and "tools" not in body
        schema = body["response_format"]["json_schema"]["schema"]
        assert schema["additionalProperties"] is False
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": MockUnderstanding().extract(MANDATORY, {}).model_dump_json()
                        },
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        result = OpenAIUnderstanding(
            Settings(
                _env_file=None, app_env="test", paid_apis_enabled=True, openai_api_key="synthetic"
            ),
            client=transport,
        ).extract(MANDATORY, {})
    assert result.operation == "sale" and result.payment_type == "unknown"


@pytest.mark.parametrize("kind", ["interactive", "audio"])
def test_confirmation_avoids_llm_spending_and_audio_cannot_silently_post(
    client, tenant, sugar_shop, kind
):
    run_message(client, tenant, MANDATORY)
    run_message(client, tenant, "cash")
    with client.app.state.session_factory() as session:
        review = session.scalar(
            select(WhatsAppOutbound).where(WhatsAppOutbound.request_key.like("review:%"))
        )
        nonce = re.search(r"CONFIRM ([a-f0-9]{32})", review.text).group(1)
    if kind == "interactive":
        data = payload("wamid.interactive-confirm", kind="interactive")
        item = data["entry"][0]["changes"][0]["value"]["messages"][0]
        item["interactive"]["button_reply"]["id"] = "confirm:" + nonce
        assert signed_post(client, data).status_code == 200

        def forbidden(*args):
            raise AssertionError("Canonical confirmations must never call a paid extractor")

        assert (
            process_inbound(
                client.app.state.session_factory,
                business_id(tenant),
                client.app.state.settings,
                extraction_factory=forbidden,
            )
            == "succeeded"
        )
    else:
        run_message(
            client,
            tenant,
            None,
            speech=Transcription(
                text="CONFIRM " + nonce,
                language="ur",
                language_probability=0.99,
                provider="mock",
                model="confirmation-fixture",
            ),
        )
    with client.app.state.session_factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.status == ("posted" if kind == "interactive" else "draft")
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == (
            2 if kind == "interactive" else 0
        )
