# Picare Core AI Server (`services/core_ai`) & Web Playground — Master Documentation

> **Tài liệu kỹ thuật triển khai chi tiết cho hệ thống AI trung tâm của hệ sinh thái Picare.**
>
> - **Backend Service:** `Picare_Core_Server/services/core_ai/` (Python 3.12 · FastAPI · `uvloop` · SQLAlchemy 2.0 Async · `pgvector` · Redis + ARQ)
> - **Web Playground UI:** `Picare_Hub_Client` (`/dashboard/ai-playground/*` — React 19 · Vite 7 · Tailwind v4 · TanStack Query · Private UI Auth)
> - **Mobile Client:** `Picare_Office_Mobile` (Đội Trợ Lý 3D `Prototype-1` → `Prototype-5`, xem đặc tả tại [AI_ASSISTANT_SQUAD_PROTOTYPES.md](file:///Users/it_picare/it_develop/picare_repo/Picare_Office_Mobile/docs/AI_ASSISTANT_SQUAD_PROTOTYPES.md))
> - **Kiến trúc tổng quan & Audit repo cũ:** Xem [picare_ai_server_architecture_blueprint.md](../picare_ai_server_architecture_blueprint.md)
> - **Triết lý triển khai:** **Làm kỹ từng tầng, không làm vội.** Mọi phase đều có tiêu chí nghiệm thu (Exit Criteria), kiểm thử tự động (Unit + Integration + RBAC Security) và công cụ soi lỗi (X-Ray / Retrieval Lab) đi kèm trước khi chuyển phase kế tiếp.

---

## 1. Bản Đồ Tài Liệu (Documentation Map)

### A. Đặc Tả Kỹ Thuật Nền Tảng (Core Specifications)

| Tài liệu | Phạm vi & Nội dung chính |
| :--- | :--- |
| [01-database-schema.md](./01-database-schema.md) | Thiết kế PostgreSQL 16 + `pgvector` + `pg_trgm` + `unaccent`: đầy đủ DDL 20 bảng (6 domain), HNSW/GIN indexes, chiến lược denormalize RBAC, retention policy và quy tắc migration Alembic. |
| [02-api-sse-websocket-contracts.md](./02-api-sse-websocket-contracts.md) | Hợp đồng Auth kép (Cookie + Bearer + Service Token + gRPC `VerifyToken`), chuẩn hoá Role, toàn bộ REST APIs (`/api/v1`), SSE Chat Stream, SSE Redis Pub/Sub Jobs, WebSocket Live (`/ws/v1/live`), và Bridge tới Core Socket.IO. |
| [03-rag-memory-engineering.md](./03-rag-memory-engineering.md) | Đặc tả thuật toán RAG 2.0 (7 tầng truy xuất, SQL RRF chuẩn, Contextual Retrieval, Parent-Child, Smart Vision OCR vs `core_ocr`), Shared Member Memory Brain 3 tầng có Debounce, CEO Dual-Context và Model Router. |
| [04-hub-client-playground-spec.md](./04-hub-client-playground-spec.md) | Thiết kế tích hợp Web Playground vào `Picare_Hub_Client`: route policy cho `privateUiBuild` + Nginx `/_private_ui_auth`, Fetch SSE client `withCredentials`, kiến trúc 6 Workspace (Chat X-Ray, Knowledge Studio, Retrieval Lab, Prompt A/B, Memory Inspector, Golden Eval). |

### B. Lộ Trình Triển Khai Chi Tiết Theo Phase (`phases/`)

| Phase | Tài liệu chi tiết | Trọng tâm kỹ thuật | Phụ thuộc | Trạng thái |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | [phase-0-foundation-and-infra.md](./phases/phase-0-foundation-and-infra.md) | Khung `services/core_ai` (`uv`, FastAPI), Docker `ai-postgres` (`pgvector`) + `ai-redis`, Migration 20 bảng, Seed 5 Bots, Core gRPC (`Auth` + `S3`), Dual Auth + Role Normalizer, Healthchecks & Test Harness. | Core Server gRPC | `Done` |
| **Phase 1** | [phase-1-llm-router-streaming-and-chat-core.md](./phases/phase-1-llm-router-streaming-and-chat-core.md) | `LlmProvider` (`Gemini` + `OpenAI-compat`), `ModelRouter`, `StreamMoodParser`, Working Memory Redis, Chat SSE (`POST /chat/stream`), Cancel Multi-Worker, Prompt Versioning + **Hub Playground Tab 1 (Chat) & Tab 4 (Prompt)**. | Phase 0 | `Planned` |
| **Phase 2** | [phase-2-ingestion-pipeline-and-knowledge-studio.md](./phases/phase-2-ingestion-pipeline-and-knowledge-studio.md) | ARQ Worker + Persistent SSE Redis Pub/Sub, S3 Upload + Document Versioning, Parsers (`pymupdf4llm`, `docling`, `docx` có bảng, `openpyxl`), Dual OCR (`Gemini Vision` + `core_ocr`), Parent-Child + Contextualizer + Embedding `halfvec(1536)` + Dual FTS + **Hub Playground Tab 2 (Knowledge Studio)**. | Phase 0, 1 | `Planned` |
| **Phase 3** | [phase-3-hybrid-rag-reranking-and-retrieval-lab.md](./phases/phase-3-hybrid-rag-reranking-and-retrieval-lab.md) | `QueryPlanner` (Multi-turn Rewrite + Intent + Glossary), SQL Hybrid Search RBAC-first + RRF ($k=60$), Multilingual Reranker API (`Jina v2` / `Cohere v3.5`) + Cutoff Gate, Small-to-Big Parent Expander, Full X-Ray Trace + **Hub Playground Tab 3 (Retrieval Lab) & Full X-Ray Drawer**. | Phase 1, 2 | `Planned` |
| **Phase 4** | [phase-4-shared-memory-ceo-hybrid-and-tools.md](./phases/phase-4-shared-memory-ceo-hybrid-and-tools.md) | Shared Member Memory Brain 3 tầng (Redis + Persona JSONB + Semantic Facts + Debounce ARQ + `ceo_private` isolation), CEO `Prototype-5` Dual-Context (Internal + Google Search Grounding), Read-only Internal Tools + Audit, Gemini Context Caching + **Hub Playground Tab 5 (Memory Inspector)**. | Phase 3 | `Planned` |
| **Phase 5** | [phase-5-eval-analytics-mobile-and-core-bridge.md](./phases/phase-5-eval-analytics-mobile-and-core-bridge.md) | Golden Q&A Eval Suite + LLM-as-a-Judge (`Recall@5`, `MRR`, `Faithfulness`), Cost/TTFT/Feedback Telemetry, **Hub Playground Tab 6 (Eval & Analytics) + A/B Arena**, kết nối thật `Picare_Office_Mobile`, Core Redis Event Bus → Socket.IO Bridge, Production Hardening. | Phase 4 | `Planned` |
| **Phase 6** | [phase-6-local-gpu-and-realtime-websocket.md](./phases/phase-6-local-gpu-and-realtime-websocket.md) | Local GPU Hybrid Routing (`vLLM`/`Ollama` + `bge-m3` + `bge-reranker-v2-m3`), Strict `local_only` Air-Gap Policy cho Finance/HR, Native WebSocket `/ws/v1/live/{bot_id}` (Voice Live Barge-in & Human-in-the-Loop Tool Approvals). | Phase 5 + GPU | `Future` |

---

## 2. Các Quyết Định Kiến Trúc Đã Chốt (Architecture Decision Records — ADR)

| ADR | Quyết định đã khoá | Lý do & Ràng buộc |
| :--- | :--- | :--- |
| **ADR-001** | **Backend đặt tại `Picare_Core_Server/services/core_ai/`** (port `8020`) | Đồng bộ chuẩn microservice nội bộ giống `services/core_ocr/` (port `8010`), dùng chung Docker network `picare-dev-network` / `picare-network` nhưng có `Dockerfile` và `docker-compose.ai.yml` triển khai độc lập. |
| **ADR-002** | **Web Playground đặt trong `Picare_Hub_Client`** (`/dashboard/ai-playground/*`) | Tận dụng sẵn hệ thống đăng nhập Hub (HTTP-only Cookie + `privateUiBuild` + Nginx `/_private_ui_auth`), React 19, Tailwind v4, TanStack Query, `react-markdown`, `remark-gfm`, `chart.js`, Jotai. |
| **ADR-003** | **PostgreSQL AI tách container riêng (`pgvector/pgvector:pg16`)** | Database `picare_ai_db` tách hẳn khỏi `picare_core_db` để thao tác build HNSW index, bulk embed và FTS không ảnh hưởng latency giao dịch Core Hub. |
| **ADR-004** | **Python 3.12 thuần Async — KHÔNG dùng `LlamaIndex` / `LangChain`** | Gọi thẳng `google-genai` (Async) và `openai` (Async), SQLAlchemy 2.0 (`asyncpg`), `httpx` HTTP/2. Kiểm soát 100% prompt, streaming, grounding, độ trễ và debug X-Ray; triệt tiêu hoàn toàn hộp đen từ `Medimate-RAG-Service`. |
| **ADR-005** | **ARQ trên Redis 7 làm Background Worker** | Tái sử dụng Redis sẵn có của Core Server cho cả 4 việc: Working Memory, Debounce Timer, SSE Pub/Sub đa worker và ARQ Ingestion/Memory/Eval Queue — không phải vận hành cụm Temporal nặng nề. |
| **ADR-006** | **Reranker: API đa ngôn ngữ trước → Local GPU sau** | Giai đoạn đầu dùng **Jina Reranker v2 Multilingual** (hoặc **Cohere Rerank v3.5**) qua HTTP/2 async (~120–180ms, 0 GB RAM local); xây sẵn `BaseReranker` adapter để Phase 6 cắm `BAAI/bge-reranker-v2-m3` tự host không sửa logic retrieval. |
| **ADR-007** | **OCR 2 nhánh theo mức độ bảo mật dữ liệu** | PDF scan / chữ ký tay thuộc collection `cloud_allowed` dùng **Gemini 2.5 Flash Vision** (xuất Markdown giữ cấu trúc bảng ~99% chính xác); collection `local_only` tự động định tuyến sang **`http://core-ocr:8010`** nội bộ. |
| **ADR-008** | **Auth kép (Bearer JWT + Cookie `token`) & Role Normalizer** | Mobile gửi `Authorization: Bearer`, `Picare_Hub_Client` gửi HTTP-only `Cookie: token=...`, dịch vụ nội bộ gửi `X-Service-Token`. Tất cả đều đi qua `AuthService.VerifyToken` gRPC (cache Redis 60s) và chuẩn hoá về danh sách Canonical Roles chung. |

---

## 3. Quy Tắc Bất Di Bất Dịch (Non-Negotiable Engineering Rules)

1. **Cấm cắt cụt embedding:** `chunk_max_tokens` (Child = 300–450 tokens) PHẢI luôn nhỏ hơn ít nhất 4x `embedding_model.max_tokens` (`gemini-embedding-001` = 2,048 tokens; `bge-m3` = 8,192 tokens). Bắt buộc có unit test assert giới hạn này.
2. **Cấm rò rỉ RBAC:** Mọi truy vấn RAG và Memory PHẢI lọc quyền ở tầng SQL **trước** khi tính ANN/FTS và **trước** khi gửi context cho LLM. Nhân sự không thuộc role `ceo` tuyệt đối không bao giờ nhìn thấy `prototype-5`, tài liệu `ceo_only` hoặc namespace `ceo_private`.
3. **Cấm lưu secret plaintext vào JSONB:** Bảng `ai_model_routes` chỉ lưu `secret_env_key` (tên biến môi trường / secret ref), tuyệt đối không lưu API key thô vào DB hay trả ra bất kỳ response/log nào.
4. **Cấm lưu hoặc phát raw AWS S3 URL:** Tuân thủ quy chuẩn Anti-403 của Picare — mọi tài liệu và ảnh đính kèm chỉ lưu `s3_key` (lấy qua `Picare Core S3Service` gRPC), khi tải xuống luôn stream qua gRPC hoặc cấp presigned URL ngắn hạn đã kiểm tra quyền.
5. **Cấm chạy blocking I/O trong FastAPI Event Loop:** Mọi lời gọi DB (`asyncpg`), Redis (`redis.asyncio`), HTTP (`httpx.AsyncClient`), gRPC (`grpc.aio`), SDK AI (`client.aio`) phải 100% non-blocking; tác vụ CPU nặng (parse PDF/DOCX/Excel) bắt buộc chạy trong ARQ Worker hoặc `asyncio.to_thread()`.
6. **Mọi thay đổi RAG/Prompt phải đo được bằng số:** Không sửa prompt hay tham số retrieval theo cảm tính — mọi bản cập nhật trước khi Publish cho Mobile đều chạy qua **Retrieval Lab** và **Golden Eval Dataset** để kiểm chứng `Recall@5`, `Faithfulness` và `TTFT`.
