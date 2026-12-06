import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select
from test_conversations import run_message
from test_conversations import sugar_shop as _shop_fixture  # noqa: F401

from whatsapp_assistant.db.business import Product
from whatsapp_assistant.db.conversations import AssistantConversation, AssistantTurn
from whatsapp_assistant.db.finance import FinancialDocument, JournalEntry
from whatsapp_assistant.db.speech import SpeechTranscript
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.schemas.understanding import BusinessExtraction
from whatsapp_assistant.services.controlled_evaluation import (
    Reference,
    compare_result,
    synthetic_draft,
)
from whatsapp_assistant.services.language_policy import canonical_unit, currency_evidence

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/m9_currency_regression.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("provider", ["openai", "elevenlabs"])
def test_synthetic_m9_extraction_currency_is_not_language_currency(provider):
    transcript = Transcription.model_validate(FIXTURE["transcriptions"][provider])
    extraction = BusinessExtraction.model_validate(FIXTURE["extractions"][provider])
    reference = Reference(
        product="Sugar",
        aliases=["چینی", "चीनी", "cheeni"],
        quantity="10",
        unit="kg",
        unit_price="180",
    )
    original = extraction.model_dump()
    comparison = compare_result(transcript, extraction, reference)
    assert comparison["all_business_fields_match"]
    assert comparison["currency_evidence"]["effective_currency"] == "PKR"
    assert comparison["currency_evidence"]["explicit_currencies"] == []
    assert synthetic_draft(extraction, reference, comparison)["reason"] == "cash_or_credit_required"
    assert extraction.model_dump() == original
    assert transcript.language == "hi"  # Synthetic detector result, independent of output script.
    assert transcript.transcript_scripts == (["Arabic"] if provider == "openai" else ["Devanagari"])


@pytest.mark.parametrize(
    "text", ["INR", "₹", "indian rupees", "بھارتی روپے", "भारतीय रुपये", "CAD", "EUR"]
)
def test_explicit_foreign_currency_conflicts_even_if_model_ignores_it(text):
    evidence = currency_evidence("sale 10 kg sugar at 180 " + text, "PKR", "PKR")
    assert evidence["conflict"]


@pytest.mark.parametrize("text", ["روپے", "रुपये", "rupay", "rupees", "Rs", "PKR", "پاکستانی روپے"])
def test_ambiguous_rupees_and_explicit_home_currency_use_tenant(text):
    assert not currency_evidence(text, "PKR", "INR")["conflict"]
    assert currency_evidence(text, "PKR", "INR")["effective_currency"] == "PKR"
    assert currency_evidence("rupees", "INR", "PKR")["effective_currency"] == "INR"


@pytest.mark.parametrize(
    "unit", ["kg", "kgs", "kilo", "kilograms", "کلو", "کلو گرام", "किलो", "किलोग्राम"]
)
def test_unit_spellings_preserve_dimension(unit):
    assert canonical_unit(unit) == "kg"
    assert canonical_unit("grams") != canonical_unit(unit)


def test_supported_code_switching_keeps_uncertainty_gates():
    transcript = Transcription(
        text="آج 10 kg चीनी sold",
        provider="mock",
        model="fixture",
        language="ur",
        detected_languages=["ur", "hi", "en"],
        language_probability=0.99,
        issues=["mixed_language"],
    )
    assert transcript.transcript_scripts == ["Arabic", "Devanagari", "Latin"]
    assert not transcript.needs_clarification(allow_code_switching=True)
    transcript.issues.append("unclear_audio")
    assert transcript.needs_clarification(allow_code_switching=True)
    transcript.issues = ["mixed_language"]
    transcript.detected_languages.append("ps")
    assert transcript.needs_clarification(allow_code_switching=True)


def test_currency_code_words_do_not_create_false_foreign_currency():
    assert not currency_evidence("try selling all sugar at the top price", "PKR", "INR")["conflict"]
    assert currency_evidence("sold sugar for 180 yen", "PKR", "PKR")["conflict"]


class ReplayProvider:
    provider, model = "mock", "saved-m9-extraction"

    def __init__(self, source="elevenlabs", cash=False):
        self.result = BusinessExtraction.model_validate(FIXTURE["extractions"][source])
        if cash:
            self.result.payment_type = "cash"

    def extract(self, text, context):
        assert context["business_currency"] == "PKR"
        return self.result

    def close(self):
        pass


def test_tenant_currency_payment_audit_aliases_and_explicit_conflict(client, tenant, sugar_shop):
    # Synthetic Hindi-script result with inferred INR must ask payment, not assume INR.
    text = FIXTURE["transcriptions"]["elevenlabs"]["text"]
    run_message(client, tenant, text, extraction_factory=lambda _: ReplayProvider())
    factory = client.app.state.session_factory
    with factory() as session:
        conversation = session.scalar(select(AssistantConversation))
        assert conversation.context["awaiting"] == "payment"
        assert conversation.context["currency"] == "PKR"
        assert conversation.context["canonical_lines"][0]["unit"] == "kg"
        assert conversation.context["canonical_lines"][0]["product"] == "Sugar"
        turn = session.scalar(select(AssistantTurn))
        assert turn.utterance == text and turn.extraction["currency"] == "INR"
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
    # Explicit foreign currency must persist as a blocker across unrelated followups.
    run_message(
        client, tenant, text + " INR", extraction_factory=lambda _: ReplayProvider(cash=True)
    )
    run_message(client, tenant, "cash")
    with factory() as session:
        assert session.scalar(select(AssistantConversation.context))["awaiting"] == "currency"
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
    # Explicit PKR resolves the conflict but only creates a draft; never posts.
    run_message(client, tenant, "PKR")
    with factory() as session:
        document = session.scalar(select(FinancialDocument))
        assert document.status == "draft" and document.currency == "PKR"
        assert document.amount == 1800
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 0
        assert session.get(Product, UUID(sugar_shop["id"])).stock_quantity == 100


def test_audio_audit_keeps_original_language_and_script(client, tenant, sugar_shop):
    raw = FIXTURE["transcriptions"]["elevenlabs"]
    run_message(
        client,
        tenant,
        None,
        speech=Transcription.model_validate(raw),
        extraction_factory=lambda _: ReplayProvider(),
    )
    with client.app.state.session_factory() as session:
        row = session.scalar(select(SpeechTranscript))
        assert row.original_text == raw["text"]
        assert row.result["language"] == "hi"
        assert row.result["transcript_scripts"] == ["Devanagari"]
        assert session.scalar(select(AssistantConversation.context))["awaiting"] == "payment"
        assert session.scalar(select(func.count()).select_from(FinancialDocument)) == 0
