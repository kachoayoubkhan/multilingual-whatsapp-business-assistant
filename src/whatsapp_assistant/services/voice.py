import base64
from decimal import Decimal

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.voice import tts_provider
from whatsapp_assistant.db.jobs import WhatsAppOutbound
from whatsapp_assistant.services.audio import preprocess_audio
from whatsapp_assistant.services.common import atomic, lock_business, owned
from whatsapp_assistant.services.outbox import now_utc, utc
from whatsapp_assistant.services.usage import guarded_call


def prepare_voice(factory, record, settings, *, provider_factory=tts_provider):
    disclosure = {
        "ur": "یہ مصنوعی آواز ہے۔ ",
        "hi": "यह कृत्रिम आवाज़ है। ",
        "en": "This is an AI-generated voice. ",
    }.get(record.reply_language, "")
    spoken_text = disclosure + (record.text or "")
    if not record.text or len(spoken_text) > settings.tts_max_chars:
        raise ProviderError("tts_text_limit")
    provider = provider_factory(settings)
    try:
        result = guarded_call(
            factory,
            record.business_id,
            settings,
            f"tts:{record.id}",
            "tts",
            provider.provider,
            provider.model,
            settings.tts_reserve_usd_per_1000_chars * Decimal(len(spoken_text)) / Decimal(1000),
            {"text": spoken_text, "language": record.reply_language},
            lambda: {
                "audio_base64": base64.b64encode(
                    provider.synthesize(spoken_text, record.reply_language)
                ).decode()
            },
        )
        audio = base64.b64decode(result["audio_base64"], validate=True)
        return preprocess_audio(audio, settings, outbound=True)
    finally:
        provider.close()


def save_voice_result(factory, business_id, record_id, token, *, audio=None, error=None):
    with factory() as session, atomic(session):
        lock_business(session, business_id)
        record = owned(session, WhatsAppOutbound, business_id, record_id)
        if (
            record.claim_token != token
            or record.state != "running"
            or utc(record.lease_until) <= now_utc()
        ):
            raise ProviderError("stale_voice_claim")
        record.speech_status = "synthesized" if audio is not None else "fallback"
        record.speech_error_code = error
        if audio is not None:
            record.audio, record.kind = audio, "audio"
