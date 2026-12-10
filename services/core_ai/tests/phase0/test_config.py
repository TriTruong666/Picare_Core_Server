from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.core.telemetry import redact_sensitive_fields


def test_prod_blocks_mock_auth():
    with pytest.raises(ValidationError, match="AUTH_PROVIDER=mock"):
        Settings(
            ENVIRONMENT="prod",
            AUTH_PROVIDER="mock",
            STORAGE_PROVIDER="grpc",
            CORE_AI_SERVICE_TOKEN=SecretStr("super-strong-prod-secret-token-xyz"),
        )


def test_prod_blocks_missing_or_default_service_token():
    with pytest.raises(ValidationError, match="CORE_AI_SERVICE_TOKEN"):
        Settings(
            ENVIRONMENT="prod",
            AUTH_PROVIDER="grpc",
            STORAGE_PROVIDER="grpc",
            CORE_AI_SERVICE_TOKEN=SecretStr(""),
        )

    with pytest.raises(ValidationError, match="CORE_AI_SERVICE_TOKEN"):
        Settings(
            ENVIRONMENT="staging",
            AUTH_PROVIDER="grpc",
            STORAGE_PROVIDER="grpc",
            CORE_AI_SERVICE_TOKEN=SecretStr("dev-core-ai-service-token-change-in-prod"),
        )


def test_prod_blocks_local_storage_provider():
    with pytest.raises(ValidationError, match="STORAGE_PROVIDER=local"):
        Settings(
            ENVIRONMENT="prod",
            AUTH_PROVIDER="grpc",
            STORAGE_PROVIDER="local",
            CORE_AI_SERVICE_TOKEN=SecretStr("super-strong-prod-secret-token-xyz"),
        )


def test_database_url_must_use_asyncpg():
    with pytest.raises(ValidationError, match="postgresql\\+asyncpg://"):
        Settings(
            ENVIRONMENT="dev",
            DATABASE_URL="postgresql+psycopg2://user:pass@localhost:5432/db",
        )


def test_telemetry_redacts_sensitive_fields_recursively():
    event = {
        "event": "http_request",
        "authorization": "Bearer secret-jwt",
        "cookie": "token=abc123",
        "nested": {
            "gemini_api_key": "AIzaSy-secret",
            "db_password": "secret",
            "safe_field": "visible",
        },
        "items": [{"x_service_token": "tok-1", "name": "ok"}],
    }
    cleaned = redact_sensitive_fields(None, "info", dict(event))
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["cookie"] == "[REDACTED]"
    assert cleaned["nested"]["gemini_api_key"] == "[REDACTED]"
    assert cleaned["nested"]["db_password"] == "[REDACTED]"
    assert cleaned["nested"]["safe_field"] == "visible"
    assert cleaned["items"][0]["x_service_token"] == "[REDACTED]"
    assert cleaned["items"][0]["name"] == "ok"
