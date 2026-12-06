import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_jobs import business_id, incoming
from test_whatsapp import synthetic_wav

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.speech import ElevenLabsSTT, MockSpeechToTextProvider, OpenAISTT
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.speech import ProviderUsage, SpeechTranscript
from whatsapp_assistant.db.whatsapp import WhatsAppInbound
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.services.evaluation import transcript_metrics
from whatsapp_assistant.services.processing import process_inbound
from whatsapp_assistant.services.transcription import transcribe_voice
from whatsapp_assistant.services.usage import guarded_call

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures/speech_evaluation.json").read_text(encoding="utf-8")
)


def test_scribe_v3_batch_contract_and_original_metadata():
    def respond(request):
        assert request.url == "https://api.elevenlabs.io/v1/speech-to-text"
        assert request.headers["xi-api-key"] == "synthetic-eleven-key"
        assert b"scribe_v3" in request.content and b"voice.wav" in request.content
        return httpx.Response(
            200,
            json={
                "text": FIXTURES["cases"][0]["reference"],
                "language_code": "urd",
                "language_probability": 0.98,
                "words": [],
            },
        )

    settings = Settings(
        _env_file=None,
        app_env="test",
        paid_apis_enabled=True,
        elevenlabs_api_key="synthetic-eleven-key",
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        result = ElevenLabsSTT(settings, client=transport).transcribe(synthetic_wav())
    assert result.language == "ur" and result.reported_language == "urd"
    assert result.language_probability == 0.98 and not result.language_accuracy_verified
    assert not result.needs_clarification()


def test_openai_transcription_detected_language_without_inventing_confidence():
    def respond(request):
        assert request.url.path == "/v1/audio/transcriptions"
        assert b"gpt-transcribe" in request.content
        return httpx.Response(
            200, json={"text": "آج چینی فروخت کی ہے", "languages": [{"code": "ur"}]}
        )

    settings = Settings(
        _env_file=None, app_env="test", paid_apis_enabled=True, openai_api_key="synthetic-key"
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        result = OpenAISTT(settings, client=transport).transcribe(synthetic_wav())
    assert result.language == "ur" and result.language_probability is None
    assert result.needs_clarification()


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda case: case["id"])
def test_language_and_uncertainty_contracts(case):
    result = Transcription(
        text=case["reference"],
        provider="mock",
        model="synthetic-fixture",
        reported_language=case["language"],
        language=case["language"],
        language_probability=0.99,
        issues=case.get("issues", []),
    )
    assert result.needs_clarification() != case["enabled_initially"]
    assert not result.language_accuracy_verified and not case["audio_verified"]


def test_low_confidence_and_offline_evaluation():
    result = Transcription(
        text="cheeni", language="ur", language_probability=0.3, provider="mock", model="fixture"
    )
    assert result.needs_clarification()
    assert transcript_metrics("a b", "a c")["wer"] == 0.5
    assert transcript_metrics("چینی", "چینی")["cer"] == 0


def test_provider_keys_do_not_enable_paid_requests():
    settings = Settings(
        _env_file=None, elevenlabs_api_key="synthetic-key", openai_api_key="synthetic-key"
    )
    for provider in (ElevenLabsSTT(settings), OpenAISTT(settings)):
        try:
            with pytest.raises(ProviderError, match="paid_apis_disabled"):
                provider.transcribe(synthetic_wav())
        finally:
            provider.close()


def test_transcription_persisted_and_cached_on_worker_reexecution(
    client, tenant, wa_channel, monkeypatch
):
    incoming(client, kind="audio")
    monkeypatch.setattr(
        "whatsapp_assistant.services.processing.preprocess_audio", lambda content, _: content
    )
    calls = []
    result = Transcription(
        text=FIXTURES["cases"][0]["reference"],
        language="ur",
        reported_language="urd",
        language_probability=0.98,
        provider="mock",
        model="fixture",
    )

    class Provider(MockSpeechToTextProvider):
        def transcribe(self, audio):
            calls.append("stt")
            return result

    factory = client.app.state.session_factory
    assert (
        process_inbound(
            factory,
            business_id(tenant),
            client.app.state.settings,
            speech_factory=lambda _: Provider(),
        )
        == "succeeded"
    )
    with factory() as session:
        record = session.scalar(select(SpeechTranscript))
        inbound = session.scalar(select(WhatsAppInbound))
        assert record.original_text == result.text and record.result["reported_language"] == "urd"
    assert (
        transcribe_voice(
            factory,
            business_id(tenant),
            inbound.id,
            synthetic_wav(),
            client.app.state.settings,
            provider_factory=lambda _: Provider(),
        )
        == result
    )
    assert calls == ["stt"]


def test_durable_paid_budget_and_uncertain_request_never_repeated(client, tenant):
    factory = client.app.state.session_factory
    settings = client.app.state.settings.model_copy(
        update={
            "paid_apis_enabled": True,
            "paid_daily_call_limit": 1,
            "paid_daily_budget_usd": Decimal("0.10"),
        }
    )
    calls = []

    def invoke():
        calls.append(1)
        return {"text": "synthetic"}

    for _ in range(2):
        assert guarded_call(
            factory,
            business_id(tenant),
            settings,
            "stt:test",
            "stt",
            "openai",
            "test",
            Decimal("0.05"),
            {},
            invoke,
        ) == {"text": "synthetic"}
    assert calls == [1]
    with pytest.raises(ProviderError, match="daily_usage_limit"):
        guarded_call(
            factory,
            business_id(tenant),
            settings,
            "stt:other",
            "stt",
            "openai",
            "test",
            Decimal("0.05"),
            {},
            invoke,
        )
    with factory() as session:
        record = session.scalar(select(ProviderUsage))
        record.state = "reserved"
        session.commit()
    with pytest.raises(ProviderError, match="paid_request_needs_review"):
        guarded_call(
            factory,
            business_id(tenant),
            settings,
            "stt:test",
            "stt",
            "openai",
            "test",
            Decimal("0.05"),
            {},
            invoke,
        )
    assert calls == [1]
