from uuid import uuid4

from kombu.exceptions import OperationalError
from sqlalchemy.exc import SQLAlchemyError

from whatsapp_assistant import worker


def test_celery_ack_retry_and_namespace_configuration():
    config = worker.celery_app.conf
    assert config.task_acks_late and config.task_reject_on_worker_lost
    assert config.worker_prefetch_multiplier == 1
    assert config.task_ignore_result
    assert config.accept_content == ["json"]
    assert config.task_default_queue.startswith(worker.settings.compose_project_name)
    assert config.broker_transport_options["global_keyprefix"].startswith(
        worker.settings.compose_project_name
    )


def test_broker_unavailable_is_deferred_not_webhook_loss(monkeypatch):
    def unavailable(**kwargs):
        raise OperationalError("sensitive broker URL must not reach logs")

    monkeypatch.setattr(worker.drain_business, "apply_async", unavailable)
    assert worker.dispatch_business(uuid4()) is False


def test_drain_uses_durable_services_and_closes_engine(monkeypatch):
    calls = []

    class FakeEngine:
        def dispose(self):
            calls.append("disposed")

    monkeypatch.setattr(worker, "database_engine", FakeEngine)
    monkeypatch.setattr(
        worker, "process_inbound", lambda *args: calls.append("inbound") or "succeeded"
    )
    monkeypatch.setattr(
        worker, "process_outbound", lambda *args: calls.append("outbound") or "accepted"
    )
    assert worker.drain_business.run(str(uuid4())) == {
        "inbound": "succeeded",
        "outbound": "accepted",
    }
    assert calls == ["inbound", "outbound", "disposed"]


def test_database_failure_retry_does_not_expose_error(monkeypatch):
    import pytest

    class FakeEngine:
        def dispose(self):
            pass

    def fail(*args):
        raise SQLAlchemyError("sensitive SQL and credentials")

    class Retried(Exception):
        pass

    def retry(**kwargs):
        assert str(kwargs["exc"]) == "local_database_unavailable"
        assert kwargs["countdown"] == 2
        raise Retried()

    monkeypatch.setattr(worker, "database_engine", FakeEngine)
    monkeypatch.setattr(worker, "process_inbound", fail)
    monkeypatch.setattr(worker.drain_business, "retry", retry)
    with pytest.raises(Retried):
        worker.drain_business.run(str(uuid4()))


def test_recovery_database_failure_is_sanitized(monkeypatch):
    class Unavailable:
        def connect(self):
            raise SQLAlchemyError("private database connection")

        def dispose(self):
            pass

    monkeypatch.setattr(worker, "database_engine", Unavailable)
    assert worker.recover_pending.run() == 0
