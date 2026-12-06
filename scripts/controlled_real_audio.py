"""Offline preflight or one explicitly approved, five-request M9 experiment."""

import argparse
import json
import logging
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.services.controlled_evaluation import (
    Reference,
    configuration_report,
    prepare_plan,
    private_directory,
    run_approved,
    save_json,
)

ROOT = Path(__file__).resolve().parents[1]
LIMIT_FIELDS = {
    "audio_max_seconds",
    "extraction_max_input_chars",
    "extraction_max_output_tokens",
    "tts_max_chars",
    "paid_daily_call_limit",
    "paid_daily_budget_usd",
    "provider_timeout_seconds",
}
VALIDATION_FIELDS = set(Settings.model_fields) | set(Reference.model_fields)


def write_report(directory, name, data):
    target = directory / name
    if target.exists():
        history = directory / "history" / uuid4().hex
        history.mkdir(parents=True)
        shutil.copy2(target, history / name)
    save_json(target, data)


def safe_diagnostic(exc, stage):
    result = {"stage": stage, "code": "unexpected_failure"}
    if isinstance(exc, ValidationError):
        result["code"] = "validation_failed"
        result["validation"] = [
            {
                "field": next(
                    (str(part) for part in error["loc"] if part in VALIDATION_FIELDS), "redacted"
                ),
                "type": error["type"],
            }
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        ]
    elif isinstance(exc, ProviderError):
        safe_codes = {
            "evaluation_budget_too_small",
            "invalid_evaluation_budget",
            "evaluation_requires_exactly_five_calls",
            "invalid_evaluation_selection",
            "media_size_limit",
            "reference_size_limit",
            "audio_preprocessing_failed",
            "audio_duration_limit",
            "invalid_audio_stream",
            "processed_audio_size_limit",
            "evaluation_directory_outside_repository",
            "invalid_limits_file",
            "explicit_paid_plan_approval_required",
            "approved_audio_changed",
            "approved_reference_changed",
            "approved_configuration_changed",
            "offline_preflight_blocked",
            "evaluation_already_reserved_do_not_repeat",
            "evaluation_daily_limit",
            "evaluation_failed_inspect_private_results_do_not_repeat",
        }
        result["code"] = exc.code if exc.code in safe_codes else "provider_failure"
    elif isinstance(exc, FileNotFoundError):
        result["code"] = "file_not_found"
    elif isinstance(exc, PermissionError):
        result["code"] = "filesystem_permission_denied"
    elif isinstance(exc, OSError):
        result["code"] = "filesystem_error"
    elif isinstance(exc, json.JSONDecodeError):
        result["code"] = "invalid_json"
    if result["code"] == "evaluation_budget_too_small":
        result["hint"] = "Reservations exceed the run cap; verify TTS_MAX_CHARS and --limits-file."
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true", help="Offline only, no HTTP clients")
    parser.add_argument(
        "--audio", type=Path, help="Consented Urdu recording, never uploaded in preflight"
    )
    parser.add_argument("--reference", type=Path, help="Private, human-reviewed reference JSON")
    parser.add_argument("--limits-file", type=Path, help="Validated, non-secret limits JSON")
    parser.add_argument("--tts", choices=["openai", "elevenlabs"], default="openai")
    parser.add_argument(
        "--reviewed-payment",
        choices=["cash", "credit"],
        help="Optional explicit human input when recording omits payment",
    )
    parser.add_argument("--max-cost-usd", type=Decimal, default=Decimal("0.50"))
    parser.add_argument("--max-calls", type=int, default=5)
    parser.add_argument("--approve-paid-run", help="Exact SHA256 from an inspected offline plan")
    args = parser.parse_args(argv)
    # No third-party HTTP/debug logging, exception text, transcripts or filenames on stdout.
    previous_logging_level = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    stage, directory = "limits", None
    timestamp = datetime.now(UTC).isoformat()
    try:
        overrides = {}
        if args.limits_file:
            if not 0 < args.limits_file.stat().st_size <= 4096:
                raise ProviderError("invalid_limits_file")
            overrides = json.loads(args.limits_file.read_text(encoding="utf-8"))
            if not isinstance(overrides, dict) or set(overrides) - LIMIT_FIELDS:
                raise ProviderError("invalid_limits_file")
        stage = "settings"
        settings = Settings(_env_file=ROOT / ".env", **overrides)
        stage = "configuration"
        report = configuration_report(settings, args.tts)
        report["checked_at_utc"] = timestamp
        stage = "report_directory"
        directory = private_directory(ROOT)
        if bool(args.audio) != bool(args.reference):
            parser.error("--audio and --reference must be supplied together")
        if args.preflight and args.approve_paid_run:
            parser.error("preflight cannot authorize paid requests")
        if args.audio:
            stage = "audio_reference_and_budget"
            plan, audio, reference = prepare_plan(
                settings,
                args.audio,
                args.reference,
                tts=args.tts,
                payment=args.reviewed_payment,
                max_cost=args.max_cost_usd,
                max_calls=args.max_calls,
            )
            stage = "write_plan"
            write_report(directory, "plan.json", plan)
            report["approval_sha256"] = plan["approval_sha256"]
            report["planned_requests"] = len(plan["calls"])
            report["reservation_total_usd"] = plan["reservation_total_usd"]
            report["plan_within_daily_limits"] = (
                len(plan["calls"]) <= settings.paid_daily_call_limit
                and Decimal(plan["reservation_total_usd"]) <= settings.paid_daily_budget_usd
            )
            if not report["plan_within_daily_limits"]:
                report["blockers"].append("plan_exceeds_configured_daily_limits")
        stage = "write_preflight"
        write_report(directory, "preflight.json", report)
        write_report(
            directory,
            "diagnostics.json",
            {
                "checked_at_utc": timestamp,
                "stage": "offline_preflight",
                "status": "passed" if not report["blockers"] else "blocked",
                "live_calls": 0,
            },
        )
        if args.preflight:
            print(json.dumps(report))
            return 0 if not report["blockers"] else 2
        if not args.audio or not args.approve_paid_run:
            print(
                json.dumps(
                    {
                        "status": "blocked",
                        "reason": "preflight_and_explicit_approval_required",
                        "live_calls": 0,
                    }
                )
            )
            return 2
        stage = "approval_and_live_run"
        run_approved(settings, ROOT, plan, audio, reference, args.approve_paid_run)
        print(
            json.dumps(
                {
                    "status": "completed_requires_human_review",
                    "results": ".local/m9/<approval_sha256>/results.json",
                    "voice": ".local/m9/<approval_sha256>/reply.ogg",
                    "whatsapp_messages": 0,
                    "financial_postings": 0,
                }
            )
        )
        return 0
    except Exception as exc:
        # Full provider errors, paths and Pydantic input values may contain private data.
        diagnostic = safe_diagnostic(exc, stage)
        failure = {
            "status": "blocked_or_failed",
            "checked_at_utc": timestamp,
            "diagnostic": diagnostic,
            "automatic_retry": False,
        }
        if stage != "approval_and_live_run":
            failure["live_calls"] = 0
        try:
            directory = directory or private_directory(ROOT)
            write_report(directory, "diagnostics.json", failure)
            if stage != "approval_and_live_run":
                write_report(
                    directory, "preflight.json", {**failure, "blockers": [diagnostic["code"]]}
                )
        except Exception:
            failure["diagnostic_report_saved"] = False
        print(json.dumps(failure))
        return 2
    finally:
        logging.disable(previous_logging_level)


if __name__ == "__main__":
    raise SystemExit(main())
