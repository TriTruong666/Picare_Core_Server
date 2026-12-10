from __future__ import annotations

from pathlib import Path

import grpc
import grpc.aio
import pytest
import pytest_asyncio

from app.contracts import auth_pb2, auth_pb2_grpc
from app.core.grpc_clients import (
    CoreAuthGrpcClient,
    CoreS3GrpcClient,
    LocalFileStorageClient,
    StorageRpcError,
    create_grpc_channel,
)


class _FakeAuthServicer(auth_pb2_grpc.AuthServiceServicer):
    async def VerifyToken(self, request, context):
        if request.token == "good-token":
            return auth_pb2.VerifyTokenResponse(
                valid=True,
                userId="user-100",
                name="Nguyen Van A",
                role="finance",
            )
        return auth_pb2.VerifyTokenResponse(valid=False)

    async def GetUser(self, request, context):
        if request.userId == "user-100":
            return auth_pb2.GetUserResponse(
                found=True,
                user=auth_pb2.HubUser(
                    userId="user-100",
                    name="Nguyen Van A",
                    email="a@picare.vn",
                    phone="0901234567",
                    role="finance",
                    isOnline=True,
                ),
            )
        return auth_pb2.GetUserResponse(found=False)


class _FakeS3Servicer(auth_pb2_grpc.S3ServiceServicer):
    def __init__(self, expected_service_token: str) -> None:
        self.expected_token = expected_service_token
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.poll_counts: dict[str, int] = {}
        self.job_to_key: dict[str, str] = {}

    def _check_auth(self, context) -> bool:
        md = dict(context.invocation_metadata())
        return md.get("x-service-token") == self.expected_token

    async def QueueUpload(self, request, context):
        if not self._check_auth(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid service token")
        key = f"{request.folder}/{request.originalName}"
        job_id = f"job-{len(self.job_to_key) + 1}"
        self.objects[key] = (bytes(request.file), request.mimeType)
        self.job_to_key[job_id] = key
        self.poll_counts[job_id] = 0
        return auth_pb2.S3UploadJobResponse(
            success=True,
            message="queued",
            jobId=job_id,
            key=key,
            status="queued",
        )

    async def GetUploadJob(self, request, context):
        if not self._check_auth(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid service token")
        self.poll_counts[request.jobId] += 1
        key = self.job_to_key[request.jobId]
        if self.poll_counts[request.jobId] == 1:
            return auth_pb2.S3UploadJobStatusResponse(
                success=True,
                jobId=request.jobId,
                status="active",
                progress=50,
                shouldPoll=True,
            )
        return auth_pb2.S3UploadJobStatusResponse(
            success=True,
            jobId=request.jobId,
            status="completed",
            progress=100,
            shouldPoll=False,
            result=auth_pb2.S3UploadResult(
                key=key,
                url="https://private-bucket.s3.amazonaws.com/should-never-be-exposed",
                etag="etag-abc",
                recordId="rec-1",
                reused=False,
            ),
        )

    async def DownloadObject(self, request, context):
        if not self._check_auth(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid service token")
        if request.key not in self.objects:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Not found")
        payload, mime = self.objects[request.key]
        midpoint = max(1, len(payload) // 2)
        yield auth_pb2.S3DownloadChunk(
            data=payload[:midpoint],
            contentType=mime,
            contentLength=len(payload),
            etag="etag-abc",
        )
        yield auth_pb2.S3DownloadChunk(data=payload[midpoint:])

    async def DeleteObject(self, request, context):
        if not self._check_auth(context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid service token")
        existed = request.key in self.objects
        self.objects.pop(request.key, None)
        return auth_pb2.S3DeleteObjectResponse(success=existed, deletedRecord=existed)


@pytest_asyncio.fixture
async def grpc_test_target():
    server = grpc.aio.server()
    auth_pb2_grpc.add_AuthServiceServicer_to_server(_FakeAuthServicer(), server)
    auth_pb2_grpc.add_S3ServiceServicer_to_server(_FakeS3Servicer("s3-secret-token"), server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        yield f"127.0.0.1:{port}"
    finally:
        await server.stop(grace=0)


async def test_core_auth_grpc_client_verify_and_get_user(grpc_test_target: str):
    channel = create_grpc_channel(grpc_test_target)
    client = CoreAuthGrpcClient(channel, timeout_seconds=2.0)
    try:
        identity = await client.verify_token("good-token")
        assert identity is not None
        assert identity.user_id == "user-100"
        assert identity.raw_role == "finance"

        assert await client.verify_token("bad-token") is None

        detail = await client.get_user("user-100")
        assert detail is not None
        assert detail.email == "a@picare.vn"
        assert await client.get_user("missing-id") is None
    finally:
        await channel.close()


async def test_core_s3_grpc_client_upload_poll_download_delete(grpc_test_target: str):
    channel = create_grpc_channel(grpc_test_target)
    s3_client = CoreS3GrpcClient(
        channel,
        service_token="s3-secret-token",
        poll_interval_seconds=0.02,
    )
    bad_client = CoreS3GrpcClient(channel, service_token="wrong-token")
    try:
        raw_bytes = b"Picare Vietnam internal knowledge PDF bytes 1234567890"
        uploaded = await s3_client.upload_bytes(
            data=raw_bytes,
            original_name="policy.pdf",
            mime_type="application/pdf",
            folder="picare-intelligent/core-ai/knowledge",
        )
        assert uploaded.key == "picare-intelligent/core-ai/knowledge/policy.pdf"
        assert uploaded.record_id == "rec-1"
        assert uploaded.size == len(raw_bytes)

        downloaded = await s3_client.download_bytes(uploaded.key)
        assert downloaded.data == raw_bytes
        assert downloaded.content_type == "application/pdf"

        deleted = await s3_client.delete_object(uploaded.key)
        assert deleted is True

        with pytest.raises(StorageRpcError):
            await bad_client.upload_bytes(
                data=b"abc",
                original_name="x.txt",
                mime_type="text/plain",
                folder="picare-intelligent/test",
            )
    finally:
        await channel.close()


async def test_local_storage_client_roundtrip_and_traversal_guard(tmp_path: Path):
    client = LocalFileStorageClient(tmp_path / "local_s3")
    uploaded = await client.upload_bytes(
        data=b"hello local storage",
        original_name="guide.md",
        mime_type="text/markdown",
        folder="knowledge/hr",
    )
    assert uploaded.key == "knowledge/hr/guide.md"
    downloaded = await client.download_bytes(uploaded.key)
    assert downloaded.data == b"hello local storage"
    assert await client.delete_object(uploaded.key) is True

    with pytest.raises(StorageRpcError, match="traversal"):
        await client.download_bytes("../../etc/passwd")
