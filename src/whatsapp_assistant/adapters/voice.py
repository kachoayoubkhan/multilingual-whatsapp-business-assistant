import io
import wave

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.paid_http import PaidHTTP
from whatsapp_assistant.schemas.voice import TextToSpeechProvider


class MockTextToSpeechProvider:
    """Synthetic silence for transport tests, never represented as intelligible speech."""

    provider, model = "mock", "synthetic-wav-v1"

    def synthesize(self, text, language):
        if language not in {"ur", "hi", "en"}:
            raise ProviderError("tts_language_unverified")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(b"\x00\x00" * 1600)
        return buffer.getvalue()

    def close(self):
        pass


class ElevenLabsTTS(PaidHTTP):
    provider = "elevenlabs"

    def __init__(self, settings, *, client=None):
        super().__init__(settings, self.provider, client=client)
        self.model = settings.elevenlabs_tts_model

    def synthesize(self, text, language):
        supported = {"eleven_v3": {"ur", "hi", "en"}, "eleven_multilingual_v2": {"hi", "en"}}
        if language not in supported.get(self.model, set()):
            raise ProviderError("tts_language_unverified")
        if not self.settings.elevenlabs_voice_id:
            raise ProviderError("elevenlabs_voice_missing")
        payload = {"text": text, "model_id": self.model}
        if self.model != "eleven_multilingual_v2":
            payload["language_code"] = language
        return self.request(
            f"/text-to-speech/{self.settings.elevenlabs_voice_id}",
            binary=True,
            params={"output_format": "mp3_22050_32"},
            json=payload,
        )


class OpenAITTS(PaidHTTP):
    provider = "openai"

    def __init__(self, settings, *, client=None):
        super().__init__(settings, self.provider, client=client)
        self.model = settings.openai_tts_model

    def synthesize(self, text, language):
        if language not in {"ur", "hi", "en"}:
            raise ProviderError("tts_language_unverified")
        payload = {
            "model": self.model,
            "voice": self.settings.openai_tts_voice,
            "input": text,
            "response_format": "wav",
        }
        if self.model not in {"tts-1", "tts-1-hd"}:
            payload["instructions"] = {
                "ur": "Speak in Urdu.",
                "hi": "Speak in Hindi.",
                "en": "Speak in English.",
            }[language]
        return self.request("/audio/speech", binary=True, json=payload)


def tts_provider(settings) -> TextToSpeechProvider:
    return {
        "mock": MockTextToSpeechProvider,
        "elevenlabs": lambda: ElevenLabsTTS(settings),
        "openai": lambda: OpenAITTS(settings),
    }[settings.tts_provider]()
