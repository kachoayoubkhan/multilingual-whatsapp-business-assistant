from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from whatsapp_assistant.api.dependencies import get_messaging_service, get_session
from whatsapp_assistant.schemas.messages import MessageRequest, MessageResponse
from whatsapp_assistant.services.messaging import MessagingService

router = APIRouter(prefix="/api/v1/messages", tags=["mock messages"])


@router.post("", response_model=MessageResponse, status_code=201)
def create_message(
    payload: MessageRequest,
    session: Annotated[Session, Depends(get_session)],
    service: Annotated[MessagingService, Depends(get_messaging_service)],
) -> MessageResponse:
    return MessageResponse.model_validate(service.handle(payload, session))
