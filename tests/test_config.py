import pytest
from pydantic import ValidationError

from whatsapp_assistant.core.config import Settings


@pytest.mark.parametrize("backend", ["ai_backend", "whatsapp_backend"])
def test_live_providers_cannot_be_enabled(backend):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{backend: "live"})


def test_secrets_are_redacted_and_urls_encoded():
    settings = Settings(_env_file=None, postgres_password="p@ss/word", redis_password="r@ss/")
    assert "p@ss/word" not in repr(settings)
    assert settings.database_url.password == "p@ss/word"
    assert "r%40ss%2F" in settings.redis_url
