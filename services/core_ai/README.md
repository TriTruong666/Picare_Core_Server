# Picare Core AI (`services/core_ai`)

Standalone Async Python AI Server (FastAPI + `uvloop` + SQLAlchemy 2.0 Async + `pgvector` + Redis/ARQ + Picare Core gRPC).

> Tài liệu kiến trúc và lộ trình đầy đủ: [`../../docs/core_ai/README.md`](../../docs/core_ai/README.md)

## Quickstart (Local Development)

### 1. Khởi chạy hạ tầng & stack AI bằng Docker Compose

Từ thư mục gốc `Picare_Core_Server/`:

```bash
docker compose -f docker-compose.ai.yml up -d --build
```

Stack gồm 4 container cô lập hoàn toàn với Core Hub DB/Redis:
- `picare-ai-postgres-dev` (`pgvector/pgvector:pg16`, host port `127.0.0.1:5438`)
- `picare-ai-redis-dev` (`redis:7-alpine`, host port `127.0.0.1:6386`)
- `picare-core-ai-api-dev` (FastAPI + `uvloop`, host port `127.0.0.1:8020`)
- `picare-core-ai-worker-dev` (ARQ Async Worker)

### 2. Chạy Migration & Idempotent Seed

Từ thư mục `Picare_Core_Server/services/core_ai/`:

```bash
uv sync --dev
uv run alembic upgrade head
uv run python -m app.scripts.seed_defaults
```

### 3. Regenerate gRPC Contracts từ `Picare_Core_Server/proto/auth.proto`

```bash
./scripts/gen_proto.sh
```

### 4. Kiểm thử & Kiểm tra tĩnh (Lint + Typecheck + Pytest)

```bash
uv run ruff check .
uv run pyright
uv run pytest -v
```
