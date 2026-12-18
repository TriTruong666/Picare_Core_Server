from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.auth import department_groups_for_role, normalize_role
from app.core.config import Settings
from app.core.database import build_session_factory
from app.core.grpc_clients import CoreUserIdentity
from app.main import create_app


@pytest.mark.parametrize(
    ("raw_role", "expected"),
    [
        ("ceo", "ceo"),
        ("CEO", "ceo"),
        ("admin", "admin"),
        ("finance", "finance"),
        ("hr", "hr"),
        ("sale_lead", "sales"),
        ("sale_staff", "sales"),
        ("sales", "sales"),
        ("business_development", "sales"),
        ("ecom_lead", "marketing_ecom"),
        ("ecom_staff", "marketing_ecom"),
        ("ecom", "marketing_ecom"),
        ("marketing", "marketing_ecom"),
        ("admin_brand", "marketing_ecom"),
        ("logistics", "operations"),
        ("warehouse", "operations"),
        ("supply_chain", "operations"),
        ("qc", "operations"),
        ("intern", "intern"),
        ("default", "intern"),
        ("demo", "intern"),
        ("unknown_future_role", "intern"),
        ("", "intern"),
        (None, "intern"),
    ],
)
def test_role_normalizer_full_core_and_hub_matrix(raw_role: str | None, expected: str):
    assert normalize_role(raw_role) == expected
    assert "general" in department_groups_for_role(normalize_role(raw_role))


async def test_missing_credentials_returns_401(api_client: AsyncClient):
    resp = await api_client.get("/api/v1/bots")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "ERR_AI_UNAUTHORIZED"


async def test_dual_auth_supports_bearer_cookie_and_service_token(api_client: AsyncClient):
    # 1. Bearer token (Mobile)
    r_bearer = await api_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer mock:finance:u-fin-1"},
    )
    assert r_bearer.status_code == 200
    assert r_bearer.json()["data"]["user_id"] == "u-fin-1"
    assert r_bearer.json()["data"]["canonical_role"] == "finance"

    # 2. HTTP-only Cookie 'token' (Picare_Hub_Client)
    r_cookie = await api_client.get(
        "/api/v1/auth/me",
        headers={"Cookie": "token=mock:ceo:u-ceo-1"},
    )
    assert r_cookie.status_code == 200
    assert r_cookie.json()["data"]["user_id"] == "u-ceo-1"
    assert r_cookie.json()["data"]["canonical_role"] == "ceo"
    assert r_cookie.json()["data"]["is_playground_admin"] is False

    r_admin_cookie = await api_client.get(
        "/api/v1/auth/me",
        headers={"Cookie": "token=mock:admin:u-admin-1"},
    )
    assert r_admin_cookie.status_code == 200
    assert r_admin_cookie.json()["data"]["canonical_role"] == "admin"
    assert r_admin_cookie.json()["data"]["is_playground_admin"] is True

    # 3. Internal X-Service-Token
    r_svc_bad = await api_client.get(
        "/api/v1/auth/me",
        headers={"X-Service-Token": "wrong-token"},
    )
    assert r_svc_bad.status_code == 401

    r_svc_ok = await api_client.get(
        "/api/v1/auth/me",
        headers={
            "X-Service-Token": "test-service-token-123",
            "X-Act-As-User-Id": "u-hr-9",
            "X-Act-As-Role": "hr",
        },
    )
    assert r_svc_ok.status_code == 200
    assert r_svc_ok.json()["data"]["user_id"] == "u-hr-9"
    assert r_svc_ok.json()["data"]["canonical_role"] == "hr"
    assert r_svc_ok.json()["data"]["auth_method"] == "service_token"


@pytest.mark.parametrize(
    ("raw_role", "expected_bot_ids"),
    [
        ("intern", ["prototype-1", "prototype-3"]),
        ("default", ["prototype-1", "prototype-3"]),
        ("hr", ["prototype-1", "prototype-3"]),
        ("warehouse", ["prototype-1", "prototype-3"]),
        ("finance", ["prototype-1", "prototype-2", "prototype-3"]),
        ("sale_staff", ["prototype-1", "prototype-3", "prototype-4"]),
        ("ecom_lead", ["prototype-1", "prototype-3", "prototype-4"]),
        ("admin", ["prototype-1", "prototype-2", "prototype-3", "prototype-4"]),
        (
            "ceo",
            ["prototype-1", "prototype-2", "prototype-3", "prototype-4", "prototype-5"],
        ),
    ],
)
async def test_list_bots_enforces_strict_rbac_by_role(
    api_client: AsyncClient,
    raw_role: str,
    expected_bot_ids: list[str],
):
    resp = await api_client.get(
        "/api/v1/bots",
        headers={"Authorization": f"Bearer mock:{raw_role}:u-test"},
    )
    assert resp.status_code == 200
    bot_ids = [item["id"] for item in resp.json()["data"]["items"]]
    assert bot_ids == expected_bot_ids


async def test_non_ceo_cannot_access_prototype_5_detail(api_client: AsyncClient):
    for role in ("intern", "hr", "finance", "sale_lead", "admin"):
        resp = await api_client.get(
            "/api/v1/bots/prototype-5",
            headers={"Authorization": f"Bearer mock:{role}:u-{role}"},
        )
        assert resp.status_code == 403, f"Expected 403 for role={role}"
        assert resp.json()["error"]["code"] == "ERR_AI_FORBIDDEN_BOT"

    # CEO gets 200 with active prompt v1
    ceo_resp = await api_client.get(
        "/api/v1/bots/prototype-5",
        headers={"Cookie": "token=mock:ceo:u-ceo"},
    )
    assert ceo_resp.status_code == 200
    detail = ceo_resp.json()["data"]
    assert detail["id"] == "prototype-5"
    assert detail["enable_web_search"] is True
    assert detail["active_prompt"]["version_number"] >= 1
    assert detail["active_prompt"]["status"] == "published"


async def test_playground_role_simulation_security_guard(api_client: AsyncClient):
    # Non-admin cannot simulate roles even on hub_playground channel
    r_intern = await api_client.get(
        "/api/v1/bots?simulate_role=ceo&source_channel=hub_playground",
        headers={"Authorization": "Bearer mock:intern:u-int"},
    )
    assert r_intern.status_code == 403
    assert r_intern.json()["error"]["code"] == "ERR_AI_FORBIDDEN_PLAYGROUND"

    # Non-admin (including CEO) cannot simulate roles or access admin playground routes
    r_ceo_sim = await api_client.get(
        "/api/v1/bots?simulate_role=intern&source_channel=hub_playground",
        headers={"Cookie": "token=mock:ceo:u-ceo"},
    )
    assert r_ceo_sim.status_code == 403
    assert r_ceo_sim.json()["error"]["code"] == "ERR_AI_FORBIDDEN_PLAYGROUND"

    r_ceo_routes = await api_client.get(
        "/api/v1/models/routes",
        headers={"Cookie": "token=mock:ceo:u-ceo"},
    )
    assert r_ceo_routes.status_code == 403
    assert r_ceo_routes.json()["error"]["code"] == "ERR_AI_FORBIDDEN_PLAYGROUND"

    # Demo role is blocked from Hub AI Playground entirely
    r_demo = await api_client.get(
        "/api/v1/bots?source_channel=hub_playground",
        headers={"Cookie": "token=mock:demo:u-demo"},
    )
    assert r_demo.status_code == 403
    assert r_demo.json()["error"]["code"] == "ERR_AI_FORBIDDEN_PLAYGROUND"

    # Admin cannot simulate roles on mobile channel
    r_mobile = await api_client.get(
        "/api/v1/bots?simulate_role=ceo&source_channel=mobile",
        headers={"Cookie": "token=mock:admin:u-adm"},
    )
    assert r_mobile.status_code == 403
    assert r_mobile.json()["error"]["code"] == "ERR_AI_FORBIDDEN_PLAYGROUND"

    # Admin CAN simulate intern on hub_playground and only sees P1 & P3
    r_sim_intern = await api_client.get(
        "/api/v1/bots?simulate_role=intern&source_channel=hub_playground",
        headers={"Cookie": "token=mock:admin:u-adm"},
    )
    assert r_sim_intern.status_code == 200
    assert [b["id"] for b in r_sim_intern.json()["data"]["items"]] == [
        "prototype-1",
        "prototype-3",
    ]

    # Admin CAN simulate ceo on hub_playground to test P5
    r_sim_ceo = await api_client.get(
        "/api/v1/bots/prototype-5?simulate_role=ceo&source_channel=hub_playground",
        headers={"Cookie": "token=mock:admin:u-adm"},
    )
    assert r_sim_ceo.status_code == 200


async def test_grpc_auth_caches_verified_identity_in_redis(
    migrated_test_db_url: str,
    db_engine,
    fake_redis,
):
    class CountingStubVerifier:
        def __init__(self) -> None:
            self.calls = 0

        def channel_state(self) -> str:
            return "READY"

        async def verify_token(self, token: str) -> CoreUserIdentity | None:
            self.calls += 1
            if token == "valid-jwt-xyz":
                return CoreUserIdentity(user_id="u-cached-1", name="Lan", raw_role="sale_staff")
            return None

        async def get_user(self, user_id: str):
            return None

    verifier = CountingStubVerifier()
    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL=migrated_test_db_url,
        AUTH_PROVIDER="grpc",
        STORAGE_PROVIDER="local",
        AUTH_CACHE_TTL_SECONDS=60,
        CORE_AI_SERVICE_TOKEN=SecretStr("test-token"),
    )
    app = create_app(settings=settings, manage_infra=False)
    app.state.db_engine = db_engine
    app.state.db_session_factory = build_session_factory(db_engine)
    app.state.redis = fake_redis
    app.state.auth_verifier = verifier

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer valid-jwt-xyz"})
        r2 = await client.get("/api/v1/auth/me", headers={"Cookie": "token=valid-jwt-xyz"})
        r_bad = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid-jwt"})

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["data"]["canonical_role"] == "sales"
    assert r2.json()["data"]["auth_method"] == "cookie"
    assert verifier.calls == 2  # 1 for valid-jwt-xyz (cached on 2nd call!) + 1 for invalid-jwt
    assert r_bad.status_code == 401
