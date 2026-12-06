"""GET/HMAC checks only; empty signed batches cannot enqueue work or send messages."""

import argparse
import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from whatsapp_assistant.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
PATH = "/api/v1/whatsapp/webhook"


def verify(client, base, settings):
    challenge = "00123456-local-webhook-check"
    query = {
        "hub.mode": "subscribe",
        "hub.verify_token": settings.whatsapp_verify_token.get_secret_value(),
        "hub.challenge": challenge,
    }
    response = client.get(base + PATH, params=query)
    results = {
        "valid_token_status": response.status_code,
        "exact_challenge": response.status_code == 200 and response.text == challenge,
    }
    query["hub.verify_token"] = "intentionally-invalid-verification-token"
    results["invalid_token_status"] = client.get(base + PATH, params=query).status_code
    query["hub.verify_token"] = settings.whatsapp_verify_token.get_secret_value()
    query["hub.mode"] = "invalid-mode"
    results["invalid_mode_status"] = client.get(base + PATH, params=query).status_code
    raw = b'{"object":"whatsapp_business_account","entry":[]}'
    signature = (
        "sha256="
        + hmac.new(
            settings.meta_app_secret.get_secret_value().encode(), raw, hashlib.sha256
        ).hexdigest()
    )
    response = client.post(base + PATH, content=raw, headers={"X-Hub-Signature-256": signature})
    results["valid_hmac_status"] = response.status_code
    try:
        results["empty_batch_no_messages"] = response.json().get("messages") == 0
    except ValueError:
        results["empty_batch_no_messages"] = False
    results["missing_hmac_status"] = client.post(base + PATH, content=raw).status_code
    results["changed_body_status"] = client.post(
        base + PATH, content=raw + b" ", headers={"X-Hub-Signature-256": signature}
    ).status_code
    results["passed"] = (
        results["exact_challenge"]
        and results["invalid_token_status"] == 403
        and results["invalid_mode_status"] == 403
        and results["valid_hmac_status"] == 200
        and results["empty_batch_no_messages"]
        and results["missing_hmac_status"] == 403
        and results["changed_body_status"] == 403
    )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-url", help="Existing authorized Cloudflare HTTPS tunnel origin")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    report = {
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "paid_api_calls": 0,
        "whatsapp_messages": 0,
    }
    try:
        settings = Settings(_env_file=ROOT / ".env")
        if (
            not settings.whatsapp_verify_token.get_secret_value()
            or not settings.meta_app_secret.get_secret_value()
        ):
            raise ValueError("missing_config")
        targets = {"api": "http://127.0.0.1:58038", "gateway": "http://127.0.0.1:58039"}
        if args.public_url:
            url = urlsplit(args.public_url)
            if (
                url.scheme != "https"
                or not url.hostname
                or not url.hostname.endswith(".trycloudflare.com")
                or url.username
                or url.password
                or url.port not in {None, 443}
                or url.path not in {"", "/"}
                or url.query
                or url.fragment
            ):
                raise ValueError("invalid_tunnel_origin")
            targets["public_tunnel"] = args.public_url.rstrip("/")
        with httpx.Client(timeout=20, trust_env=False, follow_redirects=False) as client:
            for name, base in targets.items():
                report[name] = verify(client, base, settings)
        report["passed"] = all(report[name]["passed"] for name in targets)
    except Exception:
        # HTTP exception strings contain full GET URLs and thus the verify token.
        report["passed"] = False
        report["error_code"] = "verification_incomplete_check_connectivity_and_private_settings"
    directory = ROOT / ".local/webhook-env-verification"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (datetime.now(UTC).strftime("results-%Y%m%dT%H%M%S%fZ.json"))).write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
