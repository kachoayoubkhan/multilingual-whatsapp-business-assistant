import json

import httpx
import pytest
from sqlalchemy import select
from test_conversations import MANDATORY, run_message
from test_conversations import sugar_shop as _sugar_fixture  # noqa: F401
from test_jobs import business_id
from test_whatsapp import synthetic_wav

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.voice import ElevenLabsTTS, MockTextToSpeechProvider, OpenAITTS
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.jobs import WhatsAppOutbound
from whatsapp_assistant.services.processing import MockCloudAdapter, process_outbound


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
            indirect=True,
        )


def test_elevenlabs_urdu_tts_contract():
    def respond(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/text-to-speech/synthetic_voice"
        assert request.headers["xi-api-key"] == "synthetic-key"
        assert body["model_id"] == "eleven_v3" and body["language_code"] == "ur"
        return httpx.Response(200, content=b"synthetic-mp3")

    settings = Settings(
        _env_file=None,
        app_env="test",
        paid_apis_enabled=True,
        elevenlabs_api_key="synthetic-key",
        elevenlabs_voice_id="synthetic_voice",
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        assert (
            ElevenLabsTTS(settings, client=transport).synthesize("تصدیق ہو گئی", "ur")
            == b"synthetic-mp3"
        )


def test_openai_hindi_tts_contract():
    def respond(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/audio/speech"
        assert body["response_format"] == "wav" and body["instructions"] == "Speak in Hindi."
        return httpx.Response(200, content=synthetic_wav())

    settings = Settings(
        _env_file=None, app_env="test", paid_apis_enabled=True, openai_api_key="synthetic"
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        assert (
            OpenAITTS(settings, client=transport).synthesize("पुष्टि हो गई", "hi").startswith(b"RIFF")
        )


def test_tts_gates_language_model_and_live_opt_in():
    settings = Settings(
        _env_file=None,
        elevenlabs_voice_id="synthetic_voice",
        elevenlabs_tts_model="eleven_multilingual_v2",
        elevenlabs_api_key="synthetic-key",
    )
    provider = ElevenLabsTTS(settings)
    try:
        with pytest.raises(ProviderError, match="tts_language_unverified"):
            provider.synthesize("Urdu is not supported by this selected model", "ur")
        with pytest.raises(ProviderError, match="paid_apis_disabled"):
            provider.synthesize("हिन्दी", "hi")
    finally:
        provider.close()


def test_urdu_question_synthesized_and_sent_to_correct_whatsapp_recipient(
    client, tenant, sugar_shop, monkeypatch
):
    client.app.state.settings.voice_replies_enabled = True
    reply = run_message(client, tenant, MANDATORY)
    assert "نقد" in reply
    spoken = []

    class RecordingTTS(MockTextToSpeechProvider):
        def synthesize(self, text, language):
            spoken.append((text, language))
            return super().synthesize(text, language)

    monkeypatch.setattr(
        "whatsapp_assistant.services.voice.preprocess_audio",
        lambda *args, **kwargs: b"OggS-mock-opus",
    )
    sent = []

    class RecordingCloud(MockCloudAdapter):
        def upload_audio(self, content):
            assert content == b"OggS-mock-opus"
            return "123456789"

        def send_audio(self, recipient, media_id, callback_id=None):
            sent.append(recipient)
            return super().send_audio(recipient, media_id, callback_id)

    factory = client.app.state.session_factory
    assert (
        process_outbound(
            factory,
            business_id(tenant),
            client.app.state.settings,
            adapter_factory=lambda *_: RecordingCloud(),
            voice_factory=lambda _: RecordingTTS(),
        )
        == "accepted"
    )
    assert spoken[0][1] == "ur" and "نقد" in spoken[0][0] and "مصنوعی آواز" in spoken[0][0]
    assert sent == ["12025550123"]
    with factory() as session:
        row = session.scalar(select(WhatsAppOutbound))
        assert row.speech_status == "synthesized" and row.kind == "audio" and row.audio is None


@pytest.mark.parametrize("failure", ["provider", "conversion"])
def test_voice_failure_falls_back_to_original_text_without_retrying_paid_audio(
    client, tenant, sugar_shop, monkeypatch, failure
):
    client.app.state.settings.voice_replies_enabled = True
    expected = run_message(client, tenant, MANDATORY)

    class FailingTTS(MockTextToSpeechProvider):
        def synthesize(self, text, language):
            if failure == "provider":
                raise ProviderError("synthetic_tts_unavailable")
            return b"invalid-audio"

    if failure == "conversion":

        def invalid(*args, **kwargs):
            raise ProviderError("audio_preprocessing_failed")

        monkeypatch.setattr("whatsapp_assistant.services.voice.preprocess_audio", invalid)
    sent = []

    class TextCloud(MockCloudAdapter):
        def send_text(self, recipient, text, callback_id=None):
            sent.append((recipient, text))
            return super().send_text(recipient, text, callback_id)

    factory = client.app.state.session_factory
    assert (
        process_outbound(
            factory,
            business_id(tenant),
            client.app.state.settings,
            adapter_factory=lambda *_: TextCloud(),
            voice_factory=lambda _: FailingTTS(),
        )
        == "accepted"
    )
    assert sent == [("12025550123", expected)]
    with factory() as session:
        row = session.scalar(select(WhatsAppOutbound))
        assert row.speech_status == "fallback" and row.speech_error_code is not None


def test_text_only_default_does_not_invoke_tts(client, tenant, sugar_shop):
    run_message(client, tenant, MANDATORY)

    def forbidden(*args):
        raise AssertionError("TTS should not be selected")

    assert (
        process_outbound(
            client.app.state.session_factory,
            business_id(tenant),
            client.app.state.settings,
            voice_factory=forbidden,
        )
        == "accepted"
    )
