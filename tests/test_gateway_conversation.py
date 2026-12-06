import re
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_conversations import MANDATORY
from test_conversations import sugar_shop as _shop_fixture  # noqa: F401
from test_jobs import business_id, incoming

from whatsapp_assistant.adapters.speech import MockSpeechToTextProvider
from whatsapp_assistant.adapters.voice import MockTextToSpeechProvider
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.jobs import WhatsAppOutbound
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.services.processing import process_inbound, process_outbound
from whatsapp_assistant.webhook_gateway import create_gateway


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
            indirect=True,
        )


@pytest.mark.parametrize("payment", ["cash", "credit"])
def test_full_mock_conversation_through_public_boundary(client, tenant, sugar_shop, payment):
    factory, settings = client.app.state.session_factory, client.app.state.settings
    settings.voice_replies_enabled = True
    transcript = Transcription(
        text=MANDATORY, provider="mock", model="offline", language="ur", language_probability=0.99
    )
    client.post(
        "/api/v1/customers", headers=tenant[1], json={"code": "DEMO", "name": "Demo Customer"}
    )

    def backend(request):
        response = client.request(
            request.method,
            request.url.raw_path.decode(),
            content=request.content,
            headers={name: value for name, value in request.headers.items() if name != "host"},
        )
        return httpx.Response(
            response.status_code,
            content=response.content,
            headers={"content-type": response.headers.get("content-type", "application/json")},
        )

    def process():
        assert (
            process_inbound(
                factory,
                business_id(tenant),
                settings,
                speech_factory=lambda _: MockSpeechToTextProvider(transcript),
            )
            == "succeeded"
        )

    with TestClient(create_gateway(transport=httpx.MockTransport(backend))) as public:
        assert public.get("/api/v1/assistant/usage").status_code == 404
        assert incoming(public, "wamid.gateway-voice", kind="audio").json()["messages"] == 1
        assert incoming(public, "wamid.gateway-voice", kind="audio").json()["messages"] == 0
        process()
        with factory() as session:
            question = session.scalar(select(WhatsAppOutbound))
            assert "نقد" in question.text and "ادھار" in question.text
            assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
        incoming(public, "wamid.gateway-payment", text=payment)
        process()
        if payment == "credit":
            with factory() as session:
                assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
            incoming(public, "wamid.gateway-customer", text="Demo Customer")
            process()
        with factory() as session:
            document = session.scalar(select(FinancialDocument))
            assert (
                document.status == "draft"
                and document.currency == "PKR"
                and document.amount == 1800
            )
            assert document.paid_amount == (1800 if payment == "cash" else 0)
            assert session.get(Product, UUID(sugar_shop["id"])).stock_quantity == 100
            assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
            review = session.scalar(
                select(WhatsAppOutbound).where(WhatsAppOutbound.request_key.like("review:%"))
            )
            nonce = re.search(r"CONFIRM ([a-f0-9]{32})", review.text).group(1)
        incoming(public, "wamid.gateway-untrusted", text="CONFIRM " + nonce, sender="12025550199")
        process()
        with factory() as session:
            assert session.scalar(select(FinancialDocument.status)) == "draft"
        incoming(public, "wamid.gateway-confirm", text="CONFIRM " + nonce)
        process()
        assert (
            incoming(public, "wamid.gateway-confirm", text="CONFIRM " + nonce).json()["messages"]
            == 0
        )
        incoming(public, "wamid.gateway-confirm-again", text="CONFIRM " + nonce)
        process()
    synthesized = []

    class RecordingVoice(MockTextToSpeechProvider):
        def synthesize(self, text, language):
            synthesized.append(language)
            return super().synthesize(text, language)

    def selected_voice(config):
        assert config.tts_provider == "mock" and not config.paid_apis_enabled
        return RecordingVoice()

    for _ in range(12):
        if (
            process_outbound(factory, business_id(tenant), settings, voice_factory=selected_voice)
            == "idle"
        ):
            break
    with factory() as session:
        assert session.get(Product, UUID(sugar_shop["id"])).stock_quantity == 90
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 1
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
        assert synthesized and set(synthesized) == {"ur"}
        rows = session.scalars(select(WhatsAppOutbound)).all()
        assert all(row.state == "accepted" for row in rows)
        assert all(row.recipient in {"12025550123", "12025550199"} for row in rows)
