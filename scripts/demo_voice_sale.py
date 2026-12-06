"""Isolated PostgreSQL mock voice-to-sale demo; no live or paid API calls."""

import argparse
import hashlib
import hmac
import json
import logging
import re
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from whatsapp_assistant.adapters.speech import MockSpeechToTextProvider
from whatsapp_assistant.core.config import get_settings
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.jobs import WhatsAppOutbound
from whatsapp_assistant.main import create_app
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.services.finance import account_balance
from whatsapp_assistant.services.processing import process_inbound, process_outbound

SAMPLE = "Aaj 10 kilo cheeni 180 rupay kilo ke hisaab se bechi hai."


def run_demo(payment="cash"):
    if payment not in {"cash", "credit"}:
        raise ValueError("Unsupported synthetic payment scenario")
    settings = get_settings().model_copy(
        update={
            "app_env": "test",
            "whatsapp_backend": "mock",
            "paid_apis_enabled": False,
            "stt_provider": "mock",
            "extraction_provider": "mock",
            "tts_provider": "mock",
            "voice_replies_enabled": True,
            "meta_app_secret": SecretStr("synthetic-demo-secret"),
        }
    )
    schema = "test_milestones_demo_" + uuid4().hex
    admin = create_engine(
        settings.database_url, connect_args={"connect_timeout": 3}, hide_parameters=True
    )
    engine = None
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    try:
        engine = create_engine(
            settings.database_url,
            connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"},
            hide_parameters=True,
        )
        with engine.begin() as connection:
            config = Config("alembic.ini")
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        factory = sessionmaker(engine, expire_on_commit=False)
        with TestClient(create_app(settings)) as client:
            client.app.state.engine, client.app.state.session_factory = engine, factory
            auth = client.post(
                "/api/v1/businesses",
                json={
                    "code": "voice-demo",
                    "name": "Synthetic demo",
                    "owner_name": "Demo",
                    "email": "owner@example.test",
                    "password": "synthetic-password!",
                },
            ).json()
            headers = {"Authorization": "Bearer " + auth["access_token"]}
            business_id = UUID(auth["business"]["id"])
            channel = client.put(
                "/api/v1/whatsapp/channels",
                headers=headers,
                json={"phone_number_id": "123456789", "waba_id": "987654321"},
            ).json()
            assert (
                client.put(
                    "/api/v1/whatsapp/identities",
                    headers=headers,
                    json={"channel_id": channel["id"], "wa_id": "12025550123"},
                ).status_code
                == 200
            )
            product = client.post(
                "/api/v1/products",
                headers=headers,
                json={"sku": "SUGAR", "name": "Sugar", "unit": "kg", "sale_price": "180"},
            ).json()
            for alias in ["cheeni", "chini", "چینی", "चीनी"]:
                assert (
                    client.post(
                        "/api/v1/assistant/product-aliases",
                        headers=headers,
                        json={"product_id": product["id"], "alias": alias},
                    ).status_code
                    == 201
                )
            customer = client.post(
                "/api/v1/customers", headers=headers, json={"code": "DEMO", "name": "Demo Customer"}
            ).json()
            assert (
                client.post(
                    "/api/v1/inventory/adjustments",
                    headers={**headers, "Idempotency-Key": "opening-demo"},
                    json={
                        "product_id": product["id"],
                        "delta": "100",
                        "reason": "Synthetic opening",
                    },
                ).status_code
                == 201
            )

            def receive(message_id, text=None, audio=False, sender="12025550123"):
                item = {
                    "id": message_id,
                    "from": sender,
                    "type": "audio" if audio else "text",
                }
                item["audio" if audio else "text"] = {"id": "555555"} if audio else {"body": text}
                raw = json.dumps(
                    {
                        "object": "whatsapp_business_account",
                        "entry": [
                            {
                                "id": "987654321",
                                "changes": [
                                    {
                                        "field": "messages",
                                        "value": {
                                            "metadata": {"phone_number_id": "123456789"},
                                            "messages": [item],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ).encode()
                signature = (
                    "sha256=" + hmac.new(b"synthetic-demo-secret", raw, hashlib.sha256).hexdigest()
                )
                response = client.post(
                    "/api/v1/whatsapp/webhook",
                    content=raw,
                    headers={"X-Hub-Signature-256": signature},
                )
                assert response.status_code == 200
                return response.json()["messages"]

            transcription = Transcription(
                text=SAMPLE,
                provider="mock",
                model="demo-fixture",
                language="ur",
                reported_language="urd",
                language_probability=0.99,
            )
            assert receive("wamid.demo-voice", audio=True) == 1
            assert receive("wamid.demo-voice", audio=True) == 0
            assert (
                process_inbound(
                    factory,
                    business_id,
                    settings,
                    speech_factory=lambda _: MockSpeechToTextProvider(transcription),
                )
                == "succeeded"
            )
            with factory() as session:
                question = session.scalar(select(WhatsAppOutbound))
                assert "نقد" in question.text and "ادھار" in question.text
                assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
                assert session.get(Product, UUID(product["id"])).stock_quantity == 100
                assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
            assert receive("wamid.demo-payment", payment) == 1
            assert receive("wamid.demo-payment", payment) == 0
            assert process_inbound(factory, business_id, settings) == "succeeded"
            if payment == "credit":
                with factory() as session:
                    assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
                assert receive("wamid.demo-customer", "Demo Customer") == 1
                assert process_inbound(factory, business_id, settings) == "succeeded"
            with factory() as session:
                document = session.scalar(select(FinancialDocument))
                assert document.status == "draft" and document.amount == 1800
                assert document.paid_amount == (1800 if payment == "cash" else 0)
                assert session.get(Product, UUID(product["id"])).stock_quantity == 100
                assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
                review = session.scalar(
                    select(WhatsAppOutbound).where(WhatsAppOutbound.request_key.like("review:%"))
                )
                nonce = re.search(r"CONFIRM ([a-f0-9]{32})", review.text).group(1)
            assert receive("wamid.demo-unauthorized", "CONFIRM " + nonce, sender="12025550199") == 1
            assert process_inbound(factory, business_id, settings) == "succeeded"
            with factory() as session:
                assert session.scalar(select(FinancialDocument.status)) == "draft"
            assert receive("wamid.demo-confirm", "CONFIRM " + nonce) == 1
            assert receive("wamid.demo-confirm", "CONFIRM " + nonce) == 0
            assert process_inbound(factory, business_id, settings) == "succeeded"
            assert receive("wamid.demo-confirm-again", "CONFIRM " + nonce) == 1
            assert process_inbound(factory, business_id, settings) == "succeeded"
            for _ in range(10):
                if process_outbound(factory, business_id, settings) == "idle":
                    break
            with factory() as session:
                assert session.get(Product, UUID(product["id"])).stock_quantity == 90
                assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 1
                assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
                voices = session.scalars(
                    select(WhatsAppOutbound).where(WhatsAppOutbound.voice_requested.is_(True))
                ).all()
                assert voices and all(
                    row.state == "accepted" and row.speech_status == "synthesized" for row in voices
                )
                assert all(row.reply_language == "ur" for row in voices)
                if payment == "credit":
                    assert (
                        account_balance(session, business_id, "receivable", UUID(customer["id"]))
                        == 1800
                    )
            print(
                json.dumps(
                    {
                        "demo": "passed",
                        "mode": "mock_only",
                        "payment": payment,
                        "no_posting_before_authorized_confirmation": True,
                        "unauthorized_confirmation_rejected": True,
                        "tenant_product_aliases": ["cheeni", "chini", "چینی", "चीनी"],
                        "transcript": "injected_synthetic_fixture",
                        "product": "sugar",
                        "quantity_kg": 10,
                        "unit_price_pkr": 180,
                        "total_pkr": 1800,
                        "cash_or_credit_question": True,
                        "explicit_whatsapp_confirmation": True,
                        "sales_posted": 1,
                        "stock_before_kg": 100,
                        "stock_after_kg": 90,
                        "duplicate_posting_prevented": True,
                        "urdu_voice_reply_contract": True,
                        "audio": "synthetic_audio_not_intelligible_tts",
                        "live_api_calls": 0,
                    }
                )
            )
    finally:
        if engine is not None:
            engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payment", choices=["cash", "credit"], default="cash")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        run_demo(args.payment)
    except Exception:
        print(
            "Demo failed; check local services/FFmpeg and run isolated tests. No secrets printed."
        )
        raise SystemExit(1) from None
