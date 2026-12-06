from uuid import uuid4

from whatsapp_assistant.adapters.contracts import DeliveryReceipt


class MockAIAdapter:
    """Deterministic canned responses, with no language detection or external requests."""

    def reply(self, text: str, language: str) -> str:
        return {
            "en": "Thank you for your message. Our team will help you shortly.",
            "ur": "آپ کے پیغام کا شکریہ۔ ہماری ٹیم جلد آپ کی مدد کرے گی۔",
            "ar": "شكراً لرسالتك. سيساعدك فريقنا قريباً.",
        }[language]


class MockWhatsAppAdapter:
    def send_text(self, recipient: str, text: str) -> DeliveryReceipt:
        # Simulate delivery without contacting Meta or logging personal message content.
        return DeliveryReceipt(message_id=f"mock-{uuid4()}", status="mock_sent")
