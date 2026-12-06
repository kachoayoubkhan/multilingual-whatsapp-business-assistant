from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

router = APIRouter(tags=["health"])


@router.get("/health/live")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health")
def readiness(request: Request) -> JSONResponse:
    checks = {"postgres": "ok", "redis": "ok"}
    try:
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            # Ensure migrations have run, as well as database connectivity.
            connection.execute(text("SELECT id FROM messages LIMIT 0"))
    except SQLAlchemyError:
        checks["postgres"] = "unavailable"
    try:
        if not request.app.state.redis.ping():
            checks["redis"] = "unavailable"
    except RedisError:
        checks["redis"] = "unavailable"
    ready = all(value == "ok" for value in checks.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ok" if ready else "degraded", "checks": checks},
    )
