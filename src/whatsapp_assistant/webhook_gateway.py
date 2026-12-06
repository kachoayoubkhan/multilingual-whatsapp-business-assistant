"""Loopback-only tunnel origin. Forward precisely the webhook, never developer APIs."""

from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response

from whatsapp_assistant.core.logging import configure_logging, log_webhook

WEBHOOK_PATH = "/api/v1/whatsapp/webhook"
BODY_LIMIT = 1024 * 1024


def create_gateway(*, upstream_port=58038, transport=None):
    configure_logging()
    if not isinstance(upstream_port, int) or not 1024 <= upstream_port <= 65535:
        raise ValueError("Invalid loopback upstream port")

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{upstream_port}",
            transport=transport,
            timeout=httpx.Timeout(20, connect=3),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            app.state.upstream = client
            yield

    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )

    @app.middleware("http")
    async def allowlist(request, call_next):
        request.state.trace = uuid4().hex
        log_webhook(
            "gateway_received",
            trace=request.state.trace,
            kind=request.method if request.method in {"GET", "POST"} else "other",
        )
        response = await checked(request, call_next)
        log_webhook("gateway_response", trace=request.state.trace, status=response.status_code)
        response.headers["X-Webhook-Trace"] = request.state.trace
        return response

    async def checked(request, call_next):
        if (
            request.scope.get("raw_path") != WEBHOOK_PATH.encode()
            or request.url.path != WEBHOOK_PATH
        ):
            return Response(status_code=404)
        if request.method not in {"GET", "POST"}:
            return Response(status_code=405)
        if len(request.scope.get("query_string", b"")) > 4096:
            return Response(status_code=414)
        return await call_next(request)

    @app.api_route(WEBHOOK_PATH, methods=["GET", "POST"])
    async def forward(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > BODY_LIMIT:
                return Response(status_code=413)
        headers = {
            name: request.headers[name]
            for name in ["content-type", "x-hub-signature-256"]
            if name in request.headers
        }
        headers["X-Webhook-Trace"] = request.state.trace
        # Never trust forwarded host, target URLs, Authorization, cookies or arbitrary paths.
        try:
            async with request.app.state.upstream.stream(
                request.method,
                WEBHOOK_PATH,
                params=request.query_params.multi_items(),
                content=bytes(body),
                headers=headers,
            ) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > BODY_LIMIT:
                        return Response(status_code=502)
                if response.status_code not in {200, 400, 403, 413, 422, 503}:
                    return Response(status_code=502)
                return Response(
                    bytes(content),
                    status_code=response.status_code,
                    media_type=response.headers.get("content-type", "application/json"),
                    headers={"Cache-Control": "no-store"},
                )
        except httpx.HTTPError:
            log_webhook("gateway_response", trace=request.state.trace, code="upstream_unavailable")
            return Response(status_code=503)

    return app
