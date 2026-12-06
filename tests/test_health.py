import pytest
from redis.exceptions import ConnectionError
from sqlalchemy import create_engine


def test_liveness(client):
    assert client.get("/health/live").json() == {"status": "ok"}


def test_readiness(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


@pytest.mark.parametrize("failure", [False, ConnectionError("private connection details")])
def test_redis_failure_is_sanitized(client, failure):
    class UnavailableRedis:
        def ping(self):
            if isinstance(failure, Exception):
                raise failure
            return failure

    client.app.state.redis = UnavailableRedis()
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "unavailable"
    assert "private" not in response.text
    assert client.get("/health/live").status_code == 200


def test_unmigrated_database_is_not_ready(client):
    engine = create_engine("sqlite://")
    client.app.state.engine = engine
    try:
        response = client.get("/health")
        assert response.status_code == 503
        assert response.json()["checks"]["postgres"] == "unavailable"
    finally:
        engine.dispose()
