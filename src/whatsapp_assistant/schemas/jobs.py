import base64
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from whatsapp_assistant.schemas.business import Input, Output
from whatsapp_assistant.schemas.whatsapp import WhatsAppNumber


class WorkOut(Output):
    id: UUID
    business_id: UUID
    sequence: int
    state: str
    attempts: int
    max_attempts: int
    manual_retries: int
    next_attempt_at: datetime
    lease_until: datetime | None
    last_error_code: str | None


class OutboundOut(WorkOut):
    channel_id: UUID
    kind: str
    integration_mode: str
    provider_message_id: str | None
    voice_requested: bool
    reply_language: str
    speech_status: str
    speech_error_code: str | None


class OutboundInput(Input):
    channel_id: UUID
    recipient: WhatsAppNumber
    kind: Literal["text", "audio"] = "text"
    text: str | None = Field(default=None, min_length=1, max_length=4096)
    audio_base64: str | None = Field(default=None, max_length=4 * 1024 * 1024)

    @model_validator(mode="after")
    def validate_content(self):
        if self.kind == "text":
            if not self.text or self.audio_base64:
                raise ValueError("Text messages require text only")
        elif self.text or not self.audio_base64:
            raise ValueError("Audio messages require audio_base64 only")
        else:
            try:
                if not base64.b64decode(self.audio_base64, validate=True):
                    raise ValueError("Empty audio")
            except ValueError:
                raise ValueError("Invalid base64 audio") from None
        return self


class WorkAction(Input):
    action: Literal["retry", "skip"]
    reason: str = Field(min_length=1, max_length=500)


class ConfirmationRequest(Input):
    channel_id: UUID
    document_id: UUID
