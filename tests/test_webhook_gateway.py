import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from whatsapp_assistant.adapters.meta import MetaWhatsAppAdapter, ProviderError
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.webhook_gateway import BODY_LIMIT, WEBHOOK_PATH, create_gateway


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/businesses",
        "/api/v1/whatsapp/channels",
        "/api/v1/assistant/usage",
        WEBHOOK_PATH + "/",
        "/api/v1/whatsapp/%77ebhook",
        "/api/v1/whatsapp/webhook%2f..%2fchannels",
    ],
)
def test_public_gateway_denies_every_other_route(path):
    calls = []

    def forbidden(request):
        calls.append(request)
        return httpx.Response(500)

    with TestClient(create_gateway(transport=httpx.MockTransport(forbidden))) as client:
        assert client.get(path).status_code == 404
    assert not calls


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
def test_gateway_rejects_other_methods(method):
    with TestClient(
        create_gateway(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    ) as client:
        assert client.request(method, WEBHOOK_PATH).status_code == 405


def test_gateway_forwards_original_body_and_signature_not_privileged_headers():
    body = b'{ "object" : "whatsapp_business_account", "entry": [] }'
    signature = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()

    def respond(request):
        assert request.url == "http://127.0.0.1:58038" + WEBHOOK_PATH
        assert request.content == body
        assert request.headers["x-hub-signature-256"] == signature
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers and "x-forwarded-host" not in request.headers
        return httpx.Response(200, json={"status": "accepted"}, headers={"set-cookie": "discard"})

    with TestClient(create_gateway(transport=httpx.MockTransport(respond))) as client:
        response = client.post(
            WEBHOOK_PATH,
            content=body,
            headers={
                "X-Hub-Signature-256": signature,
                "Authorization": "synthetic-private-token",
                "Cookie": "private",
                "X-Forwarded-Host": "private-target",
            },
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers


def test_gateway_real_backend_challenge_signature_and_oversize(client):
    client.app.state.settings.whatsapp_verify_token = SecretStr("synthetic-verification")
    client.app.state.settings.meta_app_secret = SecretStr("synthetic-secret")

    def backend(request):
        response = client.request(
            request.method,
            request.url.raw_path.decode(),
            content=request.content,
            headers={k: v for k, v in request.headers.items() if k != "host"},
        )
        return httpx.Response(
            response.status_code,
            content=response.content,
            headers={"content-type": response.headers.get("content-type", "application/json")},
        )

    with TestClient(create_gateway(transport=httpx.MockTransport(backend))) as public:
        query = {
            "hub.mode": "subscribe",
            "hub.verify_token": "synthetic-verification",
            "hub.challenge": "123456",
        }
        result = public.get(WEBHOOK_PATH, params=query)
        assert result.status_code == 200 and result.text == "123456"
        query["hub.verify_token"] = "wrong"
        assert public.get(WEBHOOK_PATH, params=query).status_code == 403
        raw = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode()
        assert public.post(WEBHOOK_PATH, content=raw).status_code == 403
        signature = "sha256=" + hmac.new(b"synthetic-secret", raw, hashlib.sha256).hexdigest()
        assert (
            public.post(
                WEBHOOK_PATH, content=raw, headers={"X-Hub-Signature-256": signature}
            ).status_code
            == 200
        )
        assert (
            public.post(
                WEBHOOK_PATH, content=raw + b" ", headers={"X-Hub-Signature-256": signature}
            ).status_code
            == 403
        )
        assert public.post(WEBHOOK_PATH, content=b"x" * (BODY_LIMIT + 1)).status_code == 413


def test_gateway_failures_are_bounded_and_fail_closed():
    with TestClient(
        create_gateway(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(302, headers={"Location": "http://private"})
            )
        )
    ) as client:
        assert client.get(WEBHOOK_PATH).status_code == 502

    def unavailable(request):
        raise httpx.ConnectError("sensitive-upstream-detail")

    with TestClient(create_gateway(transport=httpx.MockTransport(unavailable))) as client:
        response = client.get(WEBHOOK_PATH)
        assert response.status_code == 503 and "sensitive" not in response.text


def test_meta_account_disabled_is_not_retryable_and_body_is_redacted():
    settings = Settings(_env_file=None, app_env="test")
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            400, json={"error": {"code": 131031, "message": "sensitive-provider-body"}}
        )
    )
    with httpx.Client(transport=transport) as client:
        adapter = MetaWhatsAppAdapter(settings, "123456", client=client)
        with pytest.raises(ProviderError) as caught:
            adapter.send_text("12025550123", "Synthetic fixture only")
    assert caught.value.code == "meta_account_disabled"
    assert not caught.value.retryable and not caught.value.uncertain
    assert "sensitive" not in str(caught.value)
