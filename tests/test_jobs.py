import json
import re
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from test_whatsapp import payload, signed_post, synthetic_wav

from whatsapp_assistant.adapters.meta import MetaWhatsAppAdapter, ProviderError
from whatsapp_assistant.core.logging import log_event
from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.jobs import (
    JobAction,
    ProcessingJob,
    WhatsAppConfirmation,
    WhatsAppOutbound,
)
from whatsapp_assistant.db.whatsapp import WhatsAppInbound
from whatsapp_assistant.services.outbox import claim, now_utc
from whatsapp_assistant.services.processing import (
    MockCloudAdapter,
    process_inbound,
    process_outbound,
)


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            [
                "sqlite",
                pytest.param(
                    "postgres",
                    marks=pytest.mark.integration,
                ),
            ],
            indirect=True,
        )


def business_id(tenant):
    return UUID(tenant[0]["business"]["id"])


def incoming(client, message_id="wamid.queued", *, text=None, kind="text", sender="12025550123"):
    data = payload(message_id, kind=kind, sender=sender)
    if text:
        data["entry"][0]["changes"][0]["value"]["messages"][0]["text"]["body"] = text
    response = signed_post(client, data)
    assert response.status_code == 200, response.text
    return response


def make_due(client, model):
    with client.app.state.session_factory() as session:
        for row in session.scalars(select(model)):
            row.next_attempt_at = now_utc() - timedelta(seconds=1)
            if row.state == "running":
                row.lease_until = now_utc() - timedelta(seconds=1)
        session.commit()


def test_duplicate_webhook_one_job_one_reply_and_recipient(client, tenant, wa_channel):
    assert incoming(client).json()["messages"] == 1
    assert incoming(client).json()["messages"] == 0
    factory, settings = client.app.state.session_factory, client.app.state.settings
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1
    assert process_inbound(factory, business_id(tenant), settings) == "succeeded"
    assert process_inbound(factory, business_id(tenant), settings) == "idle"
    sent = []

    class RecordingAdapter(MockCloudAdapter):
        def send_text(self, recipient, text, callback_id=None):
            sent.append(recipient)
            return super().send_text(recipient, text, callback_id)

    assert (
        process_outbound(
            factory, business_id(tenant), settings, adapter_factory=lambda *_: RecordingAdapter()
        )
        == "accepted"
    )
    assert sent == ["12025550123"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 1


def test_audio_uses_authenticated_mock_media_and_preprocessor(
    client, tenant, wa_channel, monkeypatch
):
    incoming(client, kind="audio")
    content = synthetic_wav()
    called = []

    def respond(request):
        assert request.headers["authorization"] == "Bearer synthetic-token"
        called.append(request.url.host)
        if request.url.host == "graph.facebook.com":
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/audio",
                    "mime_type": "audio/ogg",
                    "file_size": len(content),
                },
            )
        return httpx.Response(200, content=content)

    monkeypatch.setattr(
        "whatsapp_assistant.services.processing.preprocess_audio", lambda audio, _: audio
    )
    settings = client.app.state.settings.model_copy(
        update={
            "whatsapp_backend": "real",
            "whatsapp_access_token": __import__("pydantic").SecretStr("synthetic-token"),
        }
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        result = process_inbound(
            client.app.state.session_factory,
            business_id(tenant),
            settings,
            adapter_factory=lambda config, channel: MetaWhatsAppAdapter(
                config, channel.phone_number_id, client=transport
            ),
        )
    assert result == "succeeded"
    assert called == ["graph.facebook.com", "lookaside.fbsbx.com"]
    with client.app.state.session_factory() as session:
        assert session.scalar(select(WhatsAppInbound.processed_audio)) == content


def test_bounded_failure_backoff_ordering_manual_retry_and_skip(
    client, tenant, wa_channel, monkeypatch
):
    incoming(client, "wamid.first")
    incoming(client, "wamid.second")

    def broken(*args):
        raise RuntimeError("sensitive raw input must never be persisted")

    monkeypatch.setattr("whatsapp_assistant.services.processing.handle_confirmation", broken)
    factory, settings = client.app.state.session_factory, client.app.state.settings
    for attempt in range(1, 6):
        before = now_utc()
        assert process_inbound(factory, business_id(tenant), settings) == (
            "retry" if attempt < 5 else "failed"
        )
        with factory() as session:
            first, second = session.scalars(
                select(ProcessingJob).order_by(ProcessingJob.sequence)
            ).all()
            assert first.attempts == attempt and second.attempts == 0
            assert first.last_error_code == "processing_failure"
            if attempt < 5:
                assert (
                    first.next_attempt_at.replace(tzinfo=before.tzinfo) - before
                ).total_seconds() >= 2**attempt - 1
        assert process_inbound(factory, business_id(tenant), settings) == "idle"
        make_due(client, ProcessingJob)
    path = f"/api/v1/whatsapp/jobs/{first.id}/action"
    assert (
        client.post(
            path, headers=tenant[1], json={"action": "retry", "reason": "Fixed adapter"}
        ).status_code
        == 200
    )
    assert process_inbound(factory, business_id(tenant), settings) == "retry"
    with factory() as session:
        row = session.get(ProcessingJob, first.id)
        row.state = "failed"
        session.commit()
    assert (
        client.post(
            path, headers=tenant[1], json={"action": "skip", "reason": "Poison fixture"}
        ).status_code
        == 200
    )
    monkeypatch.setattr(
        "whatsapp_assistant.services.processing.handle_confirmation", lambda *_: None
    )
    assert process_inbound(factory, business_id(tenant), settings) == "succeeded"
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(JobAction)) == 2


def test_worker_crash_reclaims_expired_lease_and_fences_old_claim(client, tenant, wa_channel):
    incoming(client)
    factory = client.app.state.session_factory
    with factory() as session:
        first_ticket = claim(session, ProcessingJob, business_id(tenant))
    with factory() as session:
        assert claim(session, ProcessingJob, business_id(tenant)) is None
    make_due(client, ProcessingJob)
    assert process_inbound(factory, business_id(tenant), client.app.state.settings) == "succeeded"
    with factory() as session:
        row = session.get(ProcessingJob, first_ticket[0])
        assert row.attempts == 2 and row.claim_token is None
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 1


def enqueue_text(client, tenant, channel):
    response = client.post(
        "/api/v1/whatsapp/outbound",
        headers={
            **tenant[1],
            "Idempotency-Key": "outbound-test-key",
        },
        json={"channel_id": channel["id"], "recipient": "12025550123", "text": "Synthetic reply"},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_outbound_retry_uncertain_and_status_reconciliation(client, tenant, wa_channel):
    outbound = enqueue_text(client, tenant, wa_channel)
    assert enqueue_text(client, tenant, wa_channel)["id"] == outbound["id"]
    factory, settings = client.app.state.session_factory, client.app.state.settings

    class Throttled(MockCloudAdapter):
        def send_text(self, *args):
            raise ProviderError("rate_limited", retryable=True)

    assert (
        process_outbound(
            factory, business_id(tenant), settings, adapter_factory=lambda *_: Throttled()
        )
        == "retry"
    )
    make_due(client, WhatsAppOutbound)

    class Ambiguous(MockCloudAdapter):
        def send_text(self, *args):
            raise ProviderError("transport_failure", uncertain=True)

    assert (
        process_outbound(
            factory, business_id(tenant), settings, adapter_factory=lambda *_: Ambiguous()
        )
        == "uncertain"
    )
    assert process_outbound(factory, business_id(tenant), settings) == "idle"
    action_path = f"/api/v1/whatsapp/outbound/{outbound['id']}/action"
    assert (
        client.post(
            action_path, headers=tenant[1], json={"action": "retry", "reason": "Unknown"}
        ).status_code
        == 409
    )
    data = payload()
    value = data["entry"][0]["changes"][0]["value"]
    del value["messages"]
    value["statuses"] = [
        {
            "id": "wamid.actual-send",
            "recipient_id": "12025550123",
            "status": "read",
            "timestamp": "1796460000",
            "biz_opaque_callback_data": outbound["id"],
        }
    ]
    assert signed_post(client, data).status_code == 200
    value["statuses"][0]["status"] = "sent"
    assert signed_post(client, data).status_code == 200
    record = client.get("/api/v1/whatsapp/outbound", headers=tenant[1]).json()[0]
    assert record["state"] == "read" and record["provider_message_id"] == "wamid.actual-send"


def test_real_send_crash_is_quarantined_not_resent(client, tenant, wa_channel):
    record = enqueue_text(client, tenant, wa_channel)
    factory = client.app.state.session_factory
    with factory() as session:
        session.get(WhatsAppOutbound, UUID(record["id"])).integration_mode = "real"
        session.commit()
        claim(session, WhatsAppOutbound, business_id(tenant), outbound=True)
    make_due(client, WhatsAppOutbound)
    assert process_outbound(factory, business_id(tenant), client.app.state.settings) == "idle"
    with factory() as session:
        assert session.get(WhatsAppOutbound, UUID(record["id"])).state == "uncertain"


def test_jobs_and_manual_actions_cannot_cross_tenants(client, tenant, wa_channel, tenant_factory):
    incoming(client)
    _, other = tenant_factory()
    assert client.get("/api/v1/whatsapp/jobs", headers=other).json() == []
    assert client.get("/api/v1/whatsapp/jobs").status_code == 401
    with client.app.state.session_factory() as session:
        record = session.scalar(select(ProcessingJob))
    assert (
        client.post(
            f"/api/v1/whatsapp/jobs/{record.id}/action",
            headers=other,
            json={"action": "retry", "reason": "Foreign"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/whatsapp/outbound",
            headers={**other, "Idempotency-Key": "foreign-key"},
            json={"channel_id": wa_channel["id"], "recipient": "12025550123", "text": "No"},
        ).status_code
        == 404
    )


def setup_sale_review(client, tenant, channel):
    headers = tenant[1]
    assert (
        client.post(
            "/api/v1/whatsapp/identities",
            headers=headers,
            json={"channel_id": channel["id"], "wa_id": "12025550123"},
        ).status_code
        == 201
    )
    customer = client.post(
        "/api/v1/customers", headers=headers, json={"code": "C", "name": "Customer"}
    ).json()
    product = client.post(
        "/api/v1/products",
        headers=headers,
        json={"sku": "P", "name": "Product", "sale_price": "10"},
    ).json()
    assert (
        client.post(
            "/api/v1/inventory/adjustments",
            headers={**headers, "Idempotency-Key": "opening-stock"},
            json={"product_id": product["id"], "delta": "5", "reason": "Opening"},
        ).status_code
        == 201
    )
    document = client.post(
        "/api/v1/finance/documents",
        headers={**headers, "Idempotency-Key": "sale-draft"},
        json={
            "kind": "sale",
            "reference": "SALE1",
            "description": "Synthetic WhatsApp sale",
            "customer_id": customer["id"],
            "lines": [{"product_id": product["id"], "quantity": "2", "unit_price": "10"}],
        },
    ).json()
    response = client.post(
        "/api/v1/whatsapp/confirmations",
        headers={**headers, "Idempotency-Key": "sale-review"},
        json={"channel_id": channel["id"], "document_id": document["id"]},
    )
    assert response.status_code == 202, response.text
    with client.app.state.session_factory() as session:
        review = session.get(WhatsAppOutbound, UUID(response.json()["outbound_id"]))
        nonce = re.search(r"CONFIRM ([a-f0-9]{32})", review.text).group(1)
    return document, product, nonce


def test_whatsapp_confirmation_cannot_duplicate_sale_even_on_worker_replay(
    client, tenant, wa_channel
):
    document, product, nonce = setup_sale_review(client, tenant, wa_channel)
    incoming(client, "wamid.confirm-1", text="CONFIRM " + nonce)
    factory, settings = client.app.state.session_factory, client.app.state.settings
    assert process_inbound(factory, business_id(tenant), settings) == "succeeded"
    assert process_inbound(factory, business_id(tenant), settings) == "idle"
    incoming(client, "wamid.confirm-2", text="CONFIRM " + nonce)
    assert process_inbound(factory, business_id(tenant), settings) == "succeeded"
    with factory() as session:
        assert session.get(FinancialDocument, UUID(document["id"])).status == "posted"
        assert session.get(Product, UUID(product["id"])).stock_quantity == 3
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
        assert session.scalar(select(WhatsAppConfirmation.consumed_at)) is not None


def test_posting_and_job_completion_roll_back_together(client, tenant, wa_channel):
    document, product, nonce = setup_sale_review(client, tenant, wa_channel)
    incoming(client, text="CONFIRM " + nonce)

    def crash_after_post(session, context, instances):
        if any(
            isinstance(row, ProcessingJob) and row.state == "succeeded" for row in session.dirty
        ):
            raise RuntimeError("simulated crash before transaction commit")

    event.listen(Session, "before_flush", crash_after_post)
    factory, settings = client.app.state.session_factory, client.app.state.settings
    try:
        assert process_inbound(factory, business_id(tenant), settings) == "retry"
    finally:
        event.remove(Session, "before_flush", crash_after_post)
    with factory() as session:
        assert session.get(FinancialDocument, UUID(document["id"])).status == "draft"
        assert session.get(Product, UUID(product["id"])).stock_quantity == 5
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
        assert session.scalar(select(WhatsAppConfirmation.consumed_at)) is None
    make_due(client, ProcessingJob)
    assert process_inbound(factory, business_id(tenant), settings) == "succeeded"


@pytest.mark.parametrize("unauthorized", ["foreign_sender", "expired", "deactivated"])
def test_whatsapp_confirmation_rejects_untrusted_sender_or_expired_review(
    client, tenant, wa_channel, unauthorized
):
    from whatsapp_assistant.db.business import User

    document, _, nonce = setup_sale_review(client, tenant, wa_channel)
    with client.app.state.session_factory() as session:
        if unauthorized == "expired":
            session.scalar(select(WhatsAppConfirmation)).expires_at = now_utc() - timedelta(
                seconds=1
            )
        elif unauthorized == "deactivated":
            session.get(User, UUID(tenant[0]["user"]["id"])).active = False
        session.commit()
    incoming(
        client,
        text="CONFIRM " + nonce,
        sender="12025550199" if unauthorized == "foreign_sender" else "12025550123",
    )
    assert (
        process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )
        == "succeeded"
    )
    with client.app.state.session_factory() as session:
        assert session.get(FinancialDocument, UUID(document["id"])).status == "draft"


def test_structured_logs_allowlist(caplog):
    log_event(
        "work_retry", business_id=uuid4(), resource_id=uuid4(), attempt=2, code="rate_limited"
    )
    record = json.loads(caplog.records[-1].message)
    assert set(record) == {"event", "business_id", "resource_id", "attempt", "code"}


def test_cancel_via_whatsapp_and_confirmation_request_replay(client, tenant, wa_channel):
    document, product, nonce = setup_sale_review(client, tenant, wa_channel)
    response = client.post(
        "/api/v1/whatsapp/confirmations",
        headers={
            **tenant[1],
            "Idempotency-Key": "sale-review",
        },
        json={"channel_id": wa_channel["id"], "document_id": document["id"]},
    )
    assert response.status_code == 202
    incoming(client, text="CANCEL " + nonce)
    assert (
        process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )
        == "succeeded"
    )
    with client.app.state.session_factory() as session:
        assert session.get(FinancialDocument, UUID(document["id"])).status == "cancelled"
        assert session.get(Product, UUID(product["id"])).stock_quantity == 5
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0


def test_owner_identity_revocation_blocks_existing_confirmation(client, tenant, wa_channel):
    document, _, nonce = setup_sale_review(client, tenant, wa_channel)
    from whatsapp_assistant.db.whatsapp import WhatsAppIdentity

    with client.app.state.session_factory() as session:
        identity = session.scalar(select(WhatsAppIdentity))
        identity_id = identity.id
    assert (
        client.delete(f"/api/v1/whatsapp/identities/{identity_id}", headers=tenant[1]).status_code
        == 204
    )
    incoming(client, text="CONFIRM " + nonce)
    assert (
        process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )
        == "succeeded"
    )
    with client.app.state.session_factory() as session:
        assert session.get(FinancialDocument, UUID(document["id"])).status == "draft"


def test_outbound_audio_upload_preprocessing_and_correct_recipient(
    client, tenant, wa_channel, monkeypatch
):
    import base64

    response = client.post(
        "/api/v1/whatsapp/outbound",
        headers={
            **tenant[1],
            "Idempotency-Key": "audio-reply-key",
        },
        json={
            "channel_id": wa_channel["id"],
            "recipient": "12025550123",
            "kind": "audio",
            "audio_base64": base64.b64encode(synthetic_wav()).decode(),
        },
    )
    assert response.status_code == 202
    calls = []
    monkeypatch.setattr(
        "whatsapp_assistant.services.processing.preprocess_audio",
        lambda content, settings, **kwargs: b"normalized-ogg",
    )

    class AudioAdapter(MockCloudAdapter):
        def upload_audio(self, content):
            assert content == b"normalized-ogg"
            calls.append("upload")
            return "123456789"

        def send_audio(self, recipient, media_id, callback_id=None):
            assert recipient == "12025550123" and media_id == "123456789"
            calls.append("send_audio")
            return super().send_audio(recipient, media_id, callback_id)

    assert (
        process_outbound(
            client.app.state.session_factory,
            business_id(tenant),
            client.app.state.settings,
            adapter_factory=lambda *_: AudioAdapter(),
        )
        == "accepted"
    )
    assert calls == ["upload", "send_audio"]
    with client.app.state.session_factory() as session:
        assert session.scalar(select(WhatsAppOutbound.audio)) is None
