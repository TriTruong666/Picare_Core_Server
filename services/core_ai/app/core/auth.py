from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, Request
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.grpc_clients import AuthServiceTransientError, AuthVerifier, CoreUserIdentity
from app.core.response import ApiError
from app.core.telemetry import get_logger
from app.models.bot import AiBot

logger = get_logger("core_ai.auth")

CanonicalRole = Literal[
    "ceo",
    "admin",
    "finance",
    "hr",
    "sales",
    "marketing_ecom",
    "operations",
    "intern",
]

PLAYGROUND_ADMIN_ROLES: frozenset[str] = frozenset({"admin"})

# Maps every raw role from Picare_Core_Server (role.enum.js) & Picare_Hub_Client (User.ts)
_RAW_ROLE_TO_CANONICAL: dict[str, CanonicalRole] = {
    "ceo": "ceo",
    "admin": "admin",
    "finance": "finance",
    "hr": "hr",
    "sale_lead": "sales",
    "sale_staff": "sales",
    "sales": "sales",
    "business_development": "sales",
    "marketing_ecom": "marketing_ecom",
    "ecom_lead": "marketing_ecom",
    "ecom_staff": "marketing_ecom",
    "ecom": "marketing_ecom",
    "ecommerce": "marketing_ecom",
    "marketing": "marketing_ecom",
    "mkt": "marketing_ecom",
    "admin_brand": "marketing_ecom",
    "operations": "operations",
    "ops": "operations",
    "logistics": "operations",
    "warehouse": "operations",
    "supply_chain": "operations",
    "qc": "operations",
    "intern": "intern",
    "default": "intern",
    "demo": "intern",
}

_CANONICAL_ROLE_DEPARTMENTS: dict[CanonicalRole, tuple[str, ...]] = {
    "ceo": (
        "general",
        "hr",
        "finance",
        "sales",
        "ecom",
        "marketing",
        "logistics",
        "warehouse",
        "ceo_only",
    ),
    "admin": (
        "general",
        "hr",
        "finance",
        "sales",
        "ecom",
        "marketing",
        "logistics",
        "warehouse",
    ),
    "finance": ("general", "finance"),
    "hr": ("general", "hr"),
    "sales": ("general", "sales"),
    "marketing_ecom": ("general", "ecom", "marketing", "sales"),
    "operations": ("general", "logistics", "warehouse"),
    "intern": ("general",),
}


def normalize_role(raw_role: str | None) -> CanonicalRole:
    """Normalize any Core/Hub role string to a canonical role (fail-safe least privilege)."""
    cleaned = (raw_role or "").strip().lower()
    return _RAW_ROLE_TO_CANONICAL.get(cleaned, "intern")


def department_groups_for_role(canonical_role: CanonicalRole) -> tuple[str, ...]:
    return _CANONICAL_ROLE_DEPARTMENTS[canonical_role]


@dataclass(frozen=True)
class Principal:
    user_id: str
    name: str
    raw_role: str
    canonical_role: CanonicalRole
    dept_groups: tuple[str, ...]
    auth_method: Literal["service_token", "bearer", "cookie", "mock"]
    is_service: bool = False

    @property
    def is_playground_admin(self) -> bool:
        return self.canonical_role in PLAYGROUND_ADMIN_ROLES


def _parse_mock_token(token: str) -> CoreUserIdentity | None:
    """Dev/test mock token format: 'mock:<role>:<user_id>' or 'mock:<role>'."""
    if not token.startswith("mock:"):
        return None
    parts = token.split(":")
    if len(parts) < 2 or not parts[1].strip():
        return None
    raw_role = parts[1].strip().lower()
    user_id = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else f"mock-{raw_role}-user"
    return CoreUserIdentity(
        user_id=user_id,
        name=f"Mock {raw_role.upper()}",
        raw_role=raw_role,
    )


def _extract_user_token(request: Request) -> tuple[str | None, Literal["bearer", "cookie"] | None]:
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token, "bearer"

    cookie_token = (request.cookies.get("token") or "").strip()
    if cookie_token:
        return cookie_token, "cookie"

    return None, None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _get_cached_identity(
    redis: Redis | None,
    token: str,
    *,
    prefix: str = "ai:auth:tok:",
) -> CoreUserIdentity | None:
    if redis is None:
        return None
    cache_key = f"{prefix}{_token_hash(token)}"
    try:
        raw = await redis.get(cache_key)
        if not raw:
            return None
        data = json.loads(raw)
        return CoreUserIdentity(
            user_id=str(data["user_id"]),
            name=str(data.get("name", "")),
            raw_role=str(data.get("raw_role", "default")),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("auth_cache_read_failed", error=str(exc))
        return None


async def _set_cached_identity(
    redis: Redis | None,
    token: str,
    identity: CoreUserIdentity,
    ttl_seconds: int,
    *,
    grace_ttl_seconds: int = 0,
) -> None:
    if redis is None:
        return
    digest = _token_hash(token)
    cache_key = f"ai:auth:tok:{digest}"
    payload = json.dumps(
        {
            "user_id": identity.user_id,
            "name": identity.name,
            "raw_role": identity.raw_role,
        }
    )
    try:
        await redis.set(cache_key, payload, ex=ttl_seconds)
        if grace_ttl_seconds > 0:
            await redis.set(
                f"ai:auth:grace:{digest}",
                payload,
                ex=ttl_seconds + grace_ttl_seconds,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("auth_cache_write_failed", error=str(exc))


async def _clear_cached_identity(redis: Redis | None, token: str) -> None:
    if redis is None:
        return
    digest = _token_hash(token)
    try:
        await redis.delete(f"ai:auth:tok:{digest}", f"ai:auth:grace:{digest}")
    except Exception as exc:  # noqa: BLE001
        logger.debug("auth_cache_delete_failed", error=str(exc))


async def get_current_principal(request: Request) -> Principal:
    settings: Settings = request.app.state.settings
    redis: Redis | None = getattr(request.app.state, "redis", None)
    auth_verifier: AuthVerifier | None = getattr(request.app.state, "auth_verifier", None)

    # 1. Internal service-to-service token (highest precedence)
    provided_service_token = request.headers.get("x-service-token", "").strip()
    if provided_service_token:
        expected = settings.CORE_AI_SERVICE_TOKEN.get_secret_value().strip()
        if not expected or not hmac.compare_digest(expected, provided_service_token):
            raise ApiError(
                "Service token không hợp lệ.",
                status_code=401,
                code="ERR_AI_UNAUTHORIZED",
            )
        act_as_user = request.headers.get("x-act-as-user-id", "").strip() or "service:core"
        act_as_role = request.headers.get("x-act-as-role", "").strip() or "admin"
        canonical = normalize_role(act_as_role)
        principal = Principal(
            user_id=act_as_user,
            name="Internal Service",
            raw_role=act_as_role,
            canonical_role=canonical,
            dept_groups=department_groups_for_role(canonical),
            auth_method="service_token",
            is_service=True,
        )
        request.state.principal = principal
        return principal

    # 2. User credentials: Bearer JWT (Mobile) or HTTP-only Cookie 'token' (Hub Client)
    token, source = _extract_user_token(request)
    if not token or source is None:
        raise ApiError(
            "Thiếu thông tin xác thực (Bearer token hoặc Cookie token).",
            status_code=401,
            code="ERR_AI_UNAUTHORIZED",
        )

    # 3. Dev/test mock or mobile dev-preview auth path (strictly blocked outside dev/test)
    if (
        settings.ENVIRONMENT in {"dev", "test"}
        and token.startswith("dev-preview:")
    ):
        parts = token.split(":")
        raw_role = parts[1].strip().lower() if len(parts) >= 2 and parts[1].strip() else "sales"
        user_id = (
            parts[2].strip()
            if len(parts) >= 3 and parts[2].strip()
            else f"mobile-preview-{raw_role}"
        )
        canonical = normalize_role(raw_role)
        principal = Principal(
            user_id=user_id,
            name=f"Mobile Preview ({canonical})",
            raw_role=raw_role,
            canonical_role=canonical,
            dept_groups=department_groups_for_role(canonical),
            auth_method="mock",
            is_service=False,
        )
        request.state.principal = principal
        return principal

    if settings.AUTH_PROVIDER == "mock":
        if settings.ENVIRONMENT not in {"dev", "test"}:
            raise ApiError(
                "Mock auth bị vô hiệu hóa ở môi trường này.",
                status_code=503,
                code="ERR_AI_PROVIDER_UNAVAILABLE",
            )
        mock_identity = _parse_mock_token(token)
        if mock_identity is None:
            raise ApiError(
                "Mock token không hợp lệ (định dạng: mock:<role>:<user_id>).",
                status_code=401,
                code="ERR_AI_UNAUTHORIZED",
            )
        canonical = normalize_role(mock_identity.raw_role)
        principal = Principal(
            user_id=mock_identity.user_id,
            name=mock_identity.name,
            raw_role=mock_identity.raw_role,
            canonical_role=canonical,
            dept_groups=department_groups_for_role(canonical),
            auth_method="mock",
            is_service=False,
        )
        request.state.principal = principal
        return principal

    # 4. Production/gRPC auth path with 60s fresh Redis cache + stale grace fallback on gRPC blips
    identity = await _get_cached_identity(redis, token)
    if identity is None:
        if auth_verifier is None:
            raise ApiError(
                "Dịch vụ xác thực gRPC chưa sẵn sàng.",
                status_code=503,
                code="ERR_AI_PROVIDER_UNAVAILABLE",
            )
        used_grace = False
        try:
            identity = await auth_verifier.verify_token(token)
        except AuthServiceTransientError as exc:
            grace_identity = await _get_cached_identity(redis, token, prefix="ai:auth:grace:")
            if grace_identity is not None:
                logger.warning(
                    "auth_grpc_transient_using_grace_cache",
                    user_id=grace_identity.user_id,
                    error=str(exc)[:140],
                )
                identity = grace_identity
                used_grace = True
            else:
                raise ApiError(
                    "Hệ thống xác thực đang tạm bận, vui lòng thử lại sau vài giây.",
                    status_code=503,
                    code="ERR_AI_PROVIDER_UNAVAILABLE",
                ) from exc

        if identity is None:
            await _clear_cached_identity(redis, token)
            raise ApiError(
                "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.",
                status_code=401,
                code="ERR_AI_UNAUTHORIZED",
            )
        if not used_grace:
            await _set_cached_identity(
                redis,
                token,
                identity,
                settings.AUTH_CACHE_TTL_SECONDS,
                grace_ttl_seconds=settings.AUTH_STALE_GRACE_TTL_SECONDS,
            )

    canonical = normalize_role(identity.raw_role)
    principal = Principal(
        user_id=identity.user_id,
        name=identity.name,
        raw_role=identity.raw_role,
        canonical_role=canonical,
        dept_groups=department_groups_for_role(canonical),
        auth_method=source,
        is_service=False,
    )
    request.state.principal = principal
    return principal


def require_playground_admin(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    if not principal.is_playground_admin:
        raise ApiError(
            "Chỉ quản trị viên (Admin) mới được phép truy cập khu vực quản trị AI Playground.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_PLAYGROUND",
        )
    return principal


def resolve_effective_role(
    principal: Principal,
    *,
    simulated_role: str | None = None,
    source_channel: str = "mobile",
) -> CanonicalRole:
    if source_channel == "hub_playground" and principal.raw_role.strip().lower() == "demo":
        raise ApiError(
            "Tài khoản demo không có quyền truy cập AI Playground.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_PLAYGROUND",
        )
    if simulated_role is None:
        return principal.canonical_role
    if source_channel != "hub_playground" or not principal.is_playground_admin:
        raise ApiError(
            "Chỉ quản trị viên trên kênh Hub Playground mới được giả lập vai trò.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_PLAYGROUND",
        )
    return normalize_role(simulated_role)


def assert_bot_access(
    principal: Principal,
    bot: AiBot,
    *,
    simulated_role: str | None = None,
    source_channel: str = "mobile",
) -> CanonicalRole:
    effective_role = resolve_effective_role(
        principal,
        simulated_role=simulated_role,
        source_channel=source_channel,
    )
    if not bot.is_active or effective_role not in bot.allowed_roles:
        raise ApiError(
            "Vai trò của bạn không có quyền truy cập trợ lý này.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_BOT",
        )
    return effective_role
