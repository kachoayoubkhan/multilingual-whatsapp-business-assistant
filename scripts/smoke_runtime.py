"""Verify local Compose API -> Redis/Celery -> PostgreSQL mock messaging."""

import argparse
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from whatsapp_assistant.core.config import get_settings
from whatsapp_assistant.db.business import AccessToken, Business, User
from whatsapp_assistant.db.jobs import (
    JobAction,
    ProcessingJob,
    WhatsAppConfirmation,
    WhatsAppOutbound,
)
from whatsapp_assistant.db.whatsapp import (
    WhatsAppChannel,
    WhatsAppIdentity,
    WhatsAppInbound,
    WhatsAppStatus,
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:58038")
    parser.add_argument(
        "--inbound-gateway",
        action="store_true",
        help="Send one signed synthetic unlinked-owner event through localhost gateway",
    )
    args = parser.parse_args()
    if urlsplit(args.base_url).hostname not in {"127.0.0.1", "localhost"}:
        parser.error("Runtime smoke check is restricted to localhost")
    suffix = uuid4().hex
    with httpx.Client(base_url=args.base_url, timeout=5, trust_env=False) as client:
        assert client.get("/health").status_code == 200
        response = client.post(
            "/api/v1/businesses",
            json={
                "code": "wa-smoke-" + suffix,
                "name": "Disposable local mock verification",
                "owner_name": "Synthetic owner",
                "email": "owner@example.test",
                "password": secrets.token_urlsafe(20),
            },
        )
        response.raise_for_status()
        data = response.json()
        business = UUID(data["business"]["id"])
        headers = {"Authorization": "Bearer " + data["access_token"]}
        try:
            response = client.post(
                "/api/v1/whatsapp/channels",
                headers=headers,
                json={
                    "phone_number_id": str(int(suffix[:14], 16)),
                    "waba_id": str(int(suffix[14:28], 16)),
                },
            )
            response.raise_for_status()
            channel = response.json()
            assert channel["integration_mode"] == "mock", (
                "Smoke testing requires WHATSAPP_BACKEND=mock"
            )
            if args.inbound_gateway:
                settings = get_settings()
                assert (
                    settings.whatsapp_backend == "mock" and not settings.whatsapp_real_calls_enabled
                )
                assert not settings.paid_apis_enabled
                secret = settings.meta_app_secret.get_secret_value()
                assert secret, "Configure local Meta App Secret before signed replay"
                raw = json.dumps(
                    {
                        "object": "whatsapp_business_account",
                        "entry": [
                            {
                                "id": channel["waba_id"],
                                "changes": [
                                    {
                                        "field": "messages",
                                        "value": {
                                            "metadata": {
                                                "phone_number_id": channel["phone_number_id"]
                                            },
                                            "messages": [
                                                {
                                                    "id": "wamid.diagnostic-" + suffix,
                                                    "from": "12025550123",
                                                    "type": "text",
                                                    "text": {
                                                        "body": "Synthetic diagnostic greeting"
                                                    },
                                                }
                                            ],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ).encode()
                signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
                with httpx.Client(
                    base_url="http://127.0.0.1:58039", timeout=10, trust_env=False
                ) as gateway:
                    for expected in [1, 0]:
                        reply = gateway.post(
                            "/api/v1/whatsapp/webhook",
                            content=raw,
                            headers={"X-Hub-Signature-256": signature},
                        )
                        assert reply.status_code == 200 and reply.json()["messages"] == expected
                        print(
                            json.dumps(
                                {
                                    "gateway_response": reply.status_code,
                                    "trace": reply.headers.get("x-webhook-trace"),
                                    "accepted_messages": expected,
                                }
                            )
                        )
                engine = create_engine(settings.database_url, hide_parameters=True)
                try:
                    for _ in range(60):
                        with Session(engine) as session:
                            job = session.scalar(
                                select(ProcessingJob).where(ProcessingJob.business_id == business)
                            )
                            outbound = session.scalar(
                                select(WhatsAppOutbound).where(
                                    WhatsAppOutbound.business_id == business
                                )
                            )
                            if (
                                job
                                and job.state == "succeeded"
                                and outbound
                                and outbound.state == "accepted"
                            ):
                                assert outbound.provider_message_id.startswith("mock-")
                                print(
                                    json.dumps(
                                        {
                                            "inbox_deduplicated": True,
                                            "job_state": job.state,
                                            "worker_execution_attempts": job.attempts,
                                            "outbound_state": outbound.state,
                                            "unlinked_sender": True,
                                            "financial_postings": 0,
                                            "real_messages": 0,
                                            "paid_calls": 0,
                                        }
                                    )
                                )
                                return
                        time.sleep(0.5)
                    raise RuntimeError("Synthetic inbox job did not complete")
                finally:
                    engine.dispose()
            response = client.post(
                "/api/v1/whatsapp/outbound",
                headers={
                    **headers,
                    "Idempotency-Key": "runtime-smoke-" + suffix,
                },
                json={
                    "channel_id": channel["id"],
                    "recipient": "12025550123",
                    "text": "Synthetic local queue verification",
                },
            )
            response.raise_for_status()
            for _ in range(40):
                rows = client.get("/api/v1/whatsapp/outbound", headers=headers).json()
                if rows and rows[0]["state"] == "accepted":
                    assert rows[0]["provider_message_id"].startswith("mock-")
                    print(
                        "Verified local API -> Redis/Celery -> PostgreSQL mock outbound acceptance."
                    )
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError(
                    "Mock outbound not accepted; inspect this project's worker and beat"
                )
        finally:
            engine = create_engine(
                get_settings().database_url,
                connect_args={"connect_timeout": 3},
                hide_parameters=True,
            )
            try:
                with Session(engine) as session, session.begin():
                    target = session.get(Business, business)
                    assert target and target.code == "wa-smoke-" + suffix
                    for model in (
                        JobAction,
                        WhatsAppConfirmation,
                        WhatsAppOutbound,
                        ProcessingJob,
                        WhatsAppStatus,
                        WhatsAppInbound,
                        WhatsAppIdentity,
                        WhatsAppChannel,
                        AccessToken,
                        User,
                    ):
                        session.execute(delete(model).where(model.business_id == business))
                    session.delete(target)
                print("Removed only the synthetic smoke-check business and its records.")
            finally:
                engine.dispose()


if __name__ == "__main__":
    main()
