"""Redis dispatch signals; PostgreSQL remains authoritative for work and recovery."""

from uuid import UUID

from celery import Celery
from kombu.exceptions import OperationalError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from whatsapp_assistant.core.config import get_settings
from whatsapp_assistant.core.logging import configure_logging, log_event, log_webhook
from whatsapp_assistant.db.jobs import ProcessingJob, WhatsAppOutbound
from whatsapp_assistant.services.processing import process_inbound, process_outbound

settings = get_settings()
queue_name = settings.compose_project_name + "-whatsapp"
celery_app = Celery("whatsapp_assistant", broker=settings.broker_url)
celery_app.conf.update(
    task_default_queue=queue_name,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_connection_timeout=2,
    broker_transport_options={
        "visibility_timeout": 360,
        "global_keyprefix": settings.compose_project_name + ":",
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
    },
    task_publish_retry=False,
    worker_hijack_root_logger=False,
    beat_schedule={"recover-durable-work": {"task": "whatsapp.recover", "schedule": 5.0}},
)


def database_engine():
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 3},
    )


def dispatch_business(business_id):
    """Best effort after commit; beat re-discovers rows even if Redis is unavailable."""
    try:
        drain_business.apply_async(args=[str(business_id)], retry=False)
        log_webhook("queue", code="enqueued")
        return True
    except (OperationalError, ConnectionError, OSError):
        log_event("dispatch_deferred", business_id=business_id, code="broker_unavailable")
        return False


@celery_app.task(
    name="whatsapp.drain", bind=True, max_retries=3, soft_time_limit=280, time_limit=285
)
def drain_business(self, business_id):
    configure_logging()
    engine = database_engine()
    try:
        factory = sessionmaker(engine, expire_on_commit=False)
        inbound = process_inbound(factory, UUID(business_id), settings)
        outbound = process_outbound(factory, UUID(business_id), settings)
        if inbound != "idle" or outbound != "idle":
            log_webhook("worker_result", code=inbound)
            log_webhook("worker_result", code=outbound)
        return {"inbound": inbound, "outbound": outbound}
    except SQLAlchemyError:
        log_event("worker_database_unavailable", business_id=business_id)
        # No SQL, credentials or provider payload is passed to Celery's exception logger.
        raise self.retry(
            exc=RuntimeError("local_database_unavailable"),
            countdown=min(2 ** (self.request.retries + 1), 60),
        ) from None
    finally:
        engine.dispose()


@celery_app.task(name="whatsapp.recover")
def recover_pending():
    configure_logging()
    engine = database_engine()
    try:
        with engine.connect() as connection:
            inbound = select(ProcessingJob.business_id).where(
                ProcessingJob.state.in_(["pending", "retry", "running"]),
            )
            outbound = select(WhatsAppOutbound.business_id).where(
                WhatsAppOutbound.state.in_(["pending", "retry", "running"]),
            )
            businesses = connection.scalars(inbound.union(outbound)).all()
        for business_id in businesses:
            dispatch_business(business_id)
        return len(businesses)
    except SQLAlchemyError:
        log_event("recovery_deferred", code="database_unavailable")
        return 0
    finally:
        engine.dispose()
