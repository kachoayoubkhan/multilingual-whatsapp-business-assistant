from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class DeliveryReceipt:
    message_id: str
    status: str


class AIAdapter(Protocol):
    def reply(self, text: str, language: str) -> str: ...


class WhatsAppAdapter(Protocol):
    def send_text(self, recipient: str, text: str) -> DeliveryReceipt: ...
