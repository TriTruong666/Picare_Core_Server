from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.config import Settings
from app.core.database import build_async_engine, build_session_factory
from app.core.grpc_clients import LocalFileStorageClient
from app.core.redis import build_redis_client
from app.main import create_app
from app.models.chat import ChatConversation, ChatMessage


def _make_test_app(tmp_path: Path):
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        LOCAL_STORAGE_DIR=tmp_path / "storage",
    )
    app = create_app(settings=settings, manage_infra=False)
    engine = build_async_engine(settings)
    session_factory = build_session_factory(engine)
    redis = build_redis_client(settings)
    app.state.settings = settings
    app.state.db_engine = engine
    app.state.db_session_factory = session_factory
    app.state.redis = redis
    app.state.storage_client = LocalFileStorageClient(settings.LOCAL_STORAGE_DIR)
    app.state.auth_verifier = SimpleNamespace()
    app.state.external_dbs = None
    return app, engine, session_factory, redis


@pytest.mark.asyncio
async def test_conversation_pin_library_and_attachment_download_end_to_end(tmp_path: Path) -> None:
    app, engine, session_factory, redis = _make_test_app(tmp_path)
    uid_a = f"test-lib-a-{uuid.uuid4().hex[:8]}"
    uid_b = f"test-lib-b-{uuid.uuid4().hex[:8]}"
    headers_a = {"Authorization": f"Bearer mock:ceo:{uid_a}"}
    headers_b = {"Authorization": f"Bearer mock:sales:{uid_b}"}

    conv1_id = uuid.uuid4()
    conv2_id = uuid.uuid4()
    try:
        # Seed 2 conversations + messages with export_card, user_image, and user_file for User A
        stored_img = await app.state.storage_client.upload_bytes(
            data=b"\x89PNG\r\n\x1a\nFAKEPNG",
            original_name="sample_chart.png",
            mime_type="image/png",
            folder=f"chat-staging/{uid_a}",
        )
        img_upload_id = f"upl_{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC)
        async with session_factory() as db:
            db.add_all(
                [
                    ChatConversation(
                        id=conv1_id,
                        user_id=uid_a,
                        user_role="ceo",
                        bot_id="prototype-1",
                        title="Hội thoại cũ hơn",
                        source_channel="mobile",
                        message_count=2,
                        last_message_at=now,
                    ),
                    ChatConversation(
                        id=conv2_id,
                        user_id=uid_a,
                        user_role="ceo",
                        bot_id="prototype-5",
                        title="Hội thoại mới hơn",
                        source_channel="mobile",
                        message_count=1,
                        last_message_at=now,
                    ),
                ]
            )
            await db.flush()
            db.add_all(
                [
                    ChatMessage(
                        conversation_id=conv1_id,
                        turn_index=1,
                        role="user",
                        content="Phân tích ảnh này giúp mình",
                        attachments=[
                            {
                                "kind": "user_image",
                                "upload_id": img_upload_id,
                                "name": "sample_chart.png",
                                "extension": "png",
                                "mime_type": "image/png",
                                "size_bytes": 16,
                                "storage_key": stored_img.key,
                            }
                        ],
                    ),
                    ChatMessage(
                        conversation_id=conv1_id,
                        turn_index=2,
                        role="assistant",
                        content="Đây là báo cáo đã xuất.",
                        attachments=[
                            {
                                "kind": "export_card",
                                "export_id": "exp-001",
                                "title": "Báo cáo Tồn kho WMS Q4",
                                "filename_base": "bao_cao_wms_q4",
                                "formats": ["docx", "pdf", "xlsx"],
                                "sheets": [],
                            }
                        ],
                    ),
                ]
            )
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Pin conv1 -> conv1 MUST sort ahead of conv2
            patch_res = await client.patch(
                f"/api/v1/conversations/{conv1_id}",
                headers=headers_a,
                json={"pinned": True, "title": "Báo cáo Q4 (Đã ghim)"},
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["data"]["is_pinned"] is True
            assert patch_res.json()["data"]["title"] == "Báo cáo Q4 (Đã ghim)"

            list_res = await client.get(
                "/api/v1/conversations?source_channel=mobile",
                headers=headers_a,
            )
            assert list_res.status_code == 200
            items = list_res.json()["data"]["items"]
            assert len(items) == 2
            assert items[0]["id"] == str(conv1_id)
            assert items[0]["is_pinned"] is True
            assert items[1]["is_pinned"] is False

            # Unpin conv1 works cleanly
            unpin_res = await client.patch(
                f"/api/v1/conversations/{conv1_id}",
                headers=headers_a,
                json={"pinned": False},
            )
            assert unpin_res.status_code == 200
            assert unpin_res.json()["data"]["is_pinned"] is False

            # 2. Library endpoint returns real AI exports + user uploads & counts
            lib_all = await client.get("/api/v1/library?category=all", headers=headers_a)
            assert lib_all.status_code == 200
            lib_data = lib_all.json()["data"]
            assert lib_data["counts"] == {"all": 2, "image": 1, "video": 0, "file": 1}
            assert len(lib_data["items"]) == 2

            lib_img = await client.get("/api/v1/library?category=image", headers=headers_a)
            assert len(lib_img.json()["data"]["items"]) == 1
            assert lib_img.json()["data"]["items"][0]["upload_id"] == img_upload_id

            lib_vid = await client.get("/api/v1/library?category=video", headers=headers_a)
            assert lib_vid.json()["data"]["items"] == []

            # User B MUST NOT see User A's library items
            lib_b = await client.get("/api/v1/library?category=all", headers=headers_b)
            assert lib_b.status_code == 200
            assert lib_b.json()["data"]["items"] == []

            # 3. Attachment binary proxy loads image for Owner A (from DB storage_key fallback)
            att_a = await client.get(
                f"/api/v1/chat/attachments/{img_upload_id}",
                headers=headers_a,
            )
            assert att_a.status_code == 200
            assert att_a.content == b"\x89PNG\r\n\x1a\nFAKEPNG"
            assert att_a.headers["content-type"].startswith("image/png")

            # User B gets 404 (cannot read User A's private attachment!)
            att_b = await client.get(
                f"/api/v1/chat/attachments/{img_upload_id}",
                headers=headers_b,
            )
            assert att_b.status_code == 404

            # 4. Delete conv2 works cleanly
            del_res = await client.delete(
                f"/api/v1/conversations/{conv2_id}",
                headers=headers_a,
            )
            assert del_res.status_code == 200
            assert del_res.json()["data"]["deleted"] is True
    finally:
        async with session_factory() as db:
            conv_ids = (
                await db.execute(
                    select(ChatConversation.id).where(
                        ChatConversation.user_id.in_([uid_a, uid_b])
                    )
                )
            ).scalars().all()
            if conv_ids:
                await db.execute(
                    delete(ChatMessage).where(ChatMessage.conversation_id.in_(conv_ids))
                )
                await db.execute(
                    delete(ChatConversation).where(ChatConversation.id.in_(conv_ids))
                )
                await db.commit()
        await redis.aclose()
        await engine.dispose()
