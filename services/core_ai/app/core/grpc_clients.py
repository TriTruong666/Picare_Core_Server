from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import grpc
import grpc.aio

from app.contracts import auth_pb2, auth_pb2_grpc
from app.core.config import Settings
from app.core.telemetry import get_logger

logger = get_logger("core_ai.grpc")


@dataclass(frozen=True)
class CoreUserIdentity:
    user_id: str
    name: str
    raw_role: str


@dataclass(frozen=True)
class CoreUserDetail:
    user_id: str
    name: str
    email: str
    phone: str
    raw_role: str
    is_online: bool


@dataclass(frozen=True)
class StoredObjectResult:
    key: str
    etag: str
    record_id: str
    size: int
    reused: bool = False


@dataclass(frozen=True)
class DownloadedObject:
    data: bytes
    content_type: str
    content_length: int
    etag: str


class StorageRpcError(RuntimeError):
    """Raised when Picare Core S3Service gRPC fails or times out."""


class AuthServiceTransientError(RuntimeError):
    """Raised when Picare Core AuthService gRPC is temporarily unreachable or timed out."""


_TRANSIENT_GRPC_CODES = frozenset(
    {
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.RESOURCE_EXHAUSTED,
        grpc.StatusCode.INTERNAL,
        grpc.StatusCode.ABORTED,
        grpc.StatusCode.UNKNOWN,
    }
)


class AuthVerifier(Protocol):
    async def verify_token(self, token: str) -> CoreUserIdentity | None: ...
    async def get_user(self, user_id: str) -> CoreUserDetail | None: ...
    def channel_state(self) -> str: ...


class ObjectStorageClient(Protocol):
    async def upload_bytes(
        self,
        *,
        data: bytes,
        original_name: str,
        mime_type: str,
        folder: str,
        uploaded_by: str = "",
        description: str = "",
        client_id: str = "",
    ) -> StoredObjectResult: ...

    async def download_bytes(self, s3_key: str) -> DownloadedObject: ...
    async def delete_object(self, s3_key: str) -> bool: ...


def create_grpc_channel(target: str, max_message_mb: int = 64) -> grpc.aio.Channel:
    max_bytes = max_message_mb * 1024 * 1024
    options = [
        ("grpc.keepalive_time_ms", 30_000),
        ("grpc.keepalive_timeout_ms", 10_000),
        ("grpc.keepalive_permit_without_calls", 1),
        ("grpc.max_receive_message_length", max_bytes),
        ("grpc.max_send_message_length", max_bytes),
    ]
    return grpc.aio.insecure_channel(target, options=options)


class CoreAuthGrpcClient:
    """Async gRPC client for Picare Core AuthService using a persistent channel."""

    def __init__(
        self,
        channel: grpc.aio.Channel,
        timeout_seconds: float = 2.0,
        retry_count: int = 1,
    ) -> None:
        self._channel = channel
        self._stub = auth_pb2_grpc.AuthServiceStub(channel)
        self._timeout_seconds = timeout_seconds
        self._retry_count = max(0, int(retry_count))

    def channel_state(self) -> str:
        try:
            state = self._channel.get_state(try_to_connect=False)
            return str(state.name) if hasattr(state, "name") else str(state)
        except Exception:  # noqa: BLE001
            return "UNKNOWN"

    async def verify_token(self, token: str) -> CoreUserIdentity | None:
        request = auth_pb2.VerifyTokenRequest(token=token)
        attempts = 1 + self._retry_count
        last_exc: grpc.aio.AioRpcError | None = None

        for attempt in range(attempts):
            try:
                response = await self._stub.VerifyToken(request, timeout=self._timeout_seconds)
                if not response.valid or not response.userId:
                    return None
                return CoreUserIdentity(
                    user_id=response.userId,
                    name=response.name or "",
                    raw_role=response.role or "default",
                )
            except grpc.aio.AioRpcError as exc:
                code = exc.code()
                logger.warning(
                    "grpc_verify_token_failed",
                    code=str(code),
                    attempt=attempt + 1,
                    max_attempts=attempts,
                    details=exc.details(),
                )
                if code in _TRANSIENT_GRPC_CODES:
                    last_exc = exc
                    if attempt + 1 < attempts:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    raise AuthServiceTransientError(
                        f"AuthService gRPC tạm gián đoạn ({code}): {exc.details()}"
                    ) from exc
                return None

        if last_exc is not None:
            raise AuthServiceTransientError(str(last_exc)) from last_exc
        return None

    async def get_user(self, user_id: str) -> CoreUserDetail | None:
        try:
            request = auth_pb2.GetUserRequest(userId=user_id)
            response = await self._stub.GetUser(request, timeout=self._timeout_seconds)
            if not response.found or not response.user.userId:
                return None
            user = response.user
            return CoreUserDetail(
                user_id=user.userId,
                name=user.name,
                email=user.email,
                phone=user.phone,
                raw_role=user.role,
                is_online=user.isOnline,
            )
        except grpc.aio.AioRpcError as exc:
            logger.warning(
                "grpc_get_user_failed",
                user_id=user_id,
                code=str(exc.code()),
                details=exc.details(),
            )
            return None


class CoreS3GrpcClient:
    """Async gRPC client for Picare Core S3Service (Anti-403 Private S3)."""

    def __init__(
        self,
        channel: grpc.aio.Channel,
        *,
        service_token: str = "",
        timeout_seconds: float = 10.0,
        upload_timeout_seconds: float = 120.0,
        poll_interval_seconds: float = 0.5,
        default_client_id: str = "",
    ) -> None:
        self._channel = channel
        self._stub = auth_pb2_grpc.S3ServiceStub(channel)
        self._service_token = service_token.strip()
        self._timeout_seconds = timeout_seconds
        self._upload_timeout_seconds = upload_timeout_seconds
        self._poll_interval_seconds = poll_interval_seconds
        self._default_client_id = default_client_id

    def _metadata(self) -> list[tuple[str, str]]:
        if not self._service_token:
            return []
        return [("x-service-token", self._service_token)]

    async def upload_bytes(
        self,
        *,
        data: bytes,
        original_name: str,
        mime_type: str,
        folder: str,
        uploaded_by: str = "",
        description: str = "",
        client_id: str = "",
    ) -> StoredObjectResult:
        if not data:
            raise StorageRpcError("Upload payload is empty")
        try:
            queue_req = auth_pb2.S3UploadRequest(
                file=data,
                mimeType=mime_type or "application/octet-stream",
                originalName=original_name,
                fileSize=len(data),
                folder=folder.strip("/"),
                clientId=client_id or self._default_client_id,
                uploadedBy=uploaded_by,
                description=description,
                visibility="private",
            )
            queue_resp = await self._stub.QueueUpload(
                queue_req,
                timeout=self._timeout_seconds,
                metadata=self._metadata(),
            )
            if not queue_resp.success or not queue_resp.jobId:
                raise StorageRpcError(queue_resp.message or "QueueUpload rejected")

            deadline = time.monotonic() + self._upload_timeout_seconds
            while time.monotonic() < deadline:
                status_resp = await self._stub.GetUploadJob(
                    auth_pb2.S3UploadJobRequest(jobId=queue_resp.jobId),
                    timeout=self._timeout_seconds,
                    metadata=self._metadata(),
                )
                if status_resp.status == "completed":
                    result_key = status_resp.result.key or queue_resp.key
                    return StoredObjectResult(
                        key=result_key,
                        etag=status_resp.result.etag,
                        record_id=status_resp.result.recordId,
                        size=len(data),
                        reused=bool(status_resp.result.reused),
                    )
                if status_resp.status == "failed":
                    raise StorageRpcError(
                        status_resp.failedReason or status_resp.message or "S3 upload job failed"
                    )
                if not status_resp.shouldPoll:
                    break
                await asyncio.sleep(self._poll_interval_seconds)

            raise StorageRpcError(
                f"S3 upload job {queue_resp.jobId} timed out after {self._upload_timeout_seconds}s"
            )
        except grpc.aio.AioRpcError as exc:
            raise StorageRpcError(f"gRPC S3 upload failed ({exc.code()}): {exc.details()}") from exc

    async def download_bytes(self, s3_key: str) -> DownloadedObject:
        try:
            call = self._stub.DownloadObject(
                auth_pb2.S3ObjectRequest(key=s3_key),
                timeout=self._upload_timeout_seconds,
                metadata=self._metadata(),
            )
            chunks: list[bytes] = []
            content_type = "application/octet-stream"
            content_length = 0
            etag = ""

            async for chunk in call:
                if chunk.contentType:
                    content_type = chunk.contentType
                if chunk.contentLength:
                    content_length = int(chunk.contentLength)
                if chunk.etag:
                    etag = chunk.etag
                if chunk.data:
                    chunks.append(chunk.data)

            payload = b"".join(chunks)
            return DownloadedObject(
                data=payload,
                content_type=content_type,
                content_length=content_length or len(payload),
                etag=etag,
            )
        except grpc.aio.AioRpcError as exc:
            raise StorageRpcError(
                f"gRPC S3 download failed ({exc.code()}): {exc.details()}"
            ) from exc

    async def delete_object(self, s3_key: str) -> bool:
        try:
            resp = await self._stub.DeleteObject(
                auth_pb2.S3ObjectRequest(key=s3_key),
                timeout=self._timeout_seconds,
                metadata=self._metadata(),
            )
            return bool(resp.success)
        except grpc.aio.AioRpcError as exc:
            raise StorageRpcError(
                f"gRPC S3 delete failed ({exc.code()}): {exc.details()}"
            ) from exc


class LocalFileStorageClient:
    """Dev/test-only local filesystem adapter mirroring CoreS3GrpcClient contract."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir.resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, key: str) -> Path:
        normalized = key.lstrip("/")
        target = (self._base_dir / normalized).resolve()
        if not target.is_relative_to(self._base_dir):
            raise StorageRpcError("Invalid storage key path traversal detected")
        return target

    async def upload_bytes(
        self,
        *,
        data: bytes,
        original_name: str,
        mime_type: str,
        folder: str,
        uploaded_by: str = "",
        description: str = "",
        client_id: str = "",
    ) -> StoredObjectResult:
        safe_name = Path(original_name).name or "upload.bin"
        clean_folder = folder.strip("/")
        key = f"{clean_folder}/{safe_name}" if clean_folder else safe_name
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, data)
        return StoredObjectResult(
            key=key,
            etag="",
            record_id=f"local:{key}",
            size=len(data),
            reused=False,
        )

    async def download_bytes(self, s3_key: str) -> DownloadedObject:
        target = self._safe_path(s3_key)
        if not target.exists():
            raise StorageRpcError(f"Local object not found: {s3_key}")
        payload = await asyncio.to_thread(target.read_bytes)
        return DownloadedObject(
            data=payload,
            content_type="application/octet-stream",
            content_length=len(payload),
            etag="",
        )

    async def delete_object(self, s3_key: str) -> bool:
        target = self._safe_path(s3_key)
        if target.exists():
            await asyncio.to_thread(target.unlink)
            return True
        return False


class CoreGrpcClientsManager:
    """Lifespan container managing persistent async gRPC channels & clients."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._channels: list[grpc.aio.Channel] = []
        self.auth_client: CoreAuthGrpcClient | None = None
        self.storage_client: ObjectStorageClient

        auth_channel = create_grpc_channel(
            settings.AUTH_GRPC_TARGET,
            max_message_mb=settings.STORAGE_GRPC_MAX_MESSAGE_MB,
        )
        self._channels.append(auth_channel)
        self.auth_client = CoreAuthGrpcClient(
            auth_channel,
            timeout_seconds=settings.AUTH_GRPC_TIMEOUT_SECONDS,
            retry_count=settings.AUTH_GRPC_RETRY_COUNT,
        )

        if settings.STORAGE_PROVIDER == "local":
            self.storage_client = LocalFileStorageClient(settings.LOCAL_STORAGE_DIR)
        else:
            if settings.STORAGE_GRPC_TARGET == settings.AUTH_GRPC_TARGET:
                storage_channel = auth_channel
            else:
                storage_channel = create_grpc_channel(
                    settings.STORAGE_GRPC_TARGET,
                    max_message_mb=settings.STORAGE_GRPC_MAX_MESSAGE_MB,
                )
                self._channels.append(storage_channel)
            self.storage_client = CoreS3GrpcClient(
                storage_channel,
                service_token=settings.STORAGE_GRPC_SERVICE_TOKEN.get_secret_value(),
                timeout_seconds=settings.STORAGE_GRPC_TIMEOUT_SECONDS,
                upload_timeout_seconds=settings.STORAGE_GRPC_UPLOAD_TIMEOUT_SECONDS,
                poll_interval_seconds=settings.STORAGE_GRPC_POLL_INTERVAL_SECONDS,
                default_client_id=settings.PICARE_CORE_CLIENT_ID,
            )

    async def close(self) -> None:
        for channel in self._channels:
            await channel.close()
        self._channels.clear()
