import hashlib
import io
import wave
from decimal import Decimal

from sqlalchemy import select

from whatsapp_assistant.adapters.speech import stt_provider
from whatsapp_assistant.db.speech import SpeechTranscript
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.services.common import atomic, lock_business
from whatsapp_assistant.services.usage import guarded_call


def audio_seconds(audio):
    with wave.open(io.BytesIO(audio), "rb") as stream:
        return Decimal(stream.getnframes()) / Decimal(stream.getframerate())


def transcribe_voice(
    factory, business_id, inbound_id, audio, settings, *, provider_factory=stt_provider
):
    with factory() as session:
        cached = session.scalar(
            select(SpeechTranscript).where(
                SpeechTranscript.business_id == business_id,
                SpeechTranscript.inbound_id == inbound_id,
            )
        )
        if cached:
            return Transcription.model_validate(cached.result)
    provider = provider_factory(settings)
    try:
        # For test-only injected decoders, fall back to the configured upper bound.
        try:
            seconds = audio_seconds(audio)
        except (wave.Error, EOFError):
            seconds = Decimal(settings.audio_max_seconds)
        cost = settings.stt_reserve_usd_per_minute * seconds / Decimal(60)
        data = guarded_call(
            factory,
            business_id,
            settings,
            f"stt:{inbound_id}",
            "stt",
            provider.provider,
            provider.model,
            cost,
            {"audio_sha256": hashlib.sha256(audio).hexdigest()},
            lambda: provider.transcribe(audio).model_dump(mode="json"),
        )
        result = Transcription.model_validate(data)
    finally:
        provider.close()
    with factory() as session, atomic(session):
        lock_business(session, business_id)
        cached = session.scalar(
            select(SpeechTranscript).where(
                SpeechTranscript.business_id == business_id,
                SpeechTranscript.inbound_id == inbound_id,
            )
        )
        if not cached:
            session.add(
                SpeechTranscript(
                    business_id=business_id,
                    inbound_id=inbound_id,
                    original_text=result.text,
                    result=result.model_dump(mode="json"),
                )
            )
    return result
