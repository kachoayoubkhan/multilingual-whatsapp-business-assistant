import os

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import text

from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="Set RUN_INTEGRATION=1"),
]


def test_local_services_and_migration():
    # Read-only: never creates, drops, flushes, or truncates service data.
    with TestClient(create_app(Settings())) as client:
        response = client.get("/health")
        assert response.status_code == 200, response.text
        with client.app.state.engine.connect() as connection:
            expected = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == expected
