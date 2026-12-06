import io
import wave

from sqlalchemy import select

from whatsapp_assistant.adapters.contracts import DeliveryReceipt
from whatsapp_assistant.adapters.meta import AudioMedia, MetaWhatsAppAdapter, ProviderError
from whatsapp_assistant.adapters.speech import stt_provider
from whatsapp_assistant.adapters.understanding import understanding_provider
from whatsapp_assistant.adapters.voice import tts_provider
from whatsapp_assistant.core.logging import log_event, log_webhook
from whatsapp_assistant.db.jobs import ProcessingJob, WhatsAppOutbound
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppInbound, WhatsAppStatus
from whatsapp_assistant.services.audio import preprocess_audio
from whatsapp_assistant.services.common import atomic, lock_business, owned
from whatsapp_assistant.services.confirmations import handle_confirmation
from whatsapp_assistant.services.conversations import (
    handle_business_message,
    linked_owner,
    prepare_understanding,
)
from whatsapp_assistant.services.outbox import (
    add_outbound,
    claim,
    fail_claim,
    now_utc,
    update_delivery,
    utc,
)
from whatsapp_assistant.services.transcription import transcribe_voice
from whatsapp_assistant.services.voice import prepare_voice, save_voice_result


class MockCloudAdapter:
    def close(self):
        pass

    def download_audio(self, media_id):
        target = io.BytesIO()
        with wave.open(target, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(b"\x00\x00" * 1600)
        return AudioMedia(target.getvalue(), "audio/ogg")

    def upload_audio(self, content, mime_type="audio/ogg"):
        return "123456789"

    def send_text(self, recipient, text, callback_id=None):
        return DeliveryReceipt(f"mock-{callback_id}", "accepted")

    def send_audio(self, recipient, media_id, callback_id=None):
        return DeliveryReceipt(f"mock-{callback_id}", "accepted")


def adapter_for(settings, channel):
    return (
        MetaWhatsAppAdapter(settings, channel.phone_number_id)
        if (channel.integration_mode == "real")
        else MockCloudAdapter()
    )


def process_inbound(
    session_factory,
    business_id,
    settings,
    *,
    adapter_factory=adapter_for,
    speech_factory=stt_provider,
    extraction_factory=understanding_provider,
):
    with session_factory() as session:
        ticket = claim(session, ProcessingJob, business_id)
    if ticket is None:
        return "idle"
    record_id, token = ticket
    log_webhook("worker_started", trace=record_id.hex)
    try:
        with session_factory() as session:
            job = owned(session, ProcessingJob, business_id, record_id)
            inbound = owned(session, WhatsAppInbound, business_id, job.inbound_id)
            channel = owned(session, WhatsAppChannel, business_id, inbound.channel_id, active=True)
            log_webhook(
                "sender",
                trace=record_id.hex,
                code="owner_linked" if linked_owner(session, inbound) else "owner_unlinked",
            )
            audio = None
            transcription = None
            if inbound.kind == "audio":
                adapter = adapter_factory(settings, channel)
                try:
                    media = adapter.download_audio(inbound.media_id)
                    audio = preprocess_audio(media.content, settings)
                finally:
                    adapter.close()
                try:
                    if settings.stt_provider != "mock" and linked_owner(session, inbound) is None:
                        raise ProviderError("unlinked_sender_cannot_use_paid_stt")
                    transcription = transcribe_voice(
                        session_factory,
                        business_id,
                        inbound.id,
                        audio,
                        settings,
                        provider_factory=speech_factory,
                    )
                except ProviderError:
                    # Paid errors never cause automatic spending retries or financial actions.
                    transcription = None
        prepared = prepare_understanding(
            session_factory,
            business_id,
            job.inbound_id,
            settings,
            transcription,
            provider_factory=extraction_factory,
        )
        with session_factory() as session:
            with atomic(session):
                lock_business(session, business_id)
                job = owned(session, ProcessingJob, business_id, record_id)
                if (
                    job.claim_token != token
                    or job.state != "running"
                    or utc(job.lease_until) <= now_utc()
                ):
                    return "stale"
                inbound = owned(session, WhatsAppInbound, business_id, job.inbound_id)
                channel = owned(
                    session, WhatsAppChannel, business_id, inbound.channel_id, active=True
                )
                session.info["managed_worker_transaction"] = True
                try:
                    reply = (
                        handle_confirmation(session, inbound) if inbound.kind != "audio" else None
                    )
                    reply, reply_language = handle_business_message(
                        session, inbound, prepared, reply
                    )
                    if audio is not None:
                        inbound.processed_audio = audio
                    add_outbound(
                        session,
                        channel,
                        inbound.sender,
                        reply,
                        f"inbound:{inbound.id}",
                        inbound_id=inbound.id,
                        voice_requested=settings.voice_replies_enabled
                        and linked_owner(session, inbound) is not None,
                        reply_language=reply_language,
                    )
                    job.state = "succeeded"
                    job.lease_until = job.claim_token = None
                    job.last_error_code = None
                    session.flush()
                finally:
                    session.info.pop("managed_worker_transaction", None)
        log_event("work_succeeded", business_id=business_id, resource_id=record_id)
        return "succeeded"
    except Exception as error:
        with session_factory() as session:
            return fail_claim(session, ProcessingJob, business_id, record_id, token, error)


def process_outbound(
    session_factory,
    business_id,
    settings,
    *,
    adapter_factory=adapter_for,
    voice_factory=tts_provider,
):
    with session_factory() as session:
        ticket = claim(session, WhatsAppOutbound, business_id, outbound=True)
    if ticket is None:
        return "idle"
    record_id, token = ticket
    sending = False
    try:
        with session_factory() as session:
            record = owned(session, WhatsAppOutbound, business_id, record_id)
            channel = owned(session, WhatsAppChannel, business_id, record.channel_id, active=True)
            if record.integration_mode != channel.integration_mode:
                raise ProviderError("channel_mode_changed")
            generated = None
            if (
                record.voice_requested
                and (record.kind == "text" or record.audio is None)
                and record.speech_status != "fallback"
            ):
                try:
                    generated = prepare_voice(
                        session_factory, record, settings, provider_factory=voice_factory
                    )
                except Exception as error:
                    code = (
                        error.code if isinstance(error, ProviderError) else "voice_synthesis_failed"
                    )
                    save_voice_result(session_factory, business_id, record.id, token, error=code)
                else:
                    save_voice_result(
                        session_factory, business_id, record.id, token, audio=generated
                    )
            adapter = adapter_factory(settings, channel)
            try:
                if record.kind == "audio" or generated is not None:
                    normalized = generated or (
                        record.audio
                        if record.speech_status == "synthesized"
                        else preprocess_audio(record.audio, settings, outbound=True)
                    )
                    media_id = adapter.upload_audio(normalized)
                    sending = True
                    receipt = adapter.send_audio(record.recipient, media_id, str(record.id))
                else:
                    sending = True
                    receipt = adapter.send_text(record.recipient, record.text, str(record.id))
            finally:
                adapter.close()
        with session_factory() as session:
            with atomic(session):
                lock_business(session, business_id)
                record = owned(session, WhatsAppOutbound, business_id, record_id)
                if record.claim_token != token:
                    return "stale"
                record.provider_message_id = receipt.message_id
                record.state = "accepted"
                record.lease_until = record.claim_token = None
                record.last_error_code = None
                record.audio = None
                session.flush()
                events = session.scalars(
                    select(WhatsAppStatus).where(
                        WhatsAppStatus.channel_id == record.channel_id,
                        WhatsAppStatus.provider_message_id == receipt.message_id,
                    )
                ).all()
                for event in events:
                    update_delivery(session, event)
        log_event("outbound_accepted", business_id=business_id, resource_id=record_id)
        return "accepted"
    except Exception as error:
        if sending and not isinstance(error, ProviderError):
            error = ProviderError("send_outcome_unknown", uncertain=True)
        with session_factory() as session:
            return fail_claim(session, WhatsAppOutbound, business_id, record_id, token, error)
