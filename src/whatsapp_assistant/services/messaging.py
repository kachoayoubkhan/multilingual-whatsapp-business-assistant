from sqlalchemy.orm import Session

from whatsapp_assistant.adapters.contracts import AIAdapter, WhatsAppAdapter
from whatsapp_assistant.db.models import Message
from whatsapp_assistant.schemas.messages import MessageRequest


class MessagingService:
    def __init__(self, ai: AIAdapter, whatsapp: WhatsAppAdapter):
        self.ai = ai
        self.whatsapp = whatsapp

    def handle(self, payload: MessageRequest, session: Session) -> Message:
        reply = self.ai.reply(payload.text, payload.language)
        receipt = self.whatsapp.send_text(payload.recipient, reply)
        message = Message(
            recipient=payload.recipient,
            language=payload.language,
            incoming_text=payload.text,
            reply_text=reply,
            delivery_status=receipt.status,
            provider_message_id=receipt.message_id,
        )
        try:
            session.add(message)
            session.commit()
            session.refresh(message)
        except Exception:
            session.rollback()
            raise
        return message
