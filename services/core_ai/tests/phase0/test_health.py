from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app


async def test_health_live_returns_envelope_and_request_id(api_client: AsyncClient):
    custom_req_id = "0123456789abcdef0123456789abcdef"
    resp = await api_client.get("/health/live", headers={"X-Request-ID": custom_req_id})
    assert resp.status_code == 200
    assert resp.headers["x-request-id"] == custom_req_id

    body = resp.json()
    assert body["success"] is True
    assert body["request_id"] == custom_req_id
    assert body["data"]["status"] == "alive"


async def test_health_ready_ok_when_db_and_redis_healthy(api_client: AsyncClient):
    resp = await api_client.get("/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["ready"] is True
    assert body["data"]["checks"]["database"]["ok"] is True
    assert body["data"]["checks"]["redis"]["ok"] is True


async def test_health_ready_returns_503_when_dependency_uninitialized():
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        CORE_AI_SERVICE_TOKEN=SecretStr("test-token"),
    )
    app = create_app(settings=settings, manage_infra=False)
    app.state.db_engine = None
    app.state.redis = None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health/ready")

    assert resp.status_code == 503
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "ERR_AI_PROVIDER_UNAVAILABLE"


async def test_production_hides_swagger_docs():
    settings = Settings(
        ENVIRONMENT="prod",
        AUTH_PROVIDER="grpc",
        STORAGE_PROVIDER="grpc",
        CORE_AI_SERVICE_TOKEN=SecretStr("super-strong-prod-token-999"),
    )
    app = create_app(settings=settings, manage_infra=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
