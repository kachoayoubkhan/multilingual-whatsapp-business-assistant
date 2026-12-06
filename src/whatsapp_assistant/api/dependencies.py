from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from whatsapp_assistant.adapters.mock import MockAIAdapter, MockWhatsAppAdapter
from whatsapp_assistant.services.messaging import MessagingService


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_messaging_service() -> MessagingService:
    return MessagingService(MockAIAdapter(), MockWhatsAppAdapter())
