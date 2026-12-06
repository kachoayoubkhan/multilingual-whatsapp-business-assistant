from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["local", "test"] = "local"
    app_port: int = Field(default=58037, ge=1024, le=65535)
    postgres_port: int = Field(default=55437, ge=1024, le=65535)
    postgres_db: str = "wa_assistant"
    postgres_user: str = "wa_local"
    postgres_password: SecretStr = SecretStr("")
    redis_port: int = Field(default=56387, ge=1024, le=65535)
    redis_password: SecretStr = SecretStr("")
    ai_backend: Literal["mock"] = "mock"
    whatsapp_backend: Literal["mock", "real"] = "mock"
    whatsapp_real_calls_enabled: bool = False
    whatsapp_graph_api_version: str = Field(default="v23.0", pattern=r"^v[1-9][0-9]\.0$")
    whatsapp_access_token: SecretStr = SecretStr("")
    whatsapp_verify_token: SecretStr = SecretStr("")
    meta_app_secret: SecretStr = SecretStr("")
    postgres_host: Literal["127.0.0.1", "localhost", "postgres"] = "127.0.0.1"
    redis_host: Literal["127.0.0.1", "localhost", "redis"] = "127.0.0.1"
    compose_project_name: str = Field(default="wa-assignment3-local", pattern=r"^[a-z0-9_-]+$")
    media_max_bytes: int = Field(default=16 * 1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    audio_max_seconds: int = Field(default=120, ge=1, le=300)
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"
    stt_provider: Literal["mock", "elevenlabs", "openai"] = "mock"
    extraction_provider: Literal["mock", "openai"] = "mock"
    tts_provider: Literal["mock", "elevenlabs", "openai"] = "mock"
    paid_apis_enabled: bool = False
    openai_api_key: SecretStr = SecretStr("")
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_stt_model: str = "scribe_v3"
    openai_stt_model: str = "gpt-transcribe"
    openai_extraction_model: str = "gpt-4.1-mini"
    elevenlabs_tts_model: str = "eleven_v3"
    elevenlabs_voice_id: str = Field(default="", pattern=r"^[A-Za-z0-9_-]*$")
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "coral"
    voice_replies_enabled: bool = False
    stt_language_probability_min: float = Field(default=0.8, ge=0, le=1)
    paid_daily_call_limit: int = Field(default=20, ge=0, le=10000)
    paid_daily_budget_usd: Decimal = Field(default=Decimal("1.00"), ge=0, le=100)
    stt_reserve_usd_per_minute: Decimal = Field(default=Decimal("0.05"), gt=0, le=10)
    extraction_reserve_usd: Decimal = Field(default=Decimal("0.05"), gt=0, le=10)
    tts_reserve_usd_per_1000_chars: Decimal = Field(default=Decimal("0.10"), gt=0, le=10)
    extraction_max_input_chars: int = Field(default=8000, ge=256, le=16000)
    extraction_max_output_tokens: int = Field(default=1500, ge=256, le=3000)
    tts_max_chars: int = Field(default=2000, ge=100, le=4000)
    provider_timeout_seconds: int = Field(default=20, ge=1, le=30)

    @field_validator("whatsapp_backend", mode="before")
    @classmethod
    def normalize_mode(cls, value):
        return value.lower() if isinstance(value, str) else value

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def redis_url(self) -> str:
        password = quote(self.redis_password.get_secret_value(), safe="")
        return f"redis://:{password}@{self.redis_host}:{self.redis_port}/0"

    @property
    def broker_url(self) -> str:
        return self.redis_url.rsplit("/", 1)[0] + "/1"


@lru_cache
def get_settings() -> Settings:
    return Settings()
