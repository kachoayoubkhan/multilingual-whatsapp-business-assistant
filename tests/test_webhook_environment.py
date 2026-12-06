import importlib.util
from pathlib import Path

import httpx
from pydantic import SecretStr

from whatsapp_assistant.core.config import Settings


def test_environment_verifier_uses_only_empty_batches_and_redacted_results():
    spec = importlib.util.spec_from_file_location(
        "webhook_verification", Path(__file__).parents[1] / "scripts/verify_webhook_environment.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    settings = Settings(
        _env_file=None,
        whatsapp_verify_token=SecretStr("private-test-token"),
        meta_app_secret=SecretStr("private-test-secret"),
    )

    def respond(request):
        if request.method == "GET":
            valid = (
                request.url.params.get("hub.mode") == "subscribe"
                and request.url.params.get("hub.verify_token") == "private-test-token"
            )
            return (
                httpx.Response(200, text=request.url.params["hub.challenge"])
                if valid
                else httpx.Response(403)
            )
        assert request.content.strip() == b'{"object":"whatsapp_business_account","entry":[]}'
        valid = request.headers.get("x-hub-signature-256") and not request.content.endswith(b" ")
        return httpx.Response(200, json={"messages": 0}) if valid else httpx.Response(403)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = module.verify(client, "http://127.0.0.1:58038", settings)
    assert result["passed"] and result["empty_batch_no_messages"]
    assert "private-test" not in str(result)


def test_compose_explicit_webhook_mapping_is_shared_not_baked_into_image():
    root = Path(__file__).parents[1]
    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    assert "WHATSAPP_VERIFY_TOKEN: ${WHATSAPP_VERIFY_TOKEN:-}" in compose
    assert "META_APP_SECRET: ${META_APP_SECRET:-}" in compose
    assert compose.count("<<: *runtime") == 3
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY .env" not in dockerfile
    assert "META_APP_SECRET=" not in dockerfile
