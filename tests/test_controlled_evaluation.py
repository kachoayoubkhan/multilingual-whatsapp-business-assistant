import json
import runpy
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from test_whatsapp import synthetic_wav

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.voice import MockTextToSpeechProvider
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.schemas.speech import Transcription
from whatsapp_assistant.schemas.understanding import empty_extraction
from whatsapp_assistant.services import controlled_evaluation as evaluation


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        app_env="test",
        openai_api_key=SecretStr("synthetic-openai-key-no-real-access"),
        elevenlabs_api_key=SecretStr("synthetic-eleven-key-no-real-access"),
    )


@pytest.fixture
def reference():
    return evaluation.Reference.model_validate_json(
        (Path(__file__).parent / "fixtures/m9_reference.json").read_bytes()
    )


@pytest.fixture
def extraction():
    return empty_extraction(
        operation="sale",
        lines=[{"product": "چینی", "quantity": "10", "unit": "kg", "unit_price": "180"}],
        language="ur",
    )


@pytest.fixture
def transcript():
    return Transcription(
        text="آج 10 کلو چینی 180 روپے کلو کے حساب سے بیچی ہے۔",
        provider="mock",
        model="synthetic",
        language="ur",
    )


@pytest.fixture
def plan_data(tmp_path, settings, reference, monkeypatch):
    monkeypatch.setattr(evaluation, "preprocess_audio", lambda content, settings, **kwargs: content)
    monkeypatch.setattr(evaluation.shutil, "which", lambda value: "/synthetic/tool")
    audio = tmp_path / "private.wav"
    audio.write_bytes(synthetic_wav())
    reference_path = tmp_path / "reference.json"
    reference_path.write_text(reference.model_dump_json(), encoding="utf-8")
    return evaluation.prepare_plan(settings, audio, reference_path, payment="cash")


def test_preflight_is_offline_and_redacts_keys(settings):
    report = evaluation.configuration_report(settings, "openai")
    assert report["live_calls"] == 0
    assert report["credentials"] == {
        "openai": "present_unverified",
        "elevenlabs": "present_unverified",
    }
    assert "synthetic-openai" not in json.dumps(report)
    assert "not_checked_offline" in report["credential_validity_and_model_access"]


def test_preflight_missing_keys_global_gates_and_urdu_voice(settings):
    settings.openai_api_key = SecretStr("")
    settings.elevenlabs_api_key = SecretStr("<placeholder>")
    settings.paid_apis_enabled = True
    settings.whatsapp_real_calls_enabled = True
    report = evaluation.configuration_report(settings, "elevenlabs")
    assert {
        "openai_credential",
        "elevenlabs_credential",
        "restore_global_paid_gate_false",
        "restore_whatsapp_mock_defaults",
        "authorized_elevenlabs_voice_required",
    } <= set(report["blockers"])


def test_plan_binds_recording_models_limits_and_reference(plan_data, settings):
    plan, _, _ = plan_data
    assert len(plan["calls"]) == 5
    assert [call["stage"] for call in plan["calls"]] == [
        "stt_openai",
        "stt_elevenlabs",
        "extract_openai",
        "extract_elevenlabs",
        "tts",
    ]
    assert Decimal(plan["reservation_total_usd"]) <= Decimal("0.50")
    assert "synthetic-openai-key" not in json.dumps(plan)
    assert plan["configuration"]["provider_timeout_seconds"] == str(
        settings.provider_timeout_seconds
    )


@pytest.mark.parametrize("mutation", ["approval", "plan", "audio", "settings", "reference"])
def test_approval_is_exact_and_cannot_enable_changed_requests(
    mutation, settings, tmp_path, plan_data
):
    plan, audio, reference = plan_data
    approval = plan["approval_sha256"]
    if mutation == "approval":
        approval = "yes"
    elif mutation == "plan":
        plan["max_cost_usd"] = "100"
    elif mutation == "audio":
        audio += b"changed"
    elif mutation == "settings":
        settings.openai_stt_model = "other-model"
    else:
        reference.product = "other product"
    with pytest.raises(ProviderError):
        evaluation.run_approved(settings, tmp_path, plan, audio, reference, approval)
    assert not (tmp_path / ".local/m9/usage.sqlite3").exists()


def test_reservations_are_atomic_and_duplicate_runs_are_blocked(settings, plan_data, tmp_path):
    plan, _, _ = plan_data
    directory = evaluation.private_directory(tmp_path)

    def reserve():
        try:
            evaluation.reserve_plan(directory, plan, settings)
            return "reserved"
        except ProviderError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: reserve(), range(2))) == ["blocked", "reserved"]
    with sqlite3.connect(directory / "usage.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM calls").fetchone()[0] == 5


@pytest.mark.parametrize("limit", ["calls", "usd"])
def test_daily_limits_block_before_any_call(settings, plan_data, tmp_path, limit):
    plan, _, _ = plan_data
    if limit == "calls":
        settings.paid_daily_call_limit = 4
    else:
        settings.paid_daily_budget_usd = Decimal("0.01")
    with pytest.raises(ProviderError, match="evaluation_daily_limit"):
        evaluation.reserve_plan(evaluation.private_directory(tmp_path), plan, settings)


def test_unknown_payment_is_not_assumed_and_draft_cannot_post(extraction, transcript, reference):
    comparison = evaluation.compare_result(transcript, extraction, reference)
    assert comparison["all_business_fields_match"]
    assert comparison["language_accuracy_verified"] is False
    assert (
        evaluation.synthetic_draft(extraction, reference, comparison)["status"]
        == "needs_clarification"
    )
    draft = evaluation.synthetic_draft(extraction, reference, comparison, "cash")
    assert draft["status"] == "draft"
    assert draft["document"]["amount"] == "1800.00"
    assert draft["document"]["status"] == "draft"
    assert draft["stock_movements"] == draft["journal_entries"] == 0
    assert draft["idempotency_verified"] and draft["payment_source"] == "explicit_reviewer"


@pytest.mark.parametrize(
    "field,value",
    [("quantity", "100"), ("unit_price", "18"), ("product", "rice"), ("unit", "litre")],
)
def test_wrong_numbers_products_and_units_cannot_create_draft(
    extraction, transcript, reference, field, value
):
    setattr(extraction.lines[0], field, value)
    comparison = evaluation.compare_result(transcript, extraction, reference)
    assert not comparison["all_business_fields_match"]
    assert (
        evaluation.synthetic_draft(extraction, reference, comparison, "cash")["status"]
        == "needs_review"
    )


def test_uncertainty_contradictory_totals_and_payment_require_review(
    extraction, transcript, reference
):
    extraction.total = "1900"
    comparison = evaluation.compare_result(transcript, extraction, reference)
    assert not comparison["field_matches"]["stated_total_consistent"]
    extraction.total = None
    comparison = evaluation.compare_result(transcript, extraction, reference)
    extraction.certainty = "uncertain"
    assert (
        evaluation.synthetic_draft(extraction, reference, comparison, "cash")["status"]
        == "needs_review"
    )
    extraction.certainty, extraction.payment_type = "high", "credit"
    assert (
        evaluation.synthetic_draft(extraction, reference, comparison, "cash")["reason"]
        == "reviewed_payment_conflicts"
    )


def providers_for(transcript, extraction, calls, *, fail=False):
    class FakeProvider:
        def __init__(self, settings):
            assert settings.paid_apis_enabled

        def transcribe(self, audio):
            calls.append("stt")
            if fail:
                raise TimeoutError("private-sensitive-provider-detail")
            return transcript

        def extract(self, text, context):
            calls.append("extract")
            assert text == transcript.text
            return extraction

        def synthesize(self, text, language):
            calls.append("tts")
            assert language == "ur" and "مصنوعی" in text
            return MockTextToSpeechProvider().synthesize(text, language)

        def close(self):
            pass

    return dict.fromkeys(
        ["stt_openai", "stt_elevenlabs", "extract_openai", "extract_elevenlabs", "tts"],
        FakeProvider,
    )


def test_mocked_controlled_end_to_end_no_business_database_or_whatsapp(
    settings, tmp_path, plan_data, transcript, extraction
):
    plan, audio, reference = plan_data
    calls = []
    directory = evaluation.run_approved(
        settings,
        tmp_path,
        plan,
        audio,
        reference,
        plan["approval_sha256"],
        factories=providers_for(transcript, extraction, calls),
    )
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    assert calls == ["stt", "stt", "extract", "extract", "tts"]
    assert results["financial_postings"] == results["whatsapp_messages"] == 0
    assert all(draft["status"] == "draft" for draft in results["drafts"].values())
    assert (directory / "reply.ogg").is_file()
    assert not settings.paid_apis_enabled
    with pytest.raises(ProviderError, match="already_reserved"):
        evaluation.run_approved(
            settings,
            tmp_path,
            plan,
            audio,
            reference,
            plan["approval_sha256"],
            factories=providers_for(transcript, extraction, calls),
        )
    assert len(calls) == 5


def test_timeout_never_retries_or_exposes_provider_error(
    settings, tmp_path, plan_data, transcript, extraction
):
    plan, audio, reference = plan_data
    calls = []
    factories = providers_for(transcript, extraction, calls, fail=True)
    with pytest.raises(ProviderError, match="evaluation_failed") as caught:
        evaluation.run_approved(
            settings, tmp_path, plan, audio, reference, plan["approval_sha256"], factories=factories
        )
    assert "sensitive" not in str(caught.value)
    assert calls == ["stt"]
    results = json.loads(
        (tmp_path / ".local/m9" / plan["approval_sha256"] / "results.json").read_text()
    )
    assert results["status"] == "failed_no_automatic_retry"
    assert "private-sensitive" not in json.dumps(results)
    with pytest.raises(ProviderError, match="already_reserved"):
        evaluation.run_approved(
            settings, tmp_path, plan, audio, reference, plan["approval_sha256"], factories=factories
        )
    assert calls == ["stt"]


def test_budget_and_call_cap_checked_offline(tmp_path, settings, reference, plan_data):
    audio = tmp_path / "private.wav"
    reference_path = tmp_path / "reference.json"
    with pytest.raises(ProviderError, match="budget_too_small"):
        evaluation.prepare_plan(settings, audio, reference_path, max_cost=Decimal("0.01"))
    with pytest.raises(ProviderError, match="exactly_five"):
        evaluation.prepare_plan(settings, audio, reference_path, max_calls=6)


@pytest.mark.parametrize("tts", ["openai", "elevenlabs"])
def test_actual_provider_adapters_with_mock_http_and_real_codec(
    settings, tmp_path, reference, extraction, tts
):
    import shutil

    from whatsapp_assistant.adapters.speech import ElevenLabsSTT, OpenAISTT
    from whatsapp_assistant.adapters.understanding import OpenAIUnderstanding
    from whatsapp_assistant.adapters.voice import ElevenLabsTTS, OpenAITTS

    if not shutil.which(settings.ffmpeg_binary) or not shutil.which(settings.ffprobe_binary):
        pytest.skip("Actual FFmpeg required for codec integration")
    settings.elevenlabs_voice_id = "synthetic-authorized-voice"
    source = tmp_path / "recording.wav"
    source.write_bytes(synthetic_wav())
    reference_path = tmp_path / "reference.json"
    reference_path.write_text(reference.model_dump_json(), encoding="utf-8")
    plan, audio, reference = evaluation.prepare_plan(
        settings, source, reference_path, tts=tts, payment="cash"
    )
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path in {"/v1/audio/transcriptions", "/v1/speech-to-text"}:
            assert b"voice.wav" in request.content
            return httpx.Response(
                200,
                json={
                    "text": "آج 10 کلو چینی 180 روپے کلو بیچی ہے۔",
                    "language_code": "ur",
                    "language_probability": 0.99,
                },
            )
        if request.url.path == "/v1/chat/completions":
            payload = json.loads(request.content)
            assert payload["response_format"]["json_schema"]["strict"] is True
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": extraction.model_dump_json()},
                        }
                    ]
                },
            )
        assert request.url.path in {
            "/v1/audio/speech",
            "/v1/text-to-speech/synthetic-authorized-voice",
        }
        return httpx.Response(200, content=synthetic_wav())

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        factories = {
            "stt_openai": lambda config: OpenAISTT(config, client=client),
            "stt_elevenlabs": lambda config: ElevenLabsSTT(config, client=client),
            "extract_openai": lambda config: OpenAIUnderstanding(config, client=client),
            "extract_elevenlabs": lambda config: OpenAIUnderstanding(config, client=client),
            "tts": lambda config: (OpenAITTS if tts == "openai" else ElevenLabsTTS)(
                config, client=client
            ),
        }
        directory = evaluation.run_approved(
            settings, tmp_path, plan, audio, reference, plan["approval_sha256"], factories=factories
        )
    assert len(requests) == 5
    assert (directory / "reply.ogg").read_bytes().startswith(b"OggS")
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    assert results["drafts"]["openai"]["document"]["amount"] == "1800.00"
    assert results["financial_postings"] == 0


def load_cli(settings, tmp_path):
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "scripts/controlled_real_audio.py"))
    main = namespace["main"]
    main.__globals__["Settings"] = lambda **kwargs: settings
    main.__globals__["ROOT"] = tmp_path
    return main


def test_cli_requires_explicit_approval_even_when_credentials_present(settings, tmp_path, capsys):
    main = load_cli(settings, tmp_path)
    assert main([]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "preflight_and_explicit_approval_required"
    assert report["live_calls"] == 0
    assert not (tmp_path / ".local/m9/usage.sqlite3").exists()


def test_cli_preflight_never_constructs_providers(settings, tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("Preflight cannot call a provider")

    monkeypatch.setattr(evaluation, "OpenAISTT", forbidden)
    main = load_cli(settings, tmp_path)
    main(["--preflight"])
    report = json.loads(capsys.readouterr().out)
    assert report["live_calls"] == 0
    assert "synthetic-openai-key" not in json.dumps(report)
    assert not (tmp_path / ".local/m9/usage.sqlite3").exists()


def test_cli_budget_failure_replaces_stale_success_and_archives_evidence(
    settings, tmp_path, plan_data, monkeypatch, capsys
):
    main = load_cli(settings, tmp_path)
    directory = evaluation.private_directory(tmp_path)
    previous = {"status": "old_success", "live_calls": 0}
    evaluation.save_json(directory / "preflight.json", previous)

    def budget_failure(*args, **kwargs):
        raise ProviderError("evaluation_budget_too_small")

    monkeypatch.setitem(main.__globals__, "prepare_plan", budget_failure)
    assert main(["--preflight", "--audio", "private.wav", "--reference", "reference.json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["diagnostic"]["code"] == "evaluation_budget_too_small"
    assert report["diagnostic"]["stage"] == "audio_reference_and_budget"
    assert report["checked_at_utc"]
    saved = json.loads((directory / "preflight.json").read_text())
    assert saved["blockers"] == ["evaluation_budget_too_small"]
    assert saved["live_calls"] == 0
    archived = list((directory / "history").glob("*/preflight.json"))
    assert any(json.loads(path.read_text()) == previous for path in archived)


def test_limits_file_reproduces_scoped_plan_without_environment_dependence(
    settings, tmp_path, plan_data, capsys
):
    main = load_cli(settings, tmp_path)
    captured = {}

    def validated_settings(**kwargs):
        captured.update(kwargs)
        values = settings.model_dump()
        values.update({key: value for key, value in kwargs.items() if key != "_env_file"})
        return Settings.model_validate(values)

    main.__globals__["Settings"] = validated_settings
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps({"tts_max_chars": 300, "extraction_max_output_tokens": 512}))
    assert (
        main(
            [
                "--preflight",
                "--limits-file",
                str(limits),
                "--audio",
                str(tmp_path / "private.wav"),
                "--reference",
                str(tmp_path / "reference.json"),
                "--max-cost-usd",
                "0.20",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["reservation_total_usd"] and report["blockers"] == []
    assert captured["tts_max_chars"] == 300
    assert not settings.paid_apis_enabled


@pytest.mark.parametrize(
    "override", [{"paid_apis_enabled": True}, {"openai_api_key": "private-value"}]
)
def test_limits_file_cannot_override_credentials_or_authorization(
    settings, tmp_path, capsys, override
):
    main = load_cli(settings, tmp_path)
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps(override))
    assert main(["--preflight", "--limits-file", str(limits)]) == 2
    output = capsys.readouterr().out
    assert "private-value" not in output
    assert json.loads(output)["diagnostic"]["code"] == "invalid_limits_file"


def test_diagnostics_redact_validation_values_and_filesystem_paths(settings, tmp_path):
    main = load_cli(settings, tmp_path)
    diagnose = main.__globals__["safe_diagnostic"]
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, tts_max_chars="sensitive-invalid-value")
    report = diagnose(caught.value, "settings")
    assert report["validation"][0]["field"] == "tts_max_chars"
    assert "sensitive-invalid-value" not in json.dumps(report)
    report = diagnose(PermissionError("private-path"), "write_preflight")
    assert report["code"] == "filesystem_permission_denied"
    assert "private-path" not in json.dumps(report)
