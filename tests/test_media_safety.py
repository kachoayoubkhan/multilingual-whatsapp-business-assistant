import base64
import subprocess
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from test_whatsapp import meta_settings

from whatsapp_assistant.adapters.meta import MetaWhatsAppAdapter, ProviderError
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.schemas.jobs import OutboundInput
from whatsapp_assistant.services.audio import preprocess_audio


@pytest.mark.parametrize(
    "details,code",
    [
        (
            {"format": {"duration": "9999"}, "streams": [{"codec_type": "audio"}]},
            "audio_duration_limit",
        ),
        (
            {"format": {"duration": "NaN"}, "streams": [{"codec_type": "audio"}]},
            "audio_duration_limit",
        ),
        (
            {"format": {"duration": "1"}, "streams": [{"codec_type": "video"}]},
            "invalid_audio_stream",
        ),
    ],
)
def test_decoder_rejects_duration_and_video(monkeypatch, details, code):
    import json

    monkeypatch.setattr(
        "whatsapp_assistant.services.audio.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(details).encode()),
    )
    with pytest.raises(ProviderError, match=code):
        preprocess_audio(b"mock-input", Settings(_env_file=None))


def test_decoder_timeout_is_sanitized(monkeypatch):
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("sensitive-file-name", 10)

    monkeypatch.setattr("whatsapp_assistant.services.audio.subprocess.run", timed_out)
    with pytest.raises(ProviderError, match="audio_preprocessing_failed"):
        preprocess_audio(b"mock-input", Settings(_env_file=None))


@pytest.mark.parametrize(
    "data,content,code",
    [
        ({"mime_type": "text/html", "file_size": 3}, b"abc", "unsupported_audio_type"),
        ({"mime_type": "audio/ogg", "file_size": 16 * 1024 * 1024 + 1}, b"", "media_size_limit"),
        ({"mime_type": "audio/ogg", "file_size": 2}, b"abc", "media_length_mismatch"),
        (
            {"mime_type": "audio/ogg", "file_size": 3, "sha256": "0" * 64},
            b"abc",
            "media_digest_mismatch",
        ),
    ],
)
def test_download_metadata_and_content_guards(data, content, code):
    def respond(request):
        if request.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/a", **data})
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError, match=code):
            MetaWhatsAppAdapter(meta_settings(), "123", client=client).download_audio("456")


@pytest.mark.parametrize(
    "error,retryable,uncertain",
    [
        (httpx.ConnectTimeout("private host"), True, False),
        (httpx.ReadTimeout("private host"), False, True),
    ],
)
def test_send_transport_failures_are_classified(error, retryable, uncertain):
    def respond(request):
        raise error

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError) as raised:
            MetaWhatsAppAdapter(meta_settings(), "123", client=client).send_text(
                "12025550123", "Test"
            )
        assert raised.value.retryable == retryable and raised.value.uncertain == uncertain
        assert "private" not in str(raised.value)


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "audio"},
        {"kind": "audio", "audio_base64": "not-base64"},
        {"kind": "audio", "audio_base64": ""},
        {"kind": "text"},
        {"kind": "text", "text": "test", "audio_base64": "YWJj"},
    ],
)
def test_outbound_content_validation(fields):
    from uuid import uuid4

    with pytest.raises(ValidationError):
        OutboundInput(channel_id=uuid4(), recipient="12025550123", **fields)


def test_base64_audio_input_and_case_insensitive_modes():
    from uuid import uuid4

    payload = OutboundInput(
        channel_id=uuid4(),
        recipient="12025550123",
        kind="audio",
        audio_base64=base64.b64encode(b"synthetic").decode(),
    )
    assert payload.kind == "audio"
    assert Settings(_env_file=None, whatsapp_backend="MOCK").whatsapp_backend == "mock"
    assert Settings(_env_file=None, whatsapp_backend="REAL").whatsapp_backend == "real"
