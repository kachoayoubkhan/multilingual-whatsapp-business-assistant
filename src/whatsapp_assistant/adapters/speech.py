import re

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.paid_http import PaidHTTP
from whatsapp_assistant.schemas.speech import SpeechToTextProvider, Transcription, language_code


def result_from_data(data, provider, model):
    text = data.get("text", "")
    if not isinstance(text, str):
        raise ProviderError("invalid_transcription_response")
    reported = data.get("language_code") or data.get("language")
    languages = [language_code(item.get("code")) for item in data.get("languages", [])]
    language = language_code(reported) or (languages[0] if len(languages) == 1 else None)
    probability = data.get("language_probability")
    issues = []
    if not text.strip() or re.search(r"\[(inaudible|unclear|noise)\]|\[ناقابل", text, re.I):
        issues.append("unclear_audio")
    if len(set(filter(None, languages))) > 1 or data.get("mixed_language") is True:
        issues.append("mixed_language")
    # Word log probabilities are evidence, never claimed to be calibrated accuracy.
    scores = [
        word.get("logprob")
        for word in data.get("words", [])
        if isinstance(word.get("logprob"), (int, float))
    ]
    if scores and sum(scores) / len(scores) < -1.0:
        issues.append("uncertain_words")
    if language not in {"ur", "hi"}:
        issues.append("language_evaluation_required")
    return Transcription(
        text=text,
        provider=provider,
        model=model,
        reported_language=reported,
        language=language,
        language_probability=probability,
        detected_languages=list(filter(None, languages)) or ([language] if language else []),
        issues=issues,
    )


class MockSpeechToTextProvider:
    provider, model = "mock", "offline-fixture"

    def __init__(self, result=None):
        self.result = result or Transcription(
            text="", provider="mock", model=self.model, issues=["mock_audio_has_no_transcript"]
        )

    def transcribe(self, audio):
        return self.result

    def close(self):
        pass


class ElevenLabsSTT(PaidHTTP):
    provider = "elevenlabs"

    def __init__(self, settings, *, client=None):
        super().__init__(settings, self.provider, client=client)
        self.model = settings.elevenlabs_stt_model

    def transcribe(self, audio):
        data = self.request(
            "/speech-to-text",
            data={
                "model_id": self.model,
                "diarize": "false",
                "tag_audio_events": "true",
                "numbers_format": "digits",
            },
            files={"file": ("voice.wav", audio, "audio/wav")},
        )
        return result_from_data(data, self.provider, self.model)


class OpenAISTT(PaidHTTP):
    provider = "openai"

    def __init__(self, settings, *, client=None):
        super().__init__(settings, self.provider, client=client)
        self.model = settings.openai_stt_model

    def transcribe(self, audio):
        data = self.request(
            "/audio/transcriptions",
            data={
                "model": self.model,
                "response_format": "verbose_json" if self.model == "whisper-1" else "json",
            },
            files={"file": ("voice.wav", audio, "audio/wav")},
        )
        return result_from_data(data, self.provider, self.model)


def stt_provider(settings) -> SpeechToTextProvider:
    return {
        "mock": MockSpeechToTextProvider,
        "elevenlabs": lambda: ElevenLabsSTT(settings),
        "openai": lambda: OpenAISTT(settings),
    }[settings.stt_provider]()
