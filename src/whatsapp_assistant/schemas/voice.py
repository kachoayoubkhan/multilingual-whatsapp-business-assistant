from typing import Protocol


class TextToSpeechProvider(Protocol):
    provider: str
    model: str

    def synthesize(self, text: str, language: str) -> bytes: ...
    def close(self) -> None: ...
