# Phase 0: Hạ Tầng, Khung Dự Án, DB Migration, Core Auth & S3 gRPC

> **Mục tiêu Phase 0:** Xây dựng nền móng kỹ thuật sạch 100%, chạy được Docker độc lập (`ai-postgres` + `core-ai-api` + `core-ai-worker`), hoàn tất toàn bộ schema 18 bảng qua Alembic, nối thông `Picare_Core_Server` gRPC (`AuthService` + `S3Service`), và khóa chặt lớp Auth kép + chuẩn hóa RBAC trước khi viết 1 dòng logic LLM nào.
>
> - **Thời lượng ước tính (làm kỹ):** 2–3 ngày.
> - **Phạm vi:** `Picare_Core_Server/services/core_ai/` + cập nhật `docker-compose.ai.yml`.
> - **Không làm trong Phase 0:** Chưa gọi Gemini API, chưa parse tài liệu, chưa sửa `Picare_Hub_Client`.

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 0.1 — Khởi Tạo Skeleton Python 3.12 (`uv` + Ruff + Pyright + Pytest)
- **Tạo thư mục & cấu hình:**
  - `Picare_Core_Server/services/core_ai/pyproject.toml` (Python `>=3.12,<3.13`, quản lý hoàn toàn bằng `uv`).
  - Dependencies nền: `fastapi`, `uvicorn[standard]`, `pydantic-settings`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `pgvector`, `redis[hiredis]`, `arq`, `httpx[http2]`, `grpcio`, `protobuf`, `uuid6`, `structlog`, `orjson`.
  - Dev dependencies: `pytest`, `pytest-asyncio`, `ruff`, `pyright`, `grpcio-tools`, `testcontainers`, `asgi-lifespan`.
- **Thiết lập `app/core/config.py`:**
  - Dùng `pydantic-settings` v2 đọc `.env` / biến môi trường, strict validation:
    - Chặn khởi động (`ValueError`) nếu `ENVIRONMENT == "prod"` mà `AUTH_PROVIDER == "mock"`.
    - Chặn khởi động nếu thiếu `CORE_AI_SERVICE_TOKEN` trên `staging/prod`.
    - Tách rõ `DATABASE_URL` (`postgresql+asyncpg://...`), `REDIS_URL`, `CORE_GRPC_TARGET` (`server:50051` trong Docker / `127.0.0.1:50051` trên host), `CORE_OCR_URL` (`http://core-ocr:8010`).
- **Thiết lập `app/core/telemetry.py`:**
  - Structured JSON Logging (`structlog`), middleware gắn `X-Request-ID` (tái sử dụng nếu client gửi 32-hex hợp lệ giống `core_ocr`, ngược lại sinh `uuid4().hex`).
  - Redaction filter tự động che các key nhạy cảm (`authorization`, `cookie`, `api_key`, `token`, `password`).
- **Checklist 0.1:**
  - [ ] `uv sync --dev` chạy sạch không cảnh báo.
  - [ ] `uv run ruff check .` và `uv run pyright` pass 0 lỗi.

### Phase 0.2 — Docker & Hạ Tầng Tách Riêng (`pgvector/pgvector:pg16`)
- **Tạo `services/core_ai/Dockerfile`:**
  - Multi-stage build từ `python:3.12-slim` + `ghcr.io/astral-sh/uv:latest`.
  - Chạy bằng non-root user (`uid=10001`), `read_only` friendly (chỉ ghi `/tmp`).
  - Dùng chung 1 image cho cả 2 mode entrypoint:
    - API: `uvicorn app.main:app --host 0.0.0.0 --port 8020 --loop uvloop --http httptools`
    - Worker: `arq app.worker.WorkerSettings`
- **Tạo `Picare_Core_Server/docker-compose.ai.yml`:**
  - Service `ai-postgres`: image `pgvector/pgvector:pg16`, container `picare-ai-postgres-dev`, port host `5438:5432` (tránh đụng `5432..5437` trên máy dev), volume riêng `picare-ai-postgres-data`, tuned `shared_buffers=512MB`, `maintenance_work_mem=256MB`, healthcheck `pg_isready`.
  - Service `ai-redis`: image `redis:7-alpine`, container `picare-ai-redis-dev`, port host `6386:6379` (cô lập hoàn toàn với Redis Core Hub khi chạy test/flush).
  - Service `core-ai-api`: nối vào `picare-dev-network` (external hoặc cùng compose với Core) để gọi trực tiếp `server:50051` (gRPC), `redis:6379`, `core-ocr:8010` và `ai-postgres:5432`; expose `127.0.0.1:8020:8020`.
  - Service `core-ai-worker`: chạy ARQ worker cùng env/network với `core-ai-api`.
- **Checklist 0.2:**
  - [ ] `docker compose -f docker-compose.ai.yml up -d ai-postgres` chạy healthy.
  - [ ] Kiểm tra trong `ai-postgres`: `CREATE EXTENSION vector; CREATE EXTENSION pg_trgm; CREATE EXTENSION unaccent;` thành công, phiên bản `pgvector >= 0.7` hỗ trợ `halfvec`.

### Phase 0.3 — SQLAlchemy 2.0 Async Models & Alembic Migration (Đầy Đủ 20 Bảng)
- **Tạo `app/core/database.py`:**
  - `create_async_engine` (`asyncpg`, `pool_size=15`, `max_overflow=25`, `pool_pre_ping=True`).
  - Đăng ký type `HALFVEC` của `pgvector.sqlalchemy` (`HALFVEC(1536)`).
  - Dependency `get_db()` yield `AsyncSession` sạch sẽ.
- **Tạo 6 module ORM trong `app/models/`** khớp 100% DDL trong [01-database-schema.md](../01-database-schema.md):
  - `app/models/base.py` (`Base`, `UUIDv7PKMixin`, `TimestampMixin`).
  - `app/models/bot.py` (`AiModelRoute`, `AiBot`, `AiPromptVersion`).
  - `app/models/knowledge.py` (`KbCollection`, `KbDocument`, `KbParentChunk`, `KbChunk`, `KbGlossaryTerm`, `KbIngestionJob`).
  - `app/models/chat.py` (`ChatConversation`, `ChatMessage`, `ChatTrace`).
  - `app/models/memory.py` (`UserMemoryPersona`, `UserMemoryFact`).
  - `app/models/audit.py` (`AiToolAuditLog`, `AiUsageDaily`).
  - `app/models/eval.py` (`EvalDataset`, `EvalCase`, `EvalRun`, `EvalResult`).
- **Tạo chuỗi Migration Alembic chuẩn:**
  - `alembic/versions/20261207_0001_init_extensions_and_core_schema.py`: cài `vector`, `pg_trgm`, `unaccent`, tạo hàm `immutable_unaccent(text)`, tạo đầy đủ 20 bảng + toàn bộ index (`HNSW`, `GIN`, `trgm`, partial unique index) + `downgrade()` sạch sẽ.
- **Tạo CLI Idempotent Seed (`app/scripts/seed_defaults.py`):**
  - Chạy bằng lệnh tường minh `uv run python -m app.scripts.seed_defaults` (**KHÔNG tự ghi đè trong startup** như repo cũ!).
  - Seed mặc định:
    - Model routes: `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.5-flash-lite`, `gemini-embedding-001`, `jina-rerank-v2-multilingual`, `local-vllm-placeholder` (`is_active=false`).
    - 5 Bots: `prototype-1` → `prototype-5` với đúng `allowed_roles`, `supported_moods`, `enable_web_search` (`true` duy nhất cho `prototype-5`).
    - Prompt Version `v1` (`published`) cho cả 5 bots kèm `formatting_contract` Markdown + `[MOOD:...]`.
    - 5 Collections gốc: `company-general` (`public`), `hr-policies` (`hr` + `public` SOP), `finance-internal` (`finance`, `ceo`, `admin`), `sales-ecom-playbook` (`sales`, `marketing_ecom`, `ceo`, `admin`), `ceo-strategy` (`ceo_only`, `allowed_roles=['ceo']`).
- **Checklist 0.3:**
  - [ ] `uv run alembic upgrade head` chạy sạch trên DB trống.
  - [ ] `uv run alembic downgrade base && uv run alembic upgrade head` test tính thuận nghịch (reversible) 100%.
  - [ ] Chạy `seed_defaults` 2 lần liên tiếp (idempotent — lần 2 không lỗi, không nhân bản).

### Phase 0.4 — Picare Core gRPC Client (`AuthService` + `S3Service`)
- **Codegen từ nguồn chuẩn duy nhất:**
  - Copy/sync `Picare_Core_Server/proto/auth.proto` → `services/core_ai/app/contracts/auth.proto` + thêm script `scripts/gen_proto.sh` dùng `grpc_tools.protoc` xuất `auth_pb2.py`, `auth_pb2.pyi`, `auth_pb2_grpc.py`.
- **Xây `app/core/grpc_clients.py` (100% Async `grpc.aio`):**
  - Khởi tạo **1 persistent `grpc.aio.insecure_channel`** trong FastAPI `lifespan` (kèm `keepalive_time_ms=30000`, `max_receive_message_length=64MB`), đóng sạch khi shutdown.
  - `CoreAuthGrpcClient`:
    - `verify_token(token: str) -> CoreUserIdentity | None` (timeout 2.0s).
    - `get_user(user_id: str)` (phục vụ Memory Inspector hiển thị tên/email user trên Hub Playground).
  - `CoreS3GrpcClient`:
    - `upload_bytes(data, filename, mime_type, folder, description) -> s3_key` (gọi `QueueUpload` + poll `GetUploadJob` với backoff tới khi `completed`).
    - `download_bytes(s3_key) -> bytes` (đọc async stream từ `DownloadObject`).
    - `delete_object(s3_key) -> bool`.
    - Hỗ trợ dev fallback local storage CHỈ KHI `STORAGE_PROVIDER=local` trong môi trường `dev/test`.
- **Checklist 0.4:**
  - [ ] Integration test gọi `VerifyToken` thật tới `Picare_Core_Server :50051` (hoặc gRPC mock server trong CI) thành công.
  - [ ] Integration test upload → download → delete 1 file test qua `S3Service` gRPC thành công.

### Phase 0.5 — Dual Auth Middleware, Redis Auth Cache & Role Normalizer
- **Xây `app/core/auth.py`:**
  - Trích xuất credential theo thứ tự: `X-Service-Token` → `Authorization: Bearer` → `Cookie: token`.
  - Cache kết quả `VerifyToken` trên Redis `ai:auth:tok:{sha256}` với TTL **60 giây**.
  - Xây `RoleNormalizer` ánh xạ chính xác toàn bộ raw roles từ Core (`role.enum.js`) và Hub (`User.ts`) sang Canonical Roles (`ceo`, `admin`, `finance`, `hr`, `sales`, `marketing_ecom`, `operations`, `intern`).
  - Xây Dependencies rõ ràng:
    - `get_current_principal()` → trả `Principal(user_id, name, raw_role, canonical_role, dept_groups, is_service)`
    - `require_playground_admin()` → chỉ cho `canonical_role in {"admin", "ceo"}`
    - `require_bot_access(bot_id)` → kiểm tra `ai_bots.allowed_roles` (chặn cứng non-CEO gọi `prototype-5`, trả `403 ERR_AI_FORBIDDEN_BOT`).
- **Xây `app/core/response.py` & Exception Handlers:**
  - Chuẩn response envelope `{success, message, data, request_id}` và error envelope `{success: false, error: {code, message}, request_id}` trong `app/main.py`.
  - Tuyệt đối không rò rỉ stack trace hoặc thông tin nội bộ ra response ở `prod`.

### Phase 0.6 — Health Probes, Endpoint `/api/v1/bots` & CI Test Harness
- **Implement 3 endpoints xác minh xương sống:**
  - `GET /health/live` → `200 {"status": "alive"}`
  - `GET /health/ready` → kiểm tra song song PG `SELECT 1`, Redis `PING`, gRPC channel state → trả `200` hoặc `503`.
  - `GET /api/v1/bots` → trả danh sách `Prototype-1..5` đã lọc theo `principal.canonical_role`.
- **Viết bộ Automated Tests Phase 0 (`tests/phase0/`):**
  - `test_health.py`: verify live & ready probes.
  - `test_auth_and_rbac.py`:
    - Thiếu token → `401`.
    - Cookie `token` hợp lệ & Bearer JWT hợp lệ đều pass.
    - User `intern` gọi `GET /api/v1/bots` → CHỈ thấy `prototype-1`, `prototype-3` (tuyệt đối không thấy `prototype-2`, `prototype-4`, `prototype-5`).
    - User `finance` thấy `P1`, `P2`, `P3` (không thấy `P5`).
    - User `ceo` thấy đủ 5 bots `P1..P5`.
    - User `hr` gọi trực tiếp `GET /api/v1/bots/prototype-5` → `403 ERR_AI_FORBIDDEN_BOT`.
  - `test_schema_constraints.py`: verify `immutable_unaccent`, HNSW index, `simulated_role` check constraint chặn trên kênh `mobile`.

---

## Tiêu Chí Nghiệm Thu Cứng (Phase 0 Exit Criteria)

- [x] `docker compose -f docker-compose.ai.yml up -d` dựng thành công `ai-postgres` + `ai-redis` + `core-ai-api` + `core-ai-worker`.
- [x] `alembic upgrade head` & `seed_defaults` chạy sạch, đủ 20 bảng + 5 bots + 5 collections.
- [x] Xác thực được cả **Bearer JWT** (từ Mobile) lẫn **HTTP-only Cookie `token`** (từ `Picare_Hub_Client`) qua Core gRPC `:50051`.
- [x] Toàn bộ test `pytest`, `ruff check`, `pyright` xanh 100%.
