"""M9 developer experiment: explicit approval, local ledger, synthetic draft only.

This module never uses the configured business database, broker, or WhatsApp adapter.
Private artifacts are intentional evaluation data, never application log messages.
"""

import hashlib
import io
import json
import re
import shutil
import sqlite3
import wave
from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.speech import ElevenLabsSTT, OpenAISTT
from whatsapp_assistant.adapters.understanding import OpenAIUnderstanding
from whatsapp_assistant.adapters.voice import ElevenLabsTTS, OpenAITTS
from whatsapp_assistant.db import models as _models  # noqa: F401
from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.business import Business, Customer, Product, User
from whatsapp_assistant.db.conversations import ProductAlias
from whatsapp_assistant.db.finance import JournalEntry
from whatsapp_assistant.db.inventory import StockMovement
from whatsapp_assistant.schemas.finance import DocumentInput
from whatsapp_assistant.schemas.understanding import BusinessExtraction, Number
from whatsapp_assistant.services.audio import preprocess_audio
from whatsapp_assistant.services.common import DomainError
from whatsapp_assistant.services.conversations import normalize_alias, resolve_product
from whatsapp_assistant.services.evaluation import transcript_metrics
from whatsapp_assistant.services.finance import create_draft, money
from whatsapp_assistant.services.language_policy import canonical_unit, currency_evidence


class Reference(BaseModel):
    """Human reference is comparison data, never a correction to extracted facts."""

    model_config = ConfigDict(extra="forbid")
    operation: Literal["sale"] = "sale"
    product: str = Field(min_length=1, max_length=160)
    aliases: list[str] = Field(max_length=30)
    quantity: Number
    unit: str = Field(min_length=1, max_length=24)
    unit_price: Number
    currency: str = Field(default="PKR", pattern=r"^[A-Z]{3}$")
    language: Literal["ur"] = "ur"
    reference_text: str | None = Field(default=None, max_length=8000)


def save_json(path, data):
    # Atomic replacement prevents a partially written report being mistaken for success.
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    temporary.replace(path)


def private_directory(root):
    root = Path(root).resolve()
    directory = root / ".local" / "m9"
    if not directory.resolve().is_relative_to(root):
        raise ProviderError("evaluation_directory_outside_repository")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def credential_state(secret):
    value = secret.get_secret_value()
    if not value:
        return "missing"
    if len(value) < 20 or any(char.isspace() for char in value) or value.startswith("<"):
        return "invalid_or_placeholder"
    return "present_unverified"


def configuration_report(settings, tts):
    """No client construction, key authentication, or network call in preflight."""
    credentials = {
        "openai": credential_state(settings.openai_api_key),
        "elevenlabs": credential_state(settings.elevenlabs_api_key),
    }
    tools = {
        "ffmpeg": shutil.which(settings.ffmpeg_binary) is not None,
        "ffprobe": shutil.which(settings.ffprobe_binary) is not None,
    }
    blockers = [
        name + "_credential" for name, state in credentials.items() if state != "present_unverified"
    ]
    blockers += [name + "_missing" for name, found in tools.items() if not found]
    if tts == "elevenlabs":
        if not settings.elevenlabs_voice_id:
            blockers.append("authorized_elevenlabs_voice_required")
        if settings.elevenlabs_tts_model != "eleven_v3":
            blockers.append("urdu_tts_model_not_enabled")
    if settings.whatsapp_real_calls_enabled or settings.whatsapp_backend != "mock":
        blockers.append("restore_whatsapp_mock_defaults")
    if settings.paid_apis_enabled:
        blockers.append("restore_global_paid_gate_false")
    return {
        "credentials": credentials,
        "tools": tools,
        "blockers": blockers,
        "credential_validity_and_model_access": "not_checked_offline",
        "live_calls": 0,
    }


def settings_contract(settings):
    return {
        name: str(getattr(settings, name))
        for name in (
            "openai_stt_model",
            "elevenlabs_stt_model",
            "openai_extraction_model",
            "openai_tts_model",
            "openai_tts_voice",
            "elevenlabs_tts_model",
            "elevenlabs_voice_id",
            "paid_daily_call_limit",
            "paid_daily_budget_usd",
            "provider_timeout_seconds",
            "extraction_max_input_chars",
            "extraction_max_output_tokens",
            "tts_max_chars",
            "audio_max_seconds",
            "media_max_bytes",
            "stt_reserve_usd_per_minute",
            "extraction_reserve_usd",
            "tts_reserve_usd_per_1000_chars",
        )
    }


def prepare_plan(
    settings,
    audio_path,
    reference_path,
    *,
    tts="openai",
    payment=None,
    max_cost=Decimal("0.50"),
    max_calls=5,
):
    if not max_cost.is_finite() or not Decimal("0") < max_cost <= Decimal("10"):
        raise ProviderError("invalid_evaluation_budget")
    if max_calls != 5:
        raise ProviderError("evaluation_requires_exactly_five_calls")
    if tts not in {"openai", "elevenlabs"} or payment not in {None, "cash", "credit"}:
        raise ProviderError("invalid_evaluation_selection")
    audio_path, reference_path = Path(audio_path), Path(reference_path)
    if not 0 < audio_path.stat().st_size <= settings.media_max_bytes:
        raise ProviderError("media_size_limit")
    if not 0 < reference_path.stat().st_size <= 32768:
        raise ProviderError("reference_size_limit")
    content = audio_path.read_bytes()
    reference = Reference.model_validate_json(reference_path.read_bytes())
    audio = preprocess_audio(content, settings)
    with wave.open(io.BytesIO(audio), "rb") as stream:
        seconds = Decimal(stream.getnframes()) / Decimal(stream.getframerate())
    stt_cost = settings.stt_reserve_usd_per_minute * seconds / Decimal(60)
    tts_cost = settings.tts_reserve_usd_per_1000_chars * Decimal(settings.tts_max_chars) / 1000
    stages = [
        ("stt_openai", "openai", settings.openai_stt_model, stt_cost),
        ("stt_elevenlabs", "elevenlabs", settings.elevenlabs_stt_model, stt_cost),
        (
            "extract_openai",
            "openai",
            settings.openai_extraction_model,
            settings.extraction_reserve_usd,
        ),
        (
            "extract_elevenlabs",
            "openai",
            settings.openai_extraction_model,
            settings.extraction_reserve_usd,
        ),
        (
            "tts",
            tts,
            settings.openai_tts_model if tts == "openai" else settings.elevenlabs_tts_model,
            tts_cost,
        ),
    ]
    calls = [
        {
            "stage": stage,
            "provider": provider,
            "model": model,
            "reservation_usd": str(cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)),
        }
        for stage, provider, model, cost in stages
    ]
    plan = {
        "version": 2,
        "audio_sha256": hashlib.sha256(content).hexdigest(),
        "normalized_audio_sha256": hashlib.sha256(audio).hexdigest(),
        "duration_seconds": str(seconds),
        "reference": reference.model_dump(mode="json"),
        "reviewed_payment": payment,
        "calls": calls,
        "max_cost_usd": str(max_cost),
        "reservation_total_usd": str(sum(Decimal(c["reservation_usd"]) for c in calls)),
        "max_calls": max_calls,
        "configuration": settings_contract(settings),
        "tts_voice": settings.openai_tts_voice if tts == "openai" else settings.elevenlabs_voice_id,
        "scope": "consented_recording_synthetic_draft_no_whatsapp_no_posting",
    }
    if Decimal(plan["reservation_total_usd"]) > max_cost:
        raise ProviderError("evaluation_budget_too_small")
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return {**plan, "approval_sha256": digest}, audio, reference


def reserve_plan(directory, plan, settings):
    """Atomic local daily allowance across processes; unresolved calls cannot be replayed."""
    with sqlite3.connect(directory / "usage.sqlite3", timeout=5) as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS calls (
            run_id TEXT NOT NULL, stage TEXT NOT NULL, day TEXT NOT NULL,
            cost TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(run_id, stage))""")
        connection.execute("BEGIN IMMEDIATE")
        run_id = plan["approval_sha256"]
        if connection.execute("SELECT 1 FROM calls WHERE run_id=?", (run_id,)).fetchone():
            raise ProviderError("evaluation_already_reserved_do_not_repeat")
        day = datetime.now(UTC).date().isoformat()
        rows = connection.execute("SELECT cost FROM calls WHERE day=?", (day,)).fetchall()
        if (
            len(rows) + len(plan["calls"]) > settings.paid_daily_call_limit
            or sum((Decimal(row[0]) for row in rows), Decimal(0))
            + Decimal(plan["reservation_total_usd"])
            > settings.paid_daily_budget_usd
        ):
            raise ProviderError("evaluation_daily_limit")
        connection.executemany(
            "INSERT INTO calls VALUES (?, ?, ?, ?, 'reserved')",
            [(run_id, call["stage"], day, call["reservation_usd"]) for call in plan["calls"]],
        )


def mark_call(directory, plan, stage, state):
    with sqlite3.connect(directory / "usage.sqlite3", timeout=5) as connection:
        connection.execute(
            "UPDATE calls SET state=? WHERE run_id=? AND stage=?",
            (state, plan["approval_sha256"], stage),
        )


def compare_result(transcript, extraction, reference):
    line = extraction.lines[0] if len(extraction.lines) == 1 else None
    aliases = {normalize_alias(name) for name in [reference.product, *reference.aliases]}
    evidence = currency_evidence(transcript.text, reference.currency, extraction.currency)

    def equal_number(value, expected):
        return value is not None and Decimal(value) == Decimal(expected)

    total = (
        money(Decimal(line.quantity) * Decimal(line.unit_price))
        if (line and line.quantity and line.unit_price)
        else None
    )
    fields = {
        "operation": extraction.operation == reference.operation,
        "product": bool(line and line.product and normalize_alias(line.product) in aliases),
        "quantity": bool(line and equal_number(line.quantity, reference.quantity)),
        "unit": bool(
            line and line.unit and canonical_unit(line.unit) == canonical_unit(reference.unit)
        ),
        "unit_price": bool(line and equal_number(line.unit_price, reference.unit_price)),
        "calculated_total": total
        == money(Decimal(reference.quantity) * Decimal(reference.unit_price)),
        "stated_total_consistent": total is not None
        and (extraction.total is None or equal_number(extraction.total, total)),
        "currency": not evidence["conflict"],
    }
    result = {
        "field_matches": fields,
        "all_business_fields_match": all(fields.values()),
        "calculated_total": str(total) if total is not None else None,
        "digit_tokens_in_transcript": re.findall(r"\d+(?:[.,]\d+)?", transcript.text),
        "reported_language_matches_reference": transcript.language == reference.language,
        "language_accuracy_verified": False,
        "native_speaker_review": "required_even_when_providers_agree",
        "currency_evidence": evidence,
        "transcript_scripts": transcript.transcript_scripts,
    }
    if reference.reference_text:
        result["transcript_metrics"] = transcript_metrics(reference.reference_text, transcript.text)
    return result


def synthetic_draft(extraction, reference, comparison, reviewed_payment=None):
    """Reuse real tenant lookup and M3 draft services in a disposable in-memory database.

    No configured database URL is accepted here. No confirm/post function is imported.
    """
    if extraction.certainty != "high" or not comparison["all_business_fields_match"]:
        return {"status": "needs_review", "reason": "uncertain_or_reference_mismatch"}
    payment = extraction.payment_type
    if payment == "unknown":
        payment = reviewed_payment
    elif reviewed_payment and payment != reviewed_payment:
        return {"status": "needs_review", "reason": "reviewed_payment_conflicts"}
    if payment not in {"cash", "credit"}:
        return {"status": "needs_clarification", "reason": "cash_or_credit_required"}
    engine = create_engine("sqlite://", hide_parameters=True)

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        # Evaluation-only, same isolated SQLite model setup as unit tests, never app startup.
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.info["managed_worker_transaction"] = True
            business = Business(
                code="m9-synthetic", name="Synthetic evaluation", currency=reference.currency
            )
            session.add(business)
            session.flush()
            user = User(
                business_id=business.id,
                name="Synthetic owner",
                email="owner@example.test",
                password_hash="not-a-login",
                role="owner",
            )
            product = Product(
                business_id=business.id,
                sku="M9-SYNTHETIC",
                name=reference.product,
                unit=reference.unit,
                sale_price=Decimal(reference.unit_price),
                stock_quantity=Decimal("100"),
            )
            customer = Customer(
                business_id=business.id, code="SYNTHETIC", name="Synthetic customer"
            )
            session.add_all([user, product, customer])
            session.flush()
            for alias in {normalize_alias(value) for value in reference.aliases}:
                session.add(
                    ProductAlias(business_id=business.id, product_id=product.id, alias=alias)
                )
            session.flush()
            line = extraction.lines[0]
            resolved = resolve_product(session, business.id, line.product)
            if resolved is None:
                raise ProviderError("synthetic_product_not_resolved")
            total = money(Decimal(line.quantity) * Decimal(line.unit_price))
            payload = DocumentInput(
                kind="sale",
                reference="M9-EVALUATION",
                description="Synthetic draft only",
                customer_id=customer.id,
                lines=[
                    {
                        "product_id": resolved.id,
                        "quantity": line.quantity,
                        "unit_price": line.unit_price,
                    }
                ],
                paid_amount=str(total) if payment == "cash" else "0",
            )
            first = create_draft(session, user, payload, "m9-draft")
            second = create_draft(session, user, payload, "m9-draft")
            assert first.id == second.id and first.status == "draft"
            assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
            assert session.scalar(select(func.count()).select_from(StockMovement)) == 0
            assert product.stock_quantity == Decimal("100")
            result = {
                "status": "draft",
                "document": first.model_dump(mode="json"),
                "payment_source": "explicit_reviewer"
                if extraction.payment_type == "unknown"
                else "transcript_extraction",
                "idempotency_verified": True,
                "journal_entries": 0,
                "stock_movements": 0,
                "storage": "export_only_in_memory_database_rolled_back",
            }
            session.rollback()
            return result
    except (DomainError, ValueError):
        return {"status": "rejected", "reason": "domain_validation_failed"}
    finally:
        engine.dispose()


def evaluation_reply(drafts):
    if any(draft["status"] == "draft" for draft in drafts.values()):
        return (
            "یہ مصنوعی آواز ہے۔ صرف آزمائشی مسودہ تیار کیا گیا ہے۔ "
            "کوئی فروخت یا مالی اندراج پوسٹ نہیں ہوا۔"
        )
    return (
        "یہ مصنوعی آواز ہے۔ براہ کرم معلومات کی تصدیق کریں "
        "اور بتائیں کہ فروخت نقد تھی یا ادھار۔ کوئی مالی اندراج پوسٹ نہیں ہوا۔"
    )


def run_approved(settings, root, plan, audio, reference, approval, *, factories=None):
    # Validate the complete plan again; a mutated plan must never retain approval authority.
    unsigned = {key: value for key, value in plan.items() if key != "approval_sha256"}
    digest = hashlib.sha256(json.dumps(unsigned, sort_keys=True).encode()).hexdigest()
    if approval != digest or plan["approval_sha256"] != digest:
        raise ProviderError("explicit_paid_plan_approval_required")
    if hashlib.sha256(audio).hexdigest() != plan["normalized_audio_sha256"]:
        raise ProviderError("approved_audio_changed")
    if reference.model_dump(mode="json") != plan["reference"]:
        raise ProviderError("approved_reference_changed")
    if settings_contract(settings) != plan["configuration"]:
        raise ProviderError("approved_configuration_changed")
    report = configuration_report(settings, plan["calls"][-1]["provider"])
    if report["blockers"]:
        raise ProviderError("offline_preflight_blocked")
    directory = private_directory(root)
    reserve_plan(directory, plan, settings)
    run_directory = directory / digest
    run_directory.mkdir(exist_ok=False)
    save_json(run_directory / "plan.json", plan)
    # Process-local only: never edit .env or enable the app's workers.
    live = settings.model_copy(update={"paid_apis_enabled": True})
    factories = factories or {
        "stt_openai": OpenAISTT,
        "stt_elevenlabs": ElevenLabsSTT,
        "extract_openai": OpenAIUnderstanding,
        "extract_elevenlabs": OpenAIUnderstanding,
        "tts": OpenAITTS if plan["calls"][-1]["provider"] == "openai" else ElevenLabsTTS,
    }
    outputs = {
        "transcriptions": {},
        "extractions": {},
        "comparisons": {},
        "drafts": {},
        "whatsapp_messages": 0,
        "financial_postings": 0,
        "language_accuracy_verified": False,
    }
    stage = None
    try:
        for call in plan["calls"]:
            stage = call["stage"]
            provider = factories[stage](live)
            try:
                if stage.startswith("stt_"):
                    result = provider.transcribe(audio)
                    outputs["transcriptions"][stage[4:]] = result.model_dump(mode="json")
                elif stage.startswith("extract_"):
                    source = stage[8:]
                    transcript = outputs["transcriptions"][source]
                    if not transcript["text"].strip():
                        raise ProviderError("empty_transcription_needs_review")
                    result = provider.extract(
                        transcript["text"], {"business_currency": reference.currency}
                    )
                    # Enforce strict schemas even for injected provider implementations.
                    result = BusinessExtraction.model_validate(result.model_dump(mode="json"))
                    from whatsapp_assistant.schemas.speech import Transcription

                    comparison = compare_result(
                        Transcription.model_validate(transcript), result, reference
                    )
                    outputs["extractions"][source] = result.model_dump(mode="json")
                    outputs["comparisons"][source] = comparison
                    outputs["drafts"][source] = synthetic_draft(
                        result, reference, comparison, plan["reviewed_payment"]
                    )
                else:
                    reply = evaluation_reply(outputs["drafts"])
                    if len(reply) > settings.tts_max_chars:
                        raise ProviderError("tts_text_limit")
                    raw = provider.synthesize(reply, "ur")
                    (run_directory / "reply.ogg").write_bytes(
                        preprocess_audio(raw, live, outbound=True)
                    )
                    outputs["voice"] = {
                        "language": "ur",
                        "text": reply,
                        "path": "reply.ogg",
                        "intelligibility": "native_speaker_review_required",
                    }
            finally:
                provider.close()
            mark_call(directory, plan, stage, "completed")
            save_json(run_directory / "results.json", outputs)
        outputs["status"] = "completed_requires_human_review"
        save_json(run_directory / "results.json", outputs)
        save_json(directory / "latest.json", {"run_id": digest, "status": outputs["status"]})
        return run_directory
    except Exception:
        if stage:
            mark_call(directory, plan, stage, "failed_needs_review")
        outputs["status"] = "failed_no_automatic_retry"
        outputs["failed_stage"] = stage
        save_json(run_directory / "results.json", outputs)
        save_json(directory / "latest.json", {"run_id": digest, "status": outputs["status"]})
        raise ProviderError("evaluation_failed_inspect_private_results_do_not_repeat") from None
