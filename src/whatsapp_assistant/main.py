import re
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from whatsapp_assistant.api import (
    assistant,
    auth,
    business,
    finance,
    health,
    inventory,
    jobs,
    messages,
    whatsapp,
)
from whatsapp_assistant.core.config import Settings, get_settings
from whatsapp_assistant.core.logging import configure_logging, log_webhook
from whatsapp_assistant.services.common import DomainError


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 3},
            hide_parameters=True,
        )
        redis = Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=2,
            socket_timeout=2,
            decode_responses=True,
        )
        app.state.engine = engine
        app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
        app.state.redis = redis
        try:
            yield
        finally:
            redis.close()
            engine.dispose()

    app = FastAPI(
        title="Multilingual WhatsApp Business Assistant (Local Mock)",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings

    @app.middleware("http")
    async def webhook_trace(request, call_next):
        if request.url.path != "/api/v1/whatsapp/webhook":
            return await call_next(request)
        proposed = request.headers.get("X-Webhook-Trace", "")
        request.state.webhook_trace = (
            proposed if re.fullmatch(r"[a-f0-9]{32}", proposed) else uuid4().hex
        )
        log_webhook(
            "api_received",
            trace=request.state.webhook_trace,
            kind=request.method if request.method in {"GET", "POST"} else "other",
        )
        response = await call_next(request)
        log_webhook("api_response", trace=request.state.webhook_trace, status=response.status_code)
        response.headers["X-Webhook-Trace"] = request.state.webhook_trace
        return response

    if settings.app_env == "test":
        app.state.dispatch_business = lambda business_id: False
    else:

        def dispatch(business_id):
            from whatsapp_assistant.worker import dispatch_business

            return dispatch_business(business_id)

        app.state.dispatch_business = dispatch

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable"})

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    app.include_router(health.router)
    app.include_router(messages.router)
    app.include_router(auth.router)
    app.include_router(business.router)
    app.include_router(inventory.router)
    app.include_router(finance.router)
    app.include_router(whatsapp.router)
    app.include_router(jobs.router)
    app.include_router(assistant.router)
    return app


app = create_app()
