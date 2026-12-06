import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

LANGUAGE_CODES = {
    "urd": "ur",
    "urdu": "ur",
    "hin": "hi",
    "hindi": "hi",
    "eng": "en",
    "english": "en",
    "pus": "ps",
    "pan": "pa",
    "snd": "sd",
    "skr": "skr",
    "bal": "bal",
    "pnb": "pa",
    "saraiki": "skr",
    "balochi": "bal",
}


def language_code(value):
    if not isinstance(value, str):
        return None
    lowered = value.strip().lower()
    return LANGUAGE_CODES.get(lowered, lowered if re.fullmatch(r"[a-z]{2,3}", lowered) else None)


class Transcription(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    text: str = Field(max_length=12000)
    provider: Literal["mock", "elevenlabs", "openai"]
    model: str = Field(max_length=128)
    reported_language: str | None = Field(default=None, max_length=64)
    language: str | None = Field(default=None, max_length=8)
    language_probability: float | None = Field(default=None, ge=0, le=1)
    detected_languages: list[str] = Field(default_factory=list, max_length=16)
    issues: list[str] = Field(default_factory=list, max_length=16)
    language_accuracy_verified: Literal[False] = False
    transcript_scripts: list[Literal["Arabic", "Devanagari", "Latin"]] = Field(default_factory=list)

    @model_validator(mode="after")
    def script_metadata(self):
        # Unicode blocks describe writing systems, not the spoken language.
        self.transcript_scripts = [
            name
            for name, pattern in {
                "Arabic": r"[\u0600-\u06ff]",
                "Devanagari": r"[\u0900-\u097f]",
                "Latin": r"[A-Za-z]",
            }.items()
            if re.search(pattern, self.text)
        ]
        return self

    def needs_clarification(self, threshold=0.8, *, allow_code_switching=False):
        supported_mix = (
            allow_code_switching
            and len(set(self.detected_languages)) > 1
            and set(self.detected_languages) <= {"ur", "hi", "en"}
        )
        return (
            not self.text.strip()
            or self.language not in {"ur", "hi"}
            or self.language_probability is None
            or self.language_probability < threshold
            or bool(set(self.issues) - ({"mixed_language"} if supported_mix else set()))
        )


class SpeechToTextProvider(Protocol):
    provider: str
    model: str

    def transcribe(self, audio: bytes) -> Transcription: ...
    def close(self) -> None: ...
