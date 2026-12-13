import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]
_ENV_FILES: tuple[Path, ...] = tuple(
    p
    for p in (
        (BASE_DIR.parents[1] / ".env.development") if len(BASE_DIR.parents) > 1 else None,
        BASE_DIR / ".env",
        BASE_DIR / ".env.local",
    )
    if p is not None
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Picare Core AI"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: Literal["dev", "test", "staging", "prod"] = "dev"
    LOG_LEVEL: str = "INFO"

    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = Field(default=8020, ge=1, le=65535)
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:1905"

    # Dedicated AI PostgreSQL (pgvector/pgvector:pg16)
    DATABASE_URL: str = (
        "postgresql+asyncpg://picare_ai:picare_ai_dev_pass@127.0.0.1:5438/picare_ai_db"
    )
    DATABASE_POOL_SIZE: int = Field(default=15, ge=1, le=100)
    DATABASE_MAX_OVERFLOW: int = Field(default=25, ge=0, le=100)
    DATABASE_POOL_TIMEOUT_SECONDS: int = Field(default=30, ge=1, le=120)

    # Dedicated AI Redis (Working Memory, Auth Cache, ARQ Queue, SSE Pub/Sub)
    REDIS_URL: str = "redis://:picare_ai_redis_pass@127.0.0.1:6386/0"
    REDIS_MAX_CONNECTIONS: int = Field(default=100, ge=10, le=1000)
    CORE_EVENT_BUS_REDIS_URL: str = ""

    # Dual Auth & Service Security
    AUTH_PROVIDER: Literal["grpc", "mock"] = "grpc"
    AUTH_GRPC_TARGET: str = "127.0.0.1:50051"
    AUTH_GRPC_TIMEOUT_SECONDS: float = Field(default=2.0, gt=0, le=30.0)
    AUTH_GRPC_RETRY_COUNT: int = Field(default=1, ge=0, le=3)
    AUTH_CACHE_TTL_SECONDS: int = Field(default=60, ge=5, le=600)
    AUTH_STALE_GRACE_TTL_SECONDS: int = Field(default=300, ge=0, le=1800)
    CORE_AI_SERVICE_TOKEN: SecretStr = SecretStr("")

    # Picare Core S3 gRPC (Anti-403 Private S3)
    STORAGE_PROVIDER: Literal["grpc", "local"] = "grpc"
    STORAGE_GRPC_TARGET: str = "127.0.0.1:50051"
    STORAGE_GRPC_SERVICE_TOKEN: SecretStr = SecretStr("")
    STORAGE_GRPC_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0, le=120.0)
    STORAGE_GRPC_UPLOAD_TIMEOUT_SECONDS: float = Field(default=120.0, gt=0, le=600.0)
    STORAGE_GRPC_POLL_INTERVAL_SECONDS: float = Field(default=0.5, gt=0, le=10.0)
    STORAGE_GRPC_MAX_MESSAGE_MB: int = Field(default=64, ge=1, le=512)
    STORAGE_DOCUMENT_FOLDER: str = "picare-intelligent/core-ai/knowledge"
    STORAGE_FALLBACK_LOCAL: bool = True
    LOCAL_STORAGE_DIR: Path = BASE_DIR / "data" / "local_storage"
    PICARE_CORE_CLIENT_ID: str = ""

    # Core OCR Service (Local-only scanned PDF fallback)
    CORE_OCR_URL: str = "http://127.0.0.1:8010"
    CORE_OCR_SERVICE_TOKEN: SecretStr = SecretStr("")

    # Picare Office Server HTTP API (authorized user-scoped Pinote & Meeting actions)
    OFFICE_API_URL: str = "http://127.0.0.1:1215"

    # AI Provider Secrets (referenced via ai_model_routes.secret_env_key)
    GEMINI_API_KEY: SecretStr = SecretStr("")
    GOOGLE_GEMINI_API_KEY: SecretStr = SecretStr("")
    GEMINI_USE_VERTEXAI: bool = False
    OPENAI_API_KEY: SecretStr = SecretStr("")
    JINA_API_KEY: SecretStr = SecretStr("")
    COHERE_API_KEY: SecretStr = SecretStr("")
    LOCAL_VLLM_API_KEY: SecretStr = SecretStr("")

    # Chat Rate Limiting (per user_id per minute)
    CHAT_RATE_LIMIT_PER_MINUTE: int = Field(default=30, ge=1, le=1000)
    PLAYGROUND_RATE_LIMIT_PER_MINUTE: int = Field(default=60, ge=1, le=2000)

    # Read-Only Enterprise Databases (OMS, SFA, WMS, Office, Core)
    OMS_DATABASE_URL: str = ""
    SFA_DATABASE_URL: str = ""
    WMS_DATABASE_URL: str = ""
    OFFICE_DATABASE_URL: str = ""
    CORE_DATABASE_URL: str = ""
    EXTERNAL_DB_STATEMENT_TIMEOUT_MS: int = Field(default=5000, ge=500, le=30000)
    EXTERNAL_DB_POOL_SIZE: int = Field(default=4, ge=1, le=50)
    EXTERNAL_DB_MAX_OVERFLOW: int = Field(default=4, ge=0, le=50)
    EXTERNAL_DB_POOL_TIMEOUT_SECONDS: int = Field(default=8, ge=1, le=60)
    EXTERNAL_DB_CACHE_FRESH_TTL_SECONDS: int = Field(default=45, ge=0, le=600)
    EXTERNAL_DB_CACHE_STALE_TTL_SECONDS: int = Field(default=600, ge=0, le=3600)

    # Streaming Resilience, Heartbeat & Concurrency Bulkhead
    LLM_CHUNK_IDLE_TIMEOUT_SECONDS: float = Field(default=25.0, ge=5.0, le=120.0)
    SSE_HEARTBEAT_INTERVAL_SECONDS: float = Field(default=10.0, ge=3.0, le=60.0)
    SSE_MAX_CONCURRENT_STREAMS: int = Field(default=150, ge=10, le=2000)
    SSE_QUEUE_WAIT_TIMEOUT_SECONDS: float = Field(default=20.0, ge=2.0, le=120.0)

    def resolve_secret(self, env_key: str | None) -> str:
        """Resolve a provider secret by env key name with Gemini alias fallback."""
        if not env_key:
            return ""
        candidates = [env_key]
        if env_key == "GEMINI_API_KEY":
            candidates.append("GOOGLE_GEMINI_API_KEY")
        elif env_key == "GOOGLE_GEMINI_API_KEY":
            candidates.append("GEMINI_API_KEY")

        for key in candidates:
            env_val = os.environ.get(key, "").strip()
            if env_val:
                return env_val
            attr = getattr(self, key, None)
            if isinstance(attr, SecretStr):
                val = attr.get_secret_value().strip()
                if val:
                    return val
            elif isinstance(attr, str) and attr.strip():
                return attr.strip()
        return ""

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "prod"

    @field_validator("LOCAL_STORAGE_DIR")
    @classmethod
    def resolve_local_storage_dir(cls, value: Path) -> Path:
        return value if value.is_absolute() else (BASE_DIR / value).resolve()

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_async_database_url(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg:// async driver")
        return value

    @model_validator(mode="after")
    def enforce_environment_guardrails(self) -> "Settings":
        if self.ENVIRONMENT == "prod" and self.AUTH_PROVIDER == "mock":
            raise ValueError("AUTH_PROVIDER=mock is strictly forbidden when ENVIRONMENT=prod")

        if self.ENVIRONMENT in {"staging", "prod"}:
            token = self.CORE_AI_SERVICE_TOKEN.get_secret_value().strip()
            if not token or token == "dev-core-ai-service-token-change-in-prod":
                raise ValueError(
                    "CORE_AI_SERVICE_TOKEN must be configured with a strong secret in staging/prod"
                )
            if self.STORAGE_PROVIDER == "local":
                raise ValueError("STORAGE_PROVIDER=local is forbidden in staging/prod")

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
