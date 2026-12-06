import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from test_jobs import business_id, incoming, setup_sale_review
from test_whatsapp import payload

from whatsapp_assistant import worker
from whatsapp_assistant.db.finance import JournalEntry
from whatsapp_assistant.db.jobs import ProcessingJob, WhatsAppOutbound
from whatsapp_assistant.db.whatsapp import WhatsAppInbound
from whatsapp_assistant.services.outbox import add_job
from whatsapp_assistant.services.processing import process_inbound
from whatsapp_assistant.services.webhooks import receive_webhook

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize("client", ["postgres"], indirect=True),
]


def test_concurrent_webhook_delivery_unique_inbox_job(client, tenant, wa_channel):
    barrier = Barrier(2)
    raw = json.dumps(payload()).encode()

    def receive(_):
        with client.app.state.session_factory() as session:
            barrier.wait(timeout=10)
            return receive_webhook(session, raw, on_message=add_job)["accepted"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(receive, [1, 2])) == [0, 1]
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppInbound)) == 1
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        inbound = session.scalar(select(WhatsAppInbound))
        duplicate = WhatsAppInbound(
            business_id=inbound.business_id,
            channel_id=inbound.channel_id,
            provider_message_id=inbound.provider_message_id,
            sender=inbound.sender,
            kind="text",
            text="Duplicate",
        )
        session.add(duplicate)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_concurrent_workers_cannot_duplicate_financial_confirmation(client, tenant, wa_channel):
    _, _, nonce = setup_sale_review(client, tenant, wa_channel)
    incoming(client, text="CONFIRM " + nonce)
    barrier = Barrier(2)

    def run(_):
        barrier.wait(timeout=10)
        return process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, [1, 2]))
    assert "succeeded" in outcomes
    assert all(outcome in {"idle", "succeeded"} for outcome in outcomes)
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(JournalEntry)) == 2
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 2


def test_recovery_rediscovers_pending_jobs_after_worker_restart(
    client, tenant, wa_channel, monkeypatch
):
    incoming(client)
    dispatched = []
    monkeypatch.setattr(worker, "database_engine", lambda: client.app.state.engine)
    monkeypatch.setattr(worker, "dispatch_business", lambda value: dispatched.append(value))
    assert worker.recover_pending.run() == 1
    assert dispatched == [UUID(tenant[0]["business"]["id"])]
    assert (
        process_inbound(
            client.app.state.session_factory, business_id(tenant), client.app.state.settings
        )
        == "succeeded"
    )
