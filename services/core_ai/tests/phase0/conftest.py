from __future__ import annotations

import os
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import fakeredis.aioredis
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.database import build_async_engine, build_session_factory
from app.main import create_app
from app.scripts.seed_defaults import seed_all

SERVICE_DIR = Path(__file__).resolve().parents[2]
TEST_DB_HOST = os.environ.get("AI_TEST_DB_HOST", "127.0.0.1")
TEST_DB_PORT = int(os.environ.get("AI_TEST_DB_PORT", "5438"))
TEST_DB_USER = os.environ.get("AI_TEST_DB_USER", "picare_ai")
TEST_DB_PASSWORD = os.environ.get("AI_TEST_DB_PASSWORD", "picare_ai_dev_pass")
TEST_DB_NAME = os.environ.get("AI_TEST_DB_NAME", "picare_ai_test")
TEST_DATABASE_URL = (
    f"postgresql+asyncpg://{TEST_DB_USER}:{TEST_DB_PASSWORD}"
    f"@{TEST_DB_HOST}:{TEST_DB_PORT}/{TEST_DB_NAME}"
)


async def _ensure_test_database() -> None:
    conn = await asyncpg.connect(
        host=TEST_DB_HOST,
        port=TEST_DB_PORT,
        user=TEST_DB_USER,
        password=TEST_DB_PASSWORD,
        database="postgres",
    )
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            TEST_DB_NAME,
        )
        if not exists:
            await conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def migrated_test_db_url() -> str:
    """Create isolated picare_ai_test DB, run Alembic upgrade head, and seed defaults."""
    import asyncio

    asyncio.run(_ensure_test_database())
    env = {
        **os.environ,
        "ENVIRONMENT": "test",
        "DATABASE_URL": TEST_DATABASE_URL,
        "AUTH_PROVIDER": "mock",
        "STORAGE_PROVIDER": "local",
    }
    subprocess.run(
        ["alembic", "-x", f"db_url={TEST_DATABASE_URL}", "upgrade", "head"],
        cwd=str(SERVICE_DIR),
        env=env,
        check=True,
    )

    async def _seed() -> None:
        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL=TEST_DATABASE_URL,
            AUTH_PROVIDER="mock",
            STORAGE_PROVIDER="local",
            CORE_AI_SERVICE_TOKEN=SecretStr("test-service-token-123"),
        )
        engine = build_async_engine(settings)
        factory = build_session_factory(engine)
        try:
            async with factory() as session:
                await seed_all(session)
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    return TEST_DATABASE_URL


@pytest_asyncio.fixture
async def db_engine(migrated_test_db_url: str):
    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL=migrated_test_db_url,
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        CORE_AI_SERVICE_TOKEN=SecretStr("test-service-token-123"),
    )
    engine = build_async_engine(settings)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine):
    factory = build_session_factory(db_engine)
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def fake_redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def api_client(
    migrated_test_db_url: str,
    db_engine,
    fake_redis,
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL=migrated_test_db_url,
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        LOCAL_STORAGE_DIR=tmp_path / "storage",
        CORE_AI_SERVICE_TOKEN=SecretStr("test-service-token-123"),
    )
    app = create_app(settings=settings, manage_infra=False)
    app.state.db_engine = db_engine
    app.state.db_session_factory = build_session_factory(db_engine)
    app.state.redis = fake_redis
    app.state.auth_verifier = None

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
