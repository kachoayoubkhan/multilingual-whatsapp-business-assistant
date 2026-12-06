import hashlib
import hmac
import io
import json
import wave

import httpx
import pytest
from sqlalchemy import func, select

from whatsapp_assistant.adapters.meta import MetaWhatsAppAdapter, ProviderError
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.whatsapp import WhatsAppInbound, WhatsAppStatus
from whatsapp_assistant.services.audio import preprocess_audio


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


def payload(message_id="wamid.test-1", *, kind="text", sender="12025550123"):
    message = {"id": message_id, "from": sender, "type": kind, "timestamp": "1796460000"}
    if kind == "text":
        message["text"] = {"body": "Hello from synthetic WhatsApp"}
    elif kind == "audio":
        message["audio"] = {"id": "555555", "mime_type": "audio/ogg"}
    elif kind == "interactive":
        message["interactive"] = {
            "type": "button_reply",
            "button_reply": {
                "id": "confirm:synthetic",
                "title": "Confirm",
            },
        }
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "987654321",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "123456789"},
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def signed_post(client, data, *, raw=None, secret="synthetic-app-secret"):
    raw = raw if raw is not None else json.dumps(data).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        "/api/v1/whatsapp/webhook",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
        },
    )


def test_webhook_verification_raw_challenge_and_rejections(client, wa_channel):
    params = {
        "hub.mode": "subscribe",
        "hub.verify_token": "synthetic-verify-token",
        "hub.challenge": "00123456",
    }
    response = client.get("/api/v1/whatsapp/webhook", params=params)
    assert response.status_code == 200 and response.text == "00123456"
    assert response.headers["content-type"].startswith("text/plain")
    for change in [{"hub.mode": "wrong"}, {"hub.verify_token": "wrong"}, {"hub.challenge": ""}]:
        assert (
            client.get("/api/v1/whatsapp/webhook", params={**params, **change}).status_code == 403
        )


def test_raw_body_signature_and_missing_configuration(client, wa_channel, session):
    data = payload()
    assert signed_post(client, data, secret="wrong").status_code == 403
    assert client.post("/api/v1/whatsapp/webhook", json=data).status_code == 403
    raw = b'{ "object": "whatsapp_business_account", "entry": [] }'
    assert signed_post(client, {}, raw=raw).status_code == 200
    signature = (
        "sha256="
        + hmac.new(b"synthetic-app-secret", json.dumps(data).encode(), hashlib.sha256).hexdigest()
    )
    assert (
        client.post(
            "/api/v1/whatsapp/webhook",
            content=json.dumps(data, indent=2),
            headers={"X-Hub-Signature-256": signature},
        ).status_code
        == 403
    )
    assert session.scalar(select(func.count()).select_from(WhatsAppInbound)) == 0


@pytest.mark.parametrize("kind", ["text", "audio", "interactive"])
def test_inbound_parse_deduplication_and_untrusted_tenant(client, wa_channel, session, kind):
    data = payload(kind=kind)
    data["business_id"] = "untrusted"
    assert signed_post(client, data).json()["messages"] == 1
    assert signed_post(client, data).json()["messages"] == 0
    rows = session.scalars(select(WhatsAppInbound)).all()
    assert len(rows) == 1 and str(rows[0].business_id) == wa_channel["business_id"]
    assert rows[0].kind == kind and rows[0].sender == "12025550123"


def test_status_and_list_reply_parse(client, wa_channel, session):
    data = payload(kind="interactive")
    value = data["entry"][0]["changes"][0]["value"]
    value["messages"][0]["interactive"] = {"list_reply": {"id": "option-1", "title": "Option"}}
    value["statuses"] = [
        {
            "id": "wamid.outbound",
            "status": "read",
            "recipient_id": "12025550123",
            "timestamp": "1796460000",
            "biz_opaque_callback_data": "test",
        }
    ]
    assert signed_post(client, data).status_code == 200
    assert signed_post(client, data).status_code == 200
    assert session.scalar(select(func.count()).select_from(WhatsAppStatus)) == 1
    assert session.scalar(select(WhatsAppInbound.interactive_id)) == "option-1"


def test_channel_and_identity_owner_tenant_access(client, wa_channel, tenant_factory, tenant):
    _, other = tenant_factory()
    assert (
        client.post(
            "/api/v1/whatsapp/identities",
            headers=other,
            json={"channel_id": wa_channel["id"], "wa_id": "12025550123"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/whatsapp/channels", headers=other).json() == []
    assert client.get("/api/v1/whatsapp/channels").status_code == 401
    response = client.post(
        "/api/v1/whatsapp/identities",
        headers=tenant[1],
        json={"channel_id": wa_channel["id"], "wa_id": "12025550123"},
    )
    assert response.status_code == 201
    assert response.json()["user_id"] == tenant[0]["user"]["id"]
    data = payload()
    data["entry"][0]["id"] = "foreign-waba"
    assert signed_post(client, data).json()["messages"] == 0


def meta_settings():
    return Settings(
        _env_file=None,
        app_env="test",
        whatsapp_backend="real",
        whatsapp_access_token="synthetic-token",
        whatsapp_real_calls_enabled=True,
    )


def test_media_download_is_authenticated_and_bounded():
    content = b"synthetic-audio-content"
    calls = []

    def respond(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer synthetic-token"
        if request.url.host == "graph.facebook.com":
            assert request.url.params["phone_number_id"] == "123456789"
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/attachment",
                    "mime_type": "audio/ogg",
                    "file_size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                },
            )
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = MetaWhatsAppAdapter(meta_settings(), "123456789", client=client)
        assert adapter.download_audio("55555").content == content
    assert len(calls) == 2


@pytest.mark.parametrize(
    "url",
    [
        "http://lookaside.fbsbx.com/a",
        "https://evil.example/a",
        "https://127.0.0.1/a",
        "https://lookaside.fbsbx.com:8080/a",
    ],
)
def test_media_ssrf_rejected(url):
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                json={
                    "url": url,
                    "mime_type": "audio/ogg",
                    "file_size": 1,
                },
            )
        )
    ) as client:
        with pytest.raises(ProviderError, match="unsafe_media_url"):
            MetaWhatsAppAdapter(meta_settings(), "123456789", client=client).download_audio("555")


def test_official_send_text_audio_upload_and_correct_recipient():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/media"):
            assert b"messaging_product" in request.content
            return httpx.Response(200, json={"id": "555"})
        data = json.loads(request.content)
        assert data["to"] == "12025550123" and data["messaging_product"] == "whatsapp"
        assert data["biz_opaque_callback_data"] == "correlation-id"
        return httpx.Response(200, json={"messages": [{"id": "wamid.sent"}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = MetaWhatsAppAdapter(meta_settings(), "123456789", client=client)
        assert (
            adapter.send_text("12025550123", "Synthetic reply", "correlation-id").status
            == "accepted"
        )
        media_id = adapter.upload_audio(b"mock-ogg")
        assert (
            adapter.send_audio("12025550123", media_id, "correlation-id").message_id == "wamid.sent"
        )
    assert all("/v23.0/123456789/" in str(request.url) for request in requests)


@pytest.mark.parametrize(
    "status,retry,uncertain", [(429, True, False), (500, False, True), (401, False, False)]
)
def test_send_error_classification(status, retry, uncertain):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status))) as client:
        with pytest.raises(ProviderError) as raised:
            MetaWhatsAppAdapter(meta_settings(), "123456789", client=client).send_text(
                "12025550123", "Test"
            )
    assert raised.value.retryable == retry and raised.value.uncertain == uncertain
    assert "synthetic-token" not in str(raised.value)


def test_real_calls_require_explicit_opt_in():
    adapter = MetaWhatsAppAdapter(Settings(_env_file=None), "123456789")
    try:
        with pytest.raises(ProviderError, match="real_operations_disabled"):
            adapter.send_text("12025550123", "No network")
    finally:
        adapter.close()


def synthetic_wav():
    target = io.BytesIO()
    with wave.open(target, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * 1600)
    return target.getvalue()


def test_audio_preprocessing_limits_and_local_files(monkeypatch):
    commands = []

    def run(command, **kwargs):
        from pathlib import Path
        from types import SimpleNamespace

        commands.append(command)
        assert kwargs["timeout"] <= 30 and "shell" not in kwargs
        if command[0] == "ffprobe":
            return SimpleNamespace(
                stdout=b'{"format":{"duration":"1"},"streams":[{"codec_type":"audio"}]}'
            )
        Path(command[-1]).write_bytes(synthetic_wav())
        return SimpleNamespace(stdout=b"")

    monkeypatch.setattr("whatsapp_assistant.services.audio.subprocess.run", run)
    assert preprocess_audio(b"synthetic-input", Settings(_env_file=None)).startswith(b"RIFF")
    assert all("-protocol_whitelist" in command for command in commands)
    with pytest.raises(ProviderError, match="media_size_limit"):
        preprocess_audio(b"", Settings(_env_file=None))
