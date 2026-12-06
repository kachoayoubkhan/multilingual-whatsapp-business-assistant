import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.base import Base
from whatsapp_assistant.main import create_app


@pytest.fixture(autouse=True)
def forbid_external_http(monkeypatch):
    import httpx

    def blocked(*args, **kwargs):
        raise AssertionError("Automated tests must use MockTransport for all external HTTP")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)


class HealthyRedis:
    def ping(self):
        return True


@pytest.fixture
def client(request):
    if getattr(request, "param", "sqlite") == "postgres":
        yield request.getfixturevalue("postgres_client")
        return
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False, "autocommit": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, record):
        connection.autocommit = True
        connection.execute("PRAGMA foreign_keys=ON")
        connection.autocommit = False

    Base.metadata.create_all(engine)
    app = create_app(Settings(_env_file=None, app_env="test"))
    with TestClient(app) as client:
        # Real local clients are lazy and never connected; replace them with test resources.
        app.state.engine = engine
        app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
        app.state.redis = HealthyRedis()
        yield client
    engine.dispose()


@pytest.fixture
def session(client):
    with Session(client.app.state.engine) as session:
        yield session


@pytest.fixture
def tenant_factory(client):
    from uuid import uuid4

    def create(**changes):
        payload = {
            "code": f"shop-{uuid4().hex[:12]}",
            "name": "Test business",
            "currency": "PKR",
            "owner_name": "Owner",
            "email": "owner@example.test",
            "password": "test-password-123!",
            **changes,
        }
        response = client.post("/api/v1/businesses", json=payload)
        assert response.status_code == 201, response.text
        data = response.json()
        return data, {"Authorization": f"Bearer {data['access_token']}"}

    return create


@pytest.fixture
def tenant(tenant_factory):
    return tenant_factory()


@pytest.fixture
def wa_channel(client, tenant):
    from pydantic import SecretStr

    client.app.state.settings.meta_app_secret = SecretStr("synthetic-app-secret")
    client.app.state.settings.whatsapp_verify_token = SecretStr("synthetic-verify-token")
    response = client.post(
        "/api/v1/whatsapp/channels",
        headers=tenant[1],
        json={"phone_number_id": "123456789", "waba_id": "987654321"},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def postgres_client():
    """Migrate a fresh, uniquely owned schema in this project's local DB; always clean it up."""
    import os
    from uuid import uuid4

    from alembic import command
    from alembic.config import Config
    from sqlalchemy.schema import CreateSchema, DropSchema

    if os.getenv("RUN_INTEGRATION") != "1":
        pytest.skip("Set RUN_INTEGRATION=1 for disposable-schema PostgreSQL tests")
    settings = Settings()
    schema = "test_milestones_" + uuid4().hex
    admin = create_engine(settings.database_url, connect_args={"connect_timeout": 3})
    engine = None
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
    except SQLAlchemyError:
        admin.dispose()
        pytest.fail(
            "This project's local PostgreSQL is unavailable; restore Docker first", pytrace=False
        )
    try:
        engine = create_engine(
            settings.database_url,
            connect_args={
                "connect_timeout": 3,
                "options": f"-csearch_path={schema}",
            },
        )
        with engine.begin() as connection:
            config = Config("alembic.ini")
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        app = create_app(settings.model_copy(update={"app_env": "test"}))
        with TestClient(app) as test_client:
            app.state.engine = engine
            app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
            app.state.redis = HealthyRedis()
            yield test_client
    finally:
        if engine is not None:
            engine.dispose()
        with admin.begin() as connection:
            # schema is generated above, never supplied from configuration or user input.
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()
