import json

from sqlalchemy import func, select
from test_whatsapp import payload, signed_post

from whatsapp_assistant.core.logging import log_webhook
from whatsapp_assistant.db.jobs import ProcessingJob
from whatsapp_assistant.db.whatsapp import WhatsAppInbound


def records(caplog):
    return [
        json.loads(r.message)
        for r in caplog.records
        if r.message.startswith('{"event": "webhook_trace"')
    ]


def test_unknown_channel_acknowledged_but_observable(client, caplog):
    from pydantic import SecretStr

    client.app.state.settings.meta_app_secret = SecretStr("synthetic-app-secret")
    result = signed_post(client, payload())
    assert result.status_code == 200 and result.json()["messages"] == 0
    logs = records(caplog)
    assert any(r.get("code") == "valid" and r["stage"] == "signature" for r in logs)
    assert any(r.get("code") == "channel_unmapped" for r in logs)
    assert any(r.get("status") == 200 and r["stage"] == "api_response" for r in logs)
    assert "12025550123" not in str(logs)
    assert "Hello from synthetic WhatsApp" not in str(logs)
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppInbound)) == 0
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 0


def test_duplicate_and_signature_failure_are_observable(client, wa_channel, caplog):
    signed_post(client, payload())
    signed_post(client, payload())
    assert client.post("/api/v1/whatsapp/webhook", content=b"private-content").status_code == 403
    logs = records(caplog)
    assert any(r.get("code") == "duplicate_message" for r in logs)
    assert any(r.get("code") == "invalid" for r in logs)
    assert "private-content" not in str(logs)


def test_diagnostic_allowlist_drops_arbitrary_values(caplog):
    log_webhook("signature", trace="secret-token", code="private-message", kind="private-phone")
    entry = records(caplog)[-1]
    assert entry == {"event": "webhook_trace", "stage": "signature"}
