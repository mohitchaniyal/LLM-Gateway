from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    API_KEY_ENCRYPTION_KEY: str
    SYNC_DB_WRITER: str
    ASYNC_DB_WRITER: str
    SYNC_DB_READER: str
    ASYNC_DB_READER: str

    # Admin API (tenants, keys, vendor config) is protected by this key.
    ADMIN_API_KEY: str

    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "amqp://guest:guest@localhost:5672//"

    # Observability
    OTEL_ENABLED: bool = True
    OTEL_EXPORTER_OTLP_ENDPOINT: str = "http://localhost:4318"
    OTEL_SERVICE_NAME: str = "llm-gateway"
    LOG_LEVEL: str = "INFO"

    # Built React UI (frontend/dist). Defaults to <repo>/frontend/dist.
    UI_DIST_DIR: str | None = None

    # Inference
    PROVIDER_TIMEOUT_SECONDS: float = 120.0
    DEFAULT_MAX_TOKENS: int = 1024
    VIRTUAL_KEY_CACHE_TTL: int = 60

    # Conversations
    CONVERSATION_LOCK_TTL: int = 120
    CONTEXT_SAFETY_MARGIN_TOKENS: int = 512
    # Summarize once unsummarized history passes this share of the window
    SUMMARIZE_THRESHOLD: float = 0.6
    # Most recent messages that are never folded into the summary
    SUMMARY_KEEP_RECENT: int = 6

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
