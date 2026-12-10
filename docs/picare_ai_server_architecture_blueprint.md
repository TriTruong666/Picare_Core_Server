# Kiến Trúc Tổng Thể: Picare Core AI Server (Python) & Web Playground

> **Mục tiêu:** Thiết kế mới hoàn toàn **Python AI Server** đặt trong hệ sinh thái `Picare_Core_Server/services/` (tương đồng chuẩn `core_ocr`), phục vụ đồng thời **Đội Trợ Lý 3D (`Prototype-1` → `Prototype-5`) trên Mobile** và **Web Playground UI** để test, soi lỗi RAG (X-Ray), quản trị tri thức và đánh giá chất lượng tự động.

---

## Phần 1. "Khám Nghiệm Tử Thi" Repo Cũ (`Medimate-RAG-Service`): Tại Sao Query & Trả Lời Kém?

Sau khi kiểm toán trực tiếp mã nguồn và file PDF mẫu trong `Medimate-RAG-Service`, nguyên nhân khiến hệ thống cũ trả lời "ngu" phân bổ khoảng **80% do lỗi thiết kế đường ống RAG** và **20% do đặc thù tài liệu nội bộ chưa được tiền xử lý đúng cách**.

> [!CAUTION]
> **Sát thủ số 1 (Lỗi nghiêm trọng nhất):** Cấu hình cắt đoạn (`chunk_size = 1024` tokens) lớn gấp **8 lần** giới hạn đọc tối đa của model embedding (`128` tokens). Khoảng **85–88% nội dung phía sau của MỖI chunk đã bị cắt bỏ âm thầm (silently truncated)** trước khi tạo vector!

### 1.1. 7 Lỗi Cốt Lõi Trong Mã Nguồn Cũ (Đã Xác Minh Trực Tiếp)

| # | Lỗi kỹ thuật trong `Medimate-RAG-Service` | Vị trí mã nguồn | Tác động thực tế lên câu trả lời |
| :--- | :--- | :--- | :--- |
| **1** | **Embedding quá yếu & cắt cụt 88% nội dung chunk:** Dùng `paraphrase-multilingual-MiniLM-L12-v2` (384 chiều, `max_seq_length = 128` tokens) nhưng lại dùng `SentenceSplitter(chunk_size=1024, chunk_overlap=150)`. | [config.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/core/config.py#L57), [document_service.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/document_service.py#L60-L62), [embedding.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/models/embedding.py#L50) | Vector chỉ đại diện cho ~2–3 dòng đầu tiên của chunk; 900 tokens phía sau hoàn toàn "tàng hình" với tìm kiếm ngữ nghĩa. |
| **2** | **Reranker KHÔNG hỗ trợ tiếng Việt & không lọc rác:** Dùng `BAAI/bge-reranker-base` (chỉ train cho **Tiếng Anh & Tiếng Trung**, khác hẳn bản đa ngôn ngữ `bge-reranker-v2-m3`), hardcode `top_n=3`, không có ngưỡng cắt điểm (`min_score`). | [config.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/core/config.py#L58), [model_loader.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/model_loader.py#L124-L160) | Chấm điểm sai cho tiếng Việt, đẩy đoạn đúng xuống dưới và luôn nhồi 3 đoạn rác (kể cả điểm âm) vào prompt LLM. |
| **3** | **Hybrid Search sai toán học & FTS dùng phép `AND` toàn câu:** Cộng thô `0.7 * cosine + 0.3 * ts_rank` (lệch thang điểm), dùng `websearch_to_tsquery('simple', :query)` đòi hỏi chunk phải chứa **tất cả** mọi từ trong câu hỏi (kể cả từ nối *"khi", "có", "được", "không"*), rồi lọc `score >= 0.5`. | [rag_engine.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/rag_engine.py#L59-L80), [rag_config.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/models/rag_config.py#L47) | 95% câu hỏi tự nhiên làm Keyword Search trả về **0 dòng** → điểm tổng bị nhân 0.7 → nếu cosine < 0.714 là bị `threshold = 0.5` loại sạch → báo không tìm thấy dữ liệu. |
| **4** | **Parser làm mất trắng bảng biểu Word & hỏng layout PDF:** DOCX chỉ lặp `doc.paragraphs` (**bỏ qua hoàn toàn `doc.tables`**); PDF dùng `pypdf` thuần (dính chữ 2 cột, không OCR file scan, gộp tất cả các trang thành 1 chuỗi nên mất số trang `page: N/A`); không hỗ trợ `.xlsx`/`.csv`. | [file_service.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/file_service.py#L15-L52) | Bảng giá, bảng chiết khấu, KPI trong DOCX mất 100%; chữ ký/cột trong PDF bị trộn (kiểm chứng trên file thật trang 4: `NGƯỜI CAM KẾT ĐẠI DIỆN CÔNG TY ÔNG NGUYỄN THÀNH TRUNG`). |
| **5** | **Chunking mù ngữ cảnh (Mất tiêu đề mục khi qua trang):** Không giữ phân cấp Heading cha, không dùng Parent-Child dù DB có sẵn cột `parent_node_id` (luôn `level=0`). | [document_service.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/document_service.py#L616-L666) | Trên file PDF thật [phu_luc_cam_ket_trach_nhiem_livestream](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/data/raw_data/projects/00000000-0000-4000-8000-000000000001/environments/00000000-0000-4000-8000-000000000002/phu_luc_cam_ket_trach_nhiem_livestream-9d10c22f-4855-48e4-a3f3-b55f1227bfbf-789e4128ca65-ky_tay.pdf), đầu trang 2 chỉ là list `• Chắc chắn khỏi • Bao khỏi...` mất tiêu đề Mục III ở trang 1 → chunk trở thành danh sách vô nghĩa. |
| **6** | **Mất trí nhớ theo lượt & không viết lại câu hỏi (Query Rewrite):** `ChatRequest` không lưu lịch sử hội thoại, không có bước viết lại câu hỏi theo ngữ cảnh chat trước đó. | [chat.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/api/endpoints/chat.py#L55-L68), [chat_service.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/chat_service.py#L185-L231) | Hỏi tiếp *"Còn về công dụng thì sao?"* → hệ thống đi tìm đúng 6 chữ đó trong vector DB → lạc đề hoàn toàn. |
| **7** | **Kiến trúc Runtime bị nghẽn & không stream thật:** Dùng `LlamaIndex` đen hộp + `psycopg2` đồng bộ chặn Event Loop của FastAPI; `/chat/completion` set `streaming=False`; `SSEService._queues` lưu trong RAM nên hỏng khi chạy nhiều worker. | [chat.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/api/endpoints/chat.py#L35), [sse_service.py](file:///Users/it_picare/it_develop/picare_repo/Medimate-RAG-Service/app/services/sse_service.py#L10) | Phản hồi chậm, không thấy chữ chạy, không mở rộng được multi-worker và không thể debug từng bước retrieval. |

### 1.2. Tài Liệu Nạp Vào Có Vấn Đề Gì Không?

Tài liệu thật của doanh nghiệp Việt Nam (như file PDF phụ lục livestream trong repo) vốn có 4 đặc điểm "khó nhai" với RAG cơ bản:
1. **Danh sách bullet kéo dài qua nhiều trang** (tiêu đề Mục nằm ở trang trước, nội dung ở trang sau).
2. **Bản scan / ký tay / bảng biểu phức tạp** (ví dụ đuôi `-ky_tay.pdf`, bảng báo giá Excel/Word, hợp đồng có 2 cột chữ ký).
3. **Từ viết tắt & mã nội bộ dày đặc** (`PIC`, `PLCKTN`, `COGS`, `SKU`, `OMS/WMS/SFA`).
4. **Nhiều phiên bản tài liệu chồng chéo** (nếu nạp bản cũ lẫn bản mới mà không đánh dấu `is_latest` / `effective_from`, AI sẽ trả lời lẫn lộn giữa chính sách cũ và mới).

**Kết luận:** Bạn **KHÔNG cần viết lại toàn bộ tài liệu công ty bằng tay**, chỉ cần nâng cấp pipeline Ingestion (Contextual Enrichment + Parent-Child + Layout/Vision OCR + Versioning) và giữ kỷ luật gắn metadata cơ bản (Phòng ban, Quyền xem, Ngày hiệu lực, Bảng thuật ngữ viết tắt).

---

## Phần 2. Kiến Trúc Tổng Thể: Picare Core AI Server (`services/core_ai`)

### 2.1. Vị Trí & Cách Tích Hợp Vào Hệ Sinh Thái `Picare_Core_Server`

Đặt service mới tại:
`Picare_Core_Server/services/core_ai/` (song song với `services/core_ocr/`, chạy cổng nội bộ `8020`) và Web Playground tại `Picare_Core_Server/services/core_ai_playground/` (hoặc repo client riêng nối vào cổng `8020`).

```mermaid
flowchart TB
    subgraph Clients["Kênh Giao Tiếp (Clients)"]
        Mobile["Picare Office Mobile\n(5 Prototypes 3D + Markdown SSE)"]
        Playground["Web AI Playground UI\n(Chat X-Ray + Knowledge Studio + Eval)"]
        CoreHub["Picare Core Hub / Office / OMS / WMS"]
    end

    subgraph AI_API["services/core_ai (FastAPI + uvloop :8020)"]
        Gateway["Auth & RBAC Middleware\n(gRPC VerifyToken + Redis Cache)"]
        REST["REST Control & Data Plane"]
        SSE["SSE Streaming Engine\n(POST Chat Stream + GET Redis PubSub)"]
        WS["WebSocket Gateway\n(Voice Live / Barge-in / Approvals)"]
        Orchestrator["AI Orchestrator & RAG 2.0 Engine"]
        Router["Unified Model Router\n(Cloud Gemini <-> Local vLLM/Ollama)"]
    end

    subgraph Workers["ARQ Async Workers (Redis Queue)"]
        IngestW["Ingestion Worker\n(Parse -> Vision OCR -> Chunk -> Contextualize -> Embed)"]
        MemW["Memory Extractor Worker\n(Redis Debounce -> Persona & Facts)"]
        EvalW["Eval & Benchmark Worker\n(LLM-as-a-Judge Scoring)"]
    end

    subgraph Infra["Hạ Tầng Dùng Chung & Riêng"]
        PG["PostgreSQL 16 + pgvector\n(picare_ai_db: HNSW + GIN FTS + pg_trgm)"]
        Redis["Redis 7\n(Working Memory, PubSub, ARQ, Rate Limit)"]
        CoreGRPC["Picare Core gRPC :50051\n(AuthService + S3Service)"]
        CoreOCR["services/core_ocr :8010\n(Local OCR cho tài liệu mật)"]
        CoreSocket["Picare Core Socket.IO\n(Push Notification / Async Alerts)"]
    end

    subgraph Providers["LLM & Search Providers"]
        Gemini["Google AI Studio Paid\n(Gemini 2.5 Flash/Pro + Embedding + Search Grounding)"]
        RerankAPI["Reranker\n(Jina v2 / Cohere v3.5 / Local bge-reranker-v2-m3)"]
        LocalGPU["Local GPU (Phase 5)\n(vLLM / Ollama OpenAI-Compatible)"]
    end

    Mobile --> REST & SSE & WS
    Playground --> REST & SSE & WS
    CoreHub --> REST & SSE

    Gateway --> CoreGRPC & Redis
    REST & SSE & WS --> Orchestrator
    Orchestrator --> PG & Redis & Router & RerankAPI
    Router --> Gemini & LocalGPU

    IngestW --> CoreGRPC & CoreOCR & Gemini & PG & Redis
    MemW --> Gemini & PG & Redis
    EvalW --> Orchestrator & Gemini & PG

    Workers -. "Redis Event Bus" .-> CoreSocket
```

### 2.2. Tại Sao Bỏ Hoàn Toàn `LlamaIndex` / `LangChain` & Chọn Stack Python Thuần?

| Thành phần | Công nghệ chọn (2026 Optimal) | Lý do chọn thay thế repo cũ |
| :--- | :--- | :--- |
| **Web Runtime** | **Python 3.12 + `uv` + FastAPI + `uvicorn[standard]` (`uvloop`)** | 100% bất đồng bộ (`async/await`), không block event loop, `uv` build image Docker nhanh gấp 10x. |
| **ORM & DB** | **SQLAlchemy 2.0 Async (`asyncpg`) + Alembic + `pgvector`** | Thay `psycopg2` đồng bộ; `halfvec(1536)` tiết kiệm 50% RAM cho HNSW index và truy vấn nhanh hơn. |
| **Background Jobs** | **`arq` (Async Redis Queue)** | Nhẹ hơn Temporal gấp nhiều lần cho quy mô 40–500 nhân sự, tận dụng ngay Redis sẵn có của Core Server, hỗ trợ retry/timeout/progress native async. |
| **LLM SDK (Direct)** | **`google-genai` (Async) + `openai` (Async cho vLLM/Ollama)** | Không dùng wrapper đen hộp (`LlamaIndex`/`LangChain`). Kiểm soát 100% prompt, Google Search Grounding, Context Caching, streaming token và debug X-Ray từng millisecond. |
| **Document Parsing** | **`pymupdf4llm` + `docling` + `python-docx` (body walker) + `openpyxl`/`pandas` + Gemini Vision / `core-ocr`** | Giữ nguyên cấu trúc Heading & bảng Markdown; tự động OCR trang scan ký tay; đọc đầy đủ cả bảng lẫn đoạn văn trong Word/Excel. |
| **Embedding** | **`gemini-embedding-001`** (`output_dimensionality=1536`, phân tách `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) *(Phase 5 Local: `BAAI/bge-m3`)* | Đọc tới 2,048 tokens không bị cắt cụt; tiếng Việt SOTA; chi phí siêu rẻ (~`\$0.15`/1M tokens). |
| **Reranker** | **API `Cohere rerank-v3.5` / `Jina reranker-v2-multilingual`** *(hoặc self-host `BAAI/bge-reranker-v2-m3`)* | Hiểu tiếng Việt xuất sắc, không ngốn CPU của API container, độ trễ ~120–180ms. |
| **Auth & Storage** | **Picare Core gRPC (`AuthService` + `S3Service`)** | Đồng bộ 100% user, role ([role.enum.js](file:///Users/it_picare/it_develop/picare_repo/Picare_Core_Server/src/common/enum/role.enum.js)), và kho lưu trữ S3 Private (tuân thủ chống lỗi 403). |

---

## Phần 3. Thiết Kế Pipeline RAG 2.0 ("Không Bao Giờ Trả Lời Ngu")

### 3.1. Luồng Nạp Tài Liệu Thông Minh (Offline Ingestion Pipeline)

Mỗi tài liệu khi upload qua Web Playground hoặc đồng bộ từ Picare Office đi qua **6 bước bền vững** trên `ARQ Worker` (bắn tiến độ realtime qua Redis Pub/Sub → SSE):

1. **Validate & Upload S3:** Kiểm tra MIME/magic-bytes, tính `sha256`, upload lên S3 qua `Picare Core S3Service` gRPC. Nếu cùng mã tài liệu nhưng bản mới hơn → đánh dấu `version + 1` và chuyển bản cũ thành `is_latest = false`.
2. **Smart Layout-Aware Parsing → Clean Markdown:**
   - **PDF thường:** `pymupdf4llm` xuất Markdown theo từng trang (giữ nguyên `page_number` và bảng biểu).
   - **PDF scan / ảnh / chữ ký tay:** Tự động kiểm tra mật độ text từng trang (`len(text) < 60` hoặc trang là ảnh scan) → render trang ra PNG 200 DPI → gọi **Gemini 2.5 Flash Vision** (chế độ Cloud) hoặc **`core-ocr:8010`** (chế độ Local-only) để bóc ra Markdown sạch sẽ.
   - **DOCX:** Duyệt tuần tự XML `doc.element.body` để giữ đúng thứ tự xen kẽ giữa **Heading (`H1/H2/H3`)**, **Paragraph**, và **Table** (chuyển `doc.tables` thành Markdown Table chuẩn).
   - **XLSX / CSV:** `openpyxl` + `pandas` xuất từng Sheet thành các bảng Markdown kèm tiêu đề cột lặp lại nếu bảng quá dài + sinh bản tóm tắt schema/tổng quan số liệu.
3. **Structure-Aware Parent-Child Chunking:**
   - **Parent Chunk (`kb_parent_chunks`):** Gom trọn vẹn theo mục/điều khoản (`##`, `###`, `Điều 1`, `IV. Nhóm từ cấm...`), kích thước **1,000–2,000 tokens**, **tuyệt đối không cắt đôi bảng biểu**.
   - **Child Chunk (`kb_chunks`):** Cắt nhỏ từ Parent thành **300–450 tokens** (overlap 60 tokens) để vector search bắt nét chính xác từng ý chi tiết.
4. **Contextual Header Enrichment (Kỹ thuật Contextual Retrieval):**
   - Dùng `gemini-2.5-flash-lite` (siêu rẻ, chạy batch song song) tạo 1–2 dòng ngữ cảnh đầu chunk gắn cố định vào đầu mỗi Child Chunk trước khi embed và tạo FTS.
   - *Ví dụ thực tế với file livestream trang 2 của bạn:*
     - **Trước (Ngu):** `• Chắc chắn khỏi • Bao khỏi • Bao đẹp • Không hiệu quả hoàn tiền...`
     - **Sau (Thông minh):** `[Tài liệu: Phụ lục Cam kết Trách nhiệm Livestream (004/07/2026) | Hiệu lực: 07/2026 | Mục III: Nhóm từ cấm về cam kết hiệu quả tuyệt đối — KHÔNG ĐƯỢC PHÁT BIỂU] • Chắc chắn khỏi • Bao khỏi • Bao đẹp...`
5. **Dual Vector + Vietnamese FTS Indexing:**
   - Tạo embedding từ `enriched_content` với `task_type="RETRIEVAL_DOCUMENT"`.
   - Tạo 2 cột `TSVECTOR`: `fts_vi` (giữ dấu tiếng Việt, `simple`) và `fts_unaccent` (đã bỏ dấu bằng `immutable_unaccent`, hỗ trợ user gõ không dấu kiểu *"tu cam livestream"*).
   - Denormalize `allowed_roles`, `department`, `is_latest` trực tiếp lên bảng `kb_chunks` để SQL lọc RBAC tốc độ micro-giây.

### 3.2. Luồng Truy Xuất & Trả Lời 7 Tầng (Online Inference Pipeline)

```mermaid
sequenceDiagram
    participant C as Client (Mobile / Playground)
    participant API as FastAPI SSE Endpoint
    participant R as Redis (Working Mem & Cache)
    participant P as Planner (Flash-Lite)
    participant DB as Postgres (pgvector + FTS)
    participant RR as Reranker (Multilingual)
    participant LLM as Model Router (Gemini / vLLM)

    C->>API: POST /api/v1/chat/stream (JWT, bot_id, message)
    API-->>C: event: meta (run_id, conversation_id)
    API-->>C: event: status ("Đang phân tích câu hỏi...")

    par Chạy song song bằng asyncio.gather
        API->>R: Lấy 8-12 tin nhắn gần nhất (Working Memory)
        API->>DB: Lấy User Persona (JSONB) + Glossary Terms
    end

    API->>P: Query Rewrite + Intent Classification + Keyword Extract (~150ms)
    Note over P: Intent: chitchat | internal_rag | tool_data | hybrid_ceo_global

    alt Cần tra cứu nội bộ / CEO Hybrid
        API-->>C: event: status ("Đang tra cứu tài liệu nội bộ...")
        par Truy xuất song song
            API->>DB: Vector Search (Top-30 Child, RBAC filter) + FTS OR/Unaccent (Top-30) -> RRF Top-20
            API->>DB: Semantic Memory Facts (Top-5 theo user_id)
            opt Nếu có Tool Data
                API->>API: Gọi Internal Read-Only APIs (Finance/HR/Sales)
            end
        end
        API->>RR: Rerank Top-20 -> Top-5 (cutoff >= 0.30)
        API->>DB: Small-to-Big: Lấy Parent Chunks đầy đủ & loại trùng
    end

    API->>LLM: Stream Generate (System + Persona + Facts + Parent Context + History + Grounding nếu P5)
    LLM-->>API: "[MOOD:approve] ### Tóm tắt..."
    API-->>C: event: bot_state (mood: "approve")
    loop Token Streaming
        LLM-->>API: Markdown delta
        API-->>C: event: chunk (delta)
    end
    API-->>C: event: sources (Internal Docs + Web URLs)
    opt Chế độ Playground Debug
        API-->>C: event: trace (RRF vs Rerank scores, latencies, prompt tokens)
    end
    API-->>C: event: done (usage, cost_usd)
    API--)R: Enqueue ARQ Memory Extraction (có Debounce 4-5 lượt / 3 phút)
```

### 3.3. Công Thức SQL Hybrid Search + RRF Chuẩn Xác (Khắc Phục Lỗi Repo Cũ)

Thay vì cộng thô `0.7 * cosine + 0.3 * ts_rank` và dùng `AND` toàn câu:
- Tách từ khóa sạch (đã bỏ stopword tiếng Việt) nối bằng toán tử **`OR`** (`|`) cho `to_tsquery` (cả bản có dấu `fts_vi` và không dấu `fts_unaccent`) + kết hợp `pg_trgm` cho mã số/SKU (`004/07/2026`, `SKU-123`).
- Hợp nhất bằng **Reciprocal Rank Fusion (RRF, $k = 60$)**:
  $$\text{RRF}(d) = \frac{w_{\text{vec}}}{60 + \text{rank}_{\text{vec}}(d)} + \frac{w_{\text{fts}}}{60 + \text{rank}_{\text{fts}}(d)}$$
- **Không cắt bằng ngưỡng cosine cứng trước Rerank**; đưa đủ Top-20 qua **Multilingual Cross-Encoder Reranker** rồi mới áp ngưỡng chất lượng trên điểm chuẩn hóa `[0, 1]` (ví dụ `rerank_score >= 0.30`).

---

## Phần 4. Thiết Kế Cơ Sở Dữ Liệu (PostgreSQL 16 + `pgvector` + `pg_trgm` + `unaccent`)

Database riêng tên `picare_ai_db` (chạy trên container `pgvector/pgvector:pg16` để index HNSW không cạnh tranh RAM/IOPS với `picare_core_db`). Toàn bộ bảng dùng `UUIDv7` (sắp xếp được theo thời gian, tối ưu B-Tree index), `TIMESTAMPTZ`, quản lý bằng **Alembic**.

### 4.1. Sơ Đồ Quan Hệ Thực Thể (ERD Tổng Quan)

```mermaid
erDiagram
    ai_bots ||--o{ ai_prompt_versions : has_versions
    ai_model_routes ||--o{ ai_bots : default_route
    kb_collections ||--o{ kb_documents : contains
    kb_documents ||--o{ kb_parent_chunks : splits_into_parents
    kb_parent_chunks ||--o{ kb_chunks : splits_into_children
    kb_documents ||--o{ kb_ingestion_jobs : tracked_by
    chat_conversations ||--o{ chat_messages : contains
    chat_messages ||--o| chat_traces : debugged_by
    ai_bots ||--o{ chat_conversations : handles
    user_memory_personas ||--o{ user_memory_facts : enriches
    eval_datasets ||--o{ eval_cases : defines
    eval_datasets ||--o{ eval_runs : runs
    eval_runs ||--o{ eval_results : records
```

### 4.2. Chi Tiết 6 Nhóm Bảng (SQLAlchemy 2.0 Async Models)

#### Nhóm 1: Registry Đội Trợ Lý (`Prototype-1..5`), Prompt Versioning & Model Routing

1. **`ai_bots`**
   - `id` (`VARCHAR(50)`, PK — ví dụ `prototype-1` → `prototype-5`)
   - `code`, `display_name`, `specialty`, `avatar_pack_meta` (`JSONB` — URLs/assets 3D, moods hỗ trợ `["idle","wave","thinking","celebrate","sad","angry"]`)
   - `allowed_roles` (`TEXT[]`, NOT NULL — ánh xạ chuẩn `UserRoles` từ Core: ví dụ `prototype-5` khóa cứng `['ceo']`, `prototype-2` là `['finance','ceo','admin']`)
   - `default_route_id` (`UUID`, FK → `ai_model_routes.id`)
   - `escalation_route_id` (`UUID`, nullable — model nâng cấp khi gặp câu phức tạp, ví dụ P2 nâng từ Flash lên Pro)
   - `enable_rag` (`BOOLEAN`), `enable_web_search` (`BOOLEAN` — chỉ `true` cho `prototype-5`), `enable_memory` (`BOOLEAN`), `enabled_tools` (`TEXT[]`), `default_collection_ids` (`UUID[]`)
   - `active_prompt_version_id` (`UUID`, nullable), `is_active` (`BOOLEAN`), `created_at`, `updated_at`

2. **`ai_prompt_versions`** *(Bất biến khi đã publish — hỗ trợ Draft, A/B Test và Rollback 1 click)*
   - `id` (`UUID`, PK), `bot_id` (`VARCHAR(50)`, FK → `ai_bots.id`)
   - `version_number` (`INT`), `status` (`draft | published | archived`)
   - `system_prompt` (`TEXT`), `formatting_contract` (`TEXT` — chuẩn Markdown + thẻ `[MOOD:...]`), `rag_config` (`JSONB`: `{"top_k_vector": 30, "top_k_fts": 30, "rrf_top_n": 20, "rerank_top_n": 5, "min_rerank_score": 0.30, "temperature": 0.2, "thinking_budget": 0}`)
   - `context_cache_name` (`VARCHAR(255)`, nullable — tên Gemini Context Cache nếu có)
   - `created_by` (`VARCHAR(100)`), `published_at` (`TIMESTAMPTZ`), `created_at`

3. **`ai_model_routes`** *(Tách biệt cấu hình provider — KHÔNG bao giờ lưu plaintext API Key lộ ra response)*
   - `id` (`UUID`, PK), `name` (`VARCHAR(100)`, unique — ví dụ `gemini-fast`, `gemini-pro`, `local-qwen-32b`)
   - `provider` (`google_genai | openai_compat | vllm | ollama | cohere | jina`)
   - `capability` (`chat | embedding | rerank | vision_ocr`)
   - `model_name` (`VARCHAR(150)` — ví dụ `gemini-2.5-flash`, `gemini-embedding-001`)
   - `base_url` (`VARCHAR(255)`, nullable — dùng cho Local `vLLM`/`Ollama`)
   - `secret_env_key` (`VARCHAR(100)` — chỉ lưu tên biến môi trường/Secret Vault reference, ví dụ `GEMINI_API_KEY`, tuyệt đối không lưu raw secret vào JSONB!)
   - `residency_policy` (`cloud_only | local_only | local_then_cloud | cost_optimized`)
   - `fallback_route_id` (`UUID`, self-FK nullable), `max_context_tokens` (`INT`), `max_output_tokens` (`INT`), `price_input_per_1m` (`NUMERIC(10,4)`), `price_output_per_1m` (`NUMERIC(10,4)`), `is_active` (`BOOLEAN`)

#### Nhóm 2: Knowledge Base & Hierarchical Hybrid RAG

4. **`kb_collections`**
   - `id` (`UUID`, PK), `slug` (`VARCHAR(100)`, unique), `name` (`VARCHAR(200)`), `description` (`TEXT`)
   - `department` (`VARCHAR(50)` — `general | hr | finance | sales | ecom | marketing | logistics | ceo_only`)
   - `visibility` (`public | department | role_restricted | ceo_only`)
   - `allowed_roles` (`TEXT[]`, NOT NULL)
   - `residency_policy` (`cloud_allowed | local_only` — phục vụ Phase 5 chặn đẩy tài liệu mật ra Cloud)
   - `is_active` (`BOOLEAN`), `created_by`, `created_at`, `updated_at`

5. **`kb_documents`**
   - `id` (`UUID`, PK), `collection_id` (`UUID`, FK → `kb_collections.id`)
   - `title` (`VARCHAR(300)`), `doc_code` (`VARCHAR(100)`, nullable — ví dụ `004/07/2026/PLCKTNLIVESTREAM/PIC`)
   - `file_name` (`VARCHAR(300)`), `s3_key` (`VARCHAR(500)` — lưu key S3 từ Core gRPC, KHÔNG lưu raw presigned URL), `mime_type`, `file_ext`, `file_size_bytes` (`BIGINT`), `checksum_sha256` (`VARCHAR(64)`)
   - `status` (`uploaded | queued | parsing | chunking | embedding | indexed | failed`)
   - `version` (`INT`, default 1), `is_latest` (`BOOLEAN`, default `true`), `superseded_by_id` (`UUID`, nullable)
   - `effective_from` (`DATE`, nullable), `effective_to` (`DATE`, nullable)
   - `department` (`VARCHAR(50)`), `allowed_roles` (`TEXT[]`), `tags` (`TEXT[]`)
   - `parse_engine` (`pymupdf4llm | docling | gemini_vision | core_ocr | docx_walker | openpyxl`)
   - `page_count` (`INT`), `chunk_count` (`INT`), `parsed_markdown_s3_key` (`VARCHAR(500)` — lưu lại bản Markdown sau parse để xem trên Playground mà không cần parse lại!)
   - `error_message` (`TEXT`, nullable), `meta` (`JSONB`), `uploaded_by`, `indexed_at`, `created_at`, `updated_at`

6. **`kb_parent_chunks`** *(Đoạn ngữ cảnh cha — giữ nguyên mục lớn & bảng biểu)*
   - `id` (`UUID`, PK), `document_id` (`UUID`, FK → `kb_documents.id` ON DELETE CASCADE)
   - `parent_index` (`INT`), `section_path` (`TEXT` — ví dụ `Phụ lục Livestream > IV. Nhóm từ cấm về công dụng mỹ phẩm`)
   - `heading` (`TEXT`), `content_md` (`TEXT`), `has_table` (`BOOLEAN`)
   - `page_start` (`INT`), `page_end` (`INT`), `token_count` (`INT`), `meta` (`JSONB`)

7. **`kb_chunks`** *(Đơn vị truy xuất Child — có sẵn cột RBAC denormalized để lọc trực tiếp trước ANN)*
   - `id` (`UUID`, PK), `document_id` (`UUID`, FK CASCADE), `parent_chunk_id` (`UUID`, FK → `kb_parent_chunks.id` CASCADE), `collection_id` (`UUID`, FK)
   - `chunk_index` (`INT`), `raw_content` (`TEXT`), `contextual_header` (`TEXT`), `enriched_content` (`TEXT`)
   - `embedding` (`HALFVEC(1536)` — index `HNSW` với `halfvec_cosine_ops`, `m=16, ef_construction=128`)
   - `embedding_model` (`VARCHAR(100)`), `embedding_dim` (`INT`)
   - `fts_vi` (`TSVECTOR` — index `GIN`), `fts_unaccent` (`TSVECTOR` — index `GIN`)
   - `allowed_roles` (`TEXT[]` — index `GIN`), `department` (`VARCHAR(50)`), `is_latest` (`BOOLEAN`), `is_active` (`BOOLEAN`)
   - `page_number` (`INT`), `token_count` (`INT`), `meta` (`JSONB`), `created_at`

8. **`kb_glossary_terms`** *(Từ điển viết tắt & đồng nghĩa nội bộ Picare)*
   - `id` (`UUID`, PK), `term` (`VARCHAR(100)`, unique — ví dụ `COGS`, `PLCKTN`, `PIC`), `expansion` (`TEXT`), `synonyms` (`TEXT[]`), `department` (`VARCHAR(50)`), `is_active` (`BOOLEAN`)

9. **`kb_ingestion_jobs`**
   - `id` (`UUID`, PK), `document_id` (`UUID`, FK CASCADE), `arq_job_id` (`VARCHAR(100)`)
   - `status` (`queued | running | succeeded | failed | cancelled`), `stage` (`VARCHAR(50)`), `progress` (`INT`, 0–100)
   - `stage_timings_ms` (`JSONB`), `ocr_pages` (`INT`), `total_tokens_embedded` (`INT`), `error_detail` (`TEXT`), `triggered_by`, `started_at`, `finished_at`, `created_at`

#### Nhóm 3: Hội Thoại, Tin Nhắn & RAG X-Ray Trace

10. **`chat_conversations`**
    - `id` (`UUID`, PK), `user_id` (`VARCHAR(100)`, indexed), `user_role` (`VARCHAR(50)`), `bot_id` (`VARCHAR(50)`, FK → `ai_bots.id`)
    - `title` (`VARCHAR(255)`), `source_channel` (`mobile | web_playground | office_web | onboarding_demo`)
    - `simulated_role` (`VARCHAR(50)`, nullable — chỉ cho Admin giả lập role khi test trên Playground)
    - `summary` (`TEXT`, nullable — tóm tắt hội thoại dài), `message_count` (`INT`), `last_message_at` (`TIMESTAMPTZ`), `archived_at` (`TIMESTAMPTZ`), `created_at`

11. **`chat_messages`**
    - `id` (`UUID`, PK), `conversation_id` (`UUID`, FK CASCADE), `turn_index` (`INT`)
    - `role` (`user | assistant | tool`), `content` (`TEXT`), `mood` (`VARCHAR(30)`, nullable)
    - `citations` (`JSONB` — mảng `[{id, type: "internal"|"web", doc_id, title, dept, page, section, snippet, url, score}]`)
    - `tool_calls` (`JSONB`), `attachments` (`JSONB` — lưu `s3_key`, không lưu raw URL)
    - `model_used` (`VARCHAR(120)`), `provider` (`VARCHAR(50)`), `prompt_version_id` (`UUID`, nullable)
    - `input_tokens` (`INT`), `output_tokens` (`INT`), `cached_tokens` (`INT`), `ttft_ms` (`INT`), `total_ms` (`INT`), `cost_usd` (`NUMERIC(10,6)`)
    - `feedback_score` (`SMALLINT`: `-1 | 0 | 1`), `feedback_note` (`TEXT`), `created_at`

12. **`chat_traces`** *(Xương sống của Web Playground X-Ray — giữ lại 30 ngày hoặc vô thời hạn cho Playground)*
    - `id` (`UUID`, PK), `message_id` (`UUID`, unique FK → `chat_messages.id` CASCADE), `run_id` (`VARCHAR(64)`)
    - `raw_query` (`TEXT`), `rewritten_query` (`TEXT`), `detected_intent` (`VARCHAR(50)`), `extracted_keywords` (`TEXT[]`)
    - `vector_hits` (`JSONB`), `fts_hits` (`JSONB`), `rrf_candidates` (`JSONB`), `rerank_results` (`JSONB`), `selected_parent_ids` (`UUID[]`)
    - `memory_snapshot` (`JSONB` — persona + facts đã inject), `web_grounding_meta` (`JSONB`)
    - `assembled_prompt_preview` (`TEXT` — có thể redact ở PROD, bật full ở Playground)
    - `stage_latencies_ms` (`JSONB`: `{"auth": 4, "rewrite": 140, "hybrid_sql": 28, "rerank": 155, "ttft": 680, "total": 2410}`)
    - `created_at`

#### Nhóm 4: Bộ Não Ghi Nhớ Dùng Chung (`Shared Member Memory Brain`)

13. **`user_memory_personas`** *(Tầng 2 — Structured Member Persona, giới hạn < 300 tokens)*
    - `user_id` (`VARCHAR(100)`, PK), `namespace` (`VARCHAR(30)`, PK — `standard | ceo_private`)
    - `persona_json` (`JSONB` — `{"address_style": "anh/em", "tone": "ngắn gọn, đi thẳng số liệu", "format_pref": "bảng + bullet", "role_focus": "...", "work_habits": [...]}`)
    - `version` (`INT`), `last_extracted_at` (`TIMESTAMPTZ`), `updated_at`

14. **`user_memory_facts`** *(Tầng 3 — Semantic Long-Term Facts)*
    - `id` (`UUID`, PK), `user_id` (`VARCHAR(100)`, indexed), `namespace` (`VARCHAR(30)`)
    - `category` (`preference | habit | project_context | goal | constraint`)
    - `fact_text` (`TEXT`), `embedding` (`HALFVEC(1536)` — HNSW index)
    - `access_scope` (`shared_squad | bot_only | ceo_only`), `source_bot_id` (`VARCHAR(50)`), `source_conversation_id` (`UUID`)
    - `confidence` (`FLOAT`), `is_active` (`BOOLEAN`), `expires_at` (`TIMESTAMPTZ`, nullable), `created_at`, `updated_at`

#### Nhóm 5: Tool Audit & Usage Metering

15. **`ai_tool_audit_logs`**: `id`, `run_id`, `user_id`, `user_role`, `bot_id`, `tool_name`, `arguments_redacted` (`JSONB`), `result_status`, `latency_ms`, `approved_by`, `created_at`.
16. **`ai_usage_daily`**: `usage_date` (`DATE`), `user_id`, `bot_id`, `model_name`, `provider`, `request_count`, `input_tokens`, `output_tokens`, `cached_tokens`, `total_cost_usd`, `avg_ttft_ms` (PK composite).

#### Nhóm 6: Đánh Giá Chất Lượng Tự Động (Playground Evaluation)

17. **`eval_datasets`** & **`eval_cases`**: Lưu bộ câu hỏi vàng (`question`, `expected_answer`, `expected_doc_ids`, `must_include_terms`, `must_not_include_terms`, `bot_id`, `test_role`).
18. **`eval_runs`** & **`eval_results`**: Lưu lịch sử chạy benchmark theo từng `prompt_version_id` / `model_route_id`, chấm điểm `recall_at_5`, `mrr`, `faithfulness_score`, `relevance_score`, `avg_ttft_ms`, `total_cost_usd`.

---

## Phần 5. Cấu Trúc Thư Mục & Tầng Services (`services/core_ai`)

```text
Picare_Core_Server/services/core_ai/
├── pyproject.toml                  # Quản lý bằng uv (Python 3.12)
├── Dockerfile                      # Multi-stage, non-root, chạy được cả API & Worker
├── docker-compose.ai.yml           # ai-postgres (pgvector), core-ai-api, core-ai-worker
├── alembic.ini & alembic/          # Migrations chuẩn, KHÔNG BAO GIỜ auto drop/create_all
├── app/
│   ├── main.py                     # FastAPI factory, lifespan (pool DB/Redis/HTTP2), CORS, middlewares
│   ├── worker.py                   # Entrypoint ARQ Worker (ingest, memory, eval queues)
│   ├── core/
│   │   ├── config.py               # Pydantic Settings v2 (strict validation)
│   │   ├── database.py             # AsyncEngine (asyncpg) + AsyncSessionLocal
│   │   ├── redis.py                # Redis async client, PubSub helper, distributed rate limit
│   │   ├── auth.py                 # gRPC VerifyToken + Redis cache (60s) + RBAC guards
│   │   ├── s3_client.py            # gRPC client kết nối Picare Core S3Service
│   │   └── telemetry.py            # Structured JSON logging + Correlation ID + OpenTelemetry
│   ├── models/                     # SQLAlchemy 2.0 ORM models (6 domain files)
│   ├── schemas/                    # Pydantic v2 DTOs (request, response, SSE event schemas)
│   ├── api/
│   │   ├── v1/
│   │   │   ├── chat.py             # POST /chat/stream (SSE), /chat/cancel, conversations CRUD, feedback
│   │   │   ├── bots.py             # GET /bots (lọc theo role), prompt versions, publish/rollback
│   │   │   ├── knowledge.py        # Collections, documents upload/re-index/version, chunks inspector, glossary
│   │   │   ├── retrieval_lab.py    # POST /playground/search-compare (Vector vs FTS vs RRF vs Rerank)
│   │   │   ├── memory.py           # Xem/sửa/xóa Persona & Facts, trigger manual extraction
│   │   │   ├── models_router.py    # CRUD model routes, health check Cloud/Local GPU
│   │   │   ├── evals.py            # Datasets, cases, trigger eval run, scorecards
│   │   │   ├── events.py           # GET /events/stream (Persistent SSE cho ingestion/eval logs)
│   │   │   └── analytics.py        # Usage, cost, TTFT, feedback metrics
│   │   └── ws/
│   │       └── live.py             # WS /ws/v1/live/{bot_id} (Voice Live / Barge-in / Approvals)
│   ├── services/
│   │   ├── orchestrator.py         # Điều phối luồng chat 7 tầng + asyncio.gather + trace builder
│   │   ├── query_planner.py        # Query Rewrite (multi-turn) + Intent Router + Keyword Extractor
│   │   ├── ingestion/
│   │   │   ├── pipeline.py         # Orchestrate Parse -> OCR -> Chunk -> Contextualize -> Embed
│   │   │   ├── parsers.py          # PyMuPDF4LLM, Docling, DOCX body+table walker, OpenPyXL
│   │   │   ├── vision_ocr.py       # Gemini Vision OCR / core-ocr fallback cho PDF scan
│   │   │   ├── chunker.py          # Structure-aware Parent-Child Markdown chunker
│   │   │   └── contextualizer.py   # Sinh Contextual Header batch bằng Flash-Lite
│   │   ├── retrieval/
│   │   │   ├── hybrid_search.py    # SQL pgvector + FTS OR/unaccent + pg_trgm + RRF + RBAC filter
│   │   │   ├── reranker.py         # Adapter: Cohere / Jina API / Local bge-reranker-v2-m3
│   │   │   └── expander.py         # Small-to-Big Parent expansion + token budget deduplication
│   │   ├── llm/
│   │   │   ├── base.py             # Abstract LlmProvider (stream_chat, generate_json, embed)
│   │   │   ├── gemini_provider.py  # google-genai async (Streaming, Grounding, Context Cache, Vision)
│   │   │   ├── openai_provider.py  # openai async (vLLM / Ollama Local GPU / OpenRouter)
│   │   │   ├── router.py           # Bot-level & Residency-aware Model Router + Fallback Chain
│   │   │   └── stream_parser.py    # Bộ đệm ~24 byte bóc [MOOD:...] sạch sẽ, không lọt ra UI
│   │   ├── memory/
│   │   │   ├── working.py          # Redis sliding window (TTL 2h)
│   │   │   ├── retriever.py        # Load Persona JSONB + Top-5 Semantic Facts theo namespace/RBAC
│   │   │   └── extractor.py        # Redis Debounce (4-5 turns / 3m) + Async Fact/Persona Upsert
│   │   ├── tools/
│   │   │   ├── registry.py         # Tool declaration & RBAC permission verifier
│   │   │   ├── core_office_tools.py# Read-only connectors tới Picare Office/OMS/WMS/SFA
│   │   │   └── squad_delegate.py   # Cho phép P1/P5 lấy tóm tắt chuyên môn từ P2/P3/P4
│   │   ├── eval_service.py         # Chạy bộ test tự động + LLM-as-a-Judge
│   │   └── event_bus.py            # Redis Pub/Sub cho SSE multi-worker & bridge tới Core Socket.IO
│   └── tests/                      # Unit + Integration (pgvector testcontainer) + Retrieval eval tests
```

---

## Phần 6. Đặc Tả Chi Tiết Giao Thức: REST API vs SSE vs WebSocket / Socket

Nguyên tắc vàng: **Dùng đúng giao thức cho đúng việc — không nhồi mọi thứ vào Socket, cũng không cố ép REST xử lý realtime.**

| Giao thức | Dùng cho bài toán nào? | Lý do kỹ thuật |
| :--- | :--- | :--- |
| **REST API** (`/api/v1/...`) | CRUD hội thoại, danh sách 5 bot, upload file, chỉnh sửa prompt/chunk/memory, Retrieval Lab, Eval, Analytics, hủy request. | Chuẩn hóa, dễ cache, dễ test Swagger/OpenAPI, tương thích mọi client. |
| **SSE — Request Stream** (`POST /api/v1/chat/stream`) | **Luồng chat chính** của Mobile App & Web Playground (Status → 3D Mood → Token Markdown → Sources → Trace → Done). | Chuẩn công nghiệp (OpenAI/Gemini/Anthropic); truyền được `Authorization: Bearer` header; đi xuyên Nginx/Cloudflare/HTTP2 mượt mà; hỗ trợ streaming trên React Native (`expo/fetch`) & Web (`fetch` ReadableStream). |
| **SSE — Persistent Event Stream** (`GET /api/v1/events/stream`) | Theo dõi tiến độ **Ingestion tài liệu** (Parse → OCR → Embed), tiến độ chạy **Batch Eval**, thông báo **Memory Updated** trên Web Playground. | Kênh 1 chiều Server → Client siêu nhẹ, nối qua **Redis Pub/Sub** nên chạy đa worker không bao giờ mất event như repo cũ. |
| **Core Socket.IO Bridge** *(qua Redis Event Bus)* | Thông báo bất đồng bộ khi tác vụ dài chạy nền hoàn tất (ví dụ: CEO Executive Briefing định kỳ, báo cáo tài chính phân tích xong khi user đã tắt màn hình chat). | Tái sử dụng **ngay** hạ tầng Socket.IO & Push Notification đang chạy sẵn ở `Picare_Core_Server` ([sse_publisher.service.js](file:///Users/it_picare/it_develop/picare_repo/Picare_Core_Server/src/services/sse_publisher.service.js)), không dựng thêm 1 server Socket.IO thừa. |
| **Native WebSocket** (`/ws/v1/live/{bot_id}`) | **Tương tác 2 chiều độ trễ siêu thấp (Phase 4/5):** Voice Chat realtime (Gemini Live API / cắt lời barge-in), tương tác 3D trạng thái tức thì, và **Human-in-the-Loop Tool Approval** (AI tạm dừng hỏi CEO xác nhận trước khi thực thi action). | Chỉ WebSocket mới truyền được luồng binary audio 2 chiều + ngắt (interrupt) trong < 20ms. |

### 6.1. Danh Mục REST APIs Chính (`/api/v1`)

| Nhóm | Method & Endpoint | Mô tả & Quyền hạn |
| :--- | :--- | :--- |
| **Chat** | `POST /api/v1/chat/stream` | Gửi tin nhắn & nhận SSE stream (hỗ trợ `conversation_id`, `bot_id`, `attachments`, `playground_options`). |
| | `POST /api/v1/chat/runs/{run_id}/cancel` | Hủy tức thì luồng đang generate qua cờ Redis `ai:cancel:{run_id}` (chạy chuẩn multi-worker). |
| | `GET /api/v1/conversations` · `GET/DELETE /{id}` · `GET /{id}/messages` | Lịch sử hội thoại của user (tách cờ `is_playground`). |
| | `POST /api/v1/messages/{id}/feedback` | Gửi đánh giá `👍 / 👎` + ghi chú (đẩy vào hàng chờ cải thiện RAG). |
| | `GET /api/v1/messages/{id}/trace` | Lấy toàn bộ RAG X-Ray trace của 1 câu trả lời (`Admin / Playground`). |
| **Bots & Prompts** | `GET /api/v1/bots` | Danh sách đội trợ lý 3D **đã lọc cứng theo role** của user (nhân viên thường tuyệt đối không thấy `prototype-5`). |
| | `GET/POST /api/v1/bots/{bot_id}/prompts` | Quản lý version Prompt Draft (`Admin`). |
| | `POST /api/v1/bots/{bot_id}/prompts/{ver_id}/publish` | Publish / Rollback Prompt + bắn sự kiện Redis xóa cache tức thì (`Admin`). |
| **Knowledge Studio** | `CRUD /api/v1/kb/collections` | Quản lý kho tri thức theo phòng ban & `allowed_roles` (`Admin`). |
| | `POST /api/v1/kb/documents/upload` | Upload đơn/nhiều file (PDF/DOCX/XLSX/MD/TXT) → đẩy S3 gRPC → enqueue ARQ Ingestion Job. |
| | `GET /api/v1/kb/documents` · `GET /{id}` · `DELETE /{id}` | Danh sách, trạng thái version, xem Markdown đã parse, xóa sạch cả S3 + chunks. |
| | `POST /api/v1/kb/documents/{id}/reindex` | Nạp lại tài liệu khi nâng cấp chunker/embedding hoặc bật OCR. |
| | `GET /api/v1/kb/documents/{id}/chunks` · `PATCH /api/v1/kb/chunks/{chunk_id}` | Soi Parent/Child chunks + Contextual Header, cho phép chỉnh sửa nóng 1 chunk lỗi và re-embed ngay. |
| | `CRUD /api/v1/kb/glossary` | Quản lý từ điển viết tắt nội bộ Picare (`Admin`). |
| **Playground Lab** | `POST /api/v1/playground/search-compare` | **Không gọi LLM** — nhập câu hỏi, giả lập `role`, trả về song song 4 cột: `Vector-only`, `FTS-only`, `RRF Hybrid`, `After Rerank` kèm điểm số từng chunk! |
| | `POST /api/v1/playground/ab-compare` | Chạy song song 2 cấu hình (Prompt v1 vs v2 hoặc Gemini Flash vs Local Qwen) trên cùng câu hỏi. |
| **Shared Memory** | `GET/PATCH /api/v1/memory/me/persona` | Xem/chỉnh sửa gu giao tiếp cá nhân (hoặc Admin soi theo `user_id` trên Playground). |
| | `GET/DELETE /api/v1/memory/me/facts` | Xem/xóa từng sự kiện dài hạn mà trợ lý đã học (minh bạch quyền riêng tư). |
| | `POST /api/v1/playground/memory/{user_id}/extract-now` | Kích hoạt trích xuất memory ngay lập tức bỏ qua debounce để test. |
| **Models & Evals** | `CRUD /api/v1/models/routes` · `POST /{id}/health` | Cấu hình Router Cloud/Local GPU, kiểm tra độ trễ kết nối. |
| | `CRUD /api/v1/evals/datasets` · `POST /evals/runs` · `GET /evals/runs/{id}` | Tạo bộ câu hỏi vàng & chạy chấm điểm tự động. |
| **System** | `GET /health/live` · `GET /health/ready` | Kiểm tra liveness & readiness (PG, Redis, gRPC Core, Model Router). |

### 6.2. Hợp Đồng Sự Kiện SSE Cho Chat (`POST /api/v1/chat/stream`)

Bắt buộc set response headers: `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no` (chống Nginx gộp buffer làm giật stream!).

```text
event: meta
data: {"run_id": "run_01J...", "conversation_id": "uuid", "message_id": "uuid", "bot_id": "prototype-2"}

event: status
data: {"step": "rewriting", "message": "Đang phân tích câu hỏi..."}

event: status
data: {"step": "retrieving", "message": "Đang tra cứu tài liệu Tài chính nội bộ..."}

event: bot_state
data: {"bot_id": "prototype-2", "mood": "approve"}

event: chunk
data: {"delta": "### Tóm tắt biến động COGS tháng 11\n\n| Nhóm hàng | Kế hoạch | Thực tế |\n| :--- | :--- | :--- |\n"}

event: sources
data: {"items": [{"id": 1, "type": "internal", "doc_id": "uuid", "title": "Báo cáo COGS T11.xlsx", "dept": "finance", "page": 2, "section": "Sheet Tổng hợp", "score": 0.89, "snippet": "..."}, {"id": 2, "type": "web", "title": "Báo cáo thị trường 2027", "url": "https://..."}]}

event: trace
data: {"rewritten_query": "...", "intent": "internal_rag", "rrf_count": 20, "rerank_passed": 4, "latencies_ms": {"rewrite": 135, "hybrid_sql": 24, "rerank": 148, "ttft": 640, "total": 2150}}

event: done
data: {"usage": {"input_tokens": 2150, "output_tokens": 420, "cached_tokens": 1200, "cost_usd": 0.00048}, "model": "gemini-2.5-flash", "provider": "google_genai"}
```

> [!TIP]
> **Xử lý thẻ `[MOOD:...]` ở đầu stream:** `StreamMoodParser` đệm tối đa ~24 ký tự đầu (hoặc tới khi gặp `]` hoặc ký tự đầu không phải `[`). Nếu khớp `^\[MOOD:([a-z_]+)\]\s*`, lập tức phát `event: bot_state` và loại bỏ thẻ khỏi chuỗi trả về; nếu không khớp, xả thẳng buffer ra `event: chunk` không thêm độ trễ.

### 6.3. Hợp Đồng WebSocket (`/ws/v1/live/{bot_id}` — Cho Phase 4/5 Voice & Approvals)

- **Auth:** Gửi JWT trong first frame `{"type": "auth", "token": "..."}` (tránh lộ token trên URL query log) hoặc cookie/header khi kết nối nội bộ.
- **Client → Server events:** `chat.send`, `chat.interrupt` (ngắt lời tức thì), `audio.chunk` (PCM16 base64/binary), `tool.approval_decision` (`{"approval_id": "...", "approved": true}`), `ping`.
- **Server → Client events:** `status`, `bot_state`, `text.delta`, `audio.delta`, `tool.approval_required`, `sources`, `turn.complete`, `error`, `pong`.

---

## Phần 7. Thiết Kế UI Web Playground (`core_ai_playground`)

Stack khuyên dùng: **React 19 + Vite + TypeScript + Tailwind CSS + shadcn/ui + React Query + Recharts + React Markdown (`remark-gfm`)** — gọn nhẹ, tải tức thì, chia thành **6 không gian làm việc (Tabs)**:

| Tab Playground | Tính năng cốt lõi giúp không bao giờ "mù" khi tinh chỉnh AI |
| :--- | :--- |
| **1. Chat & RAG X-Ray** *(Màn hình chính)* | **Cột trái:** Chọn `Prototype-1..5`, thanh **Giả lập Role** (`Intern / HR / Finance / Sales / CEO`) để test bảo mật RBAC ngay trên web, công tắc bật/tắt Memory, RAG, Web Search, chọn Model Route, hiển thị Markdown + Bảng + Source Chips + Badge Mood 3D.<br>**Cột phải (X-Ray Drawer):** Hiển thị trực quan *Câu hỏi đã viết lại* → *Waterfall độ trễ từng bước (ms)* → *Top-20 RRF vs Top-5 sau Rerank (thanh điểm màu xanh/đỏ)* → *Parent Chunks đã nhồi* → *Memory đã nạp* → *Chi phí `\$` từng tin nhắn*. |
| **2. Knowledge Studio** | Kéo thả upload hàng loạt PDF/DOCX/XLSX/MD; thanh tiến độ SSE realtime từng bước (`Parse → OCR → Chunk → Contextualize → Embed`); trình xem **Document Inspector** so sánh song song *Bản Markdown đã bóc* vs *Parent Sections* vs *Child Chunks + Contextual Header*; hỗ trợ sửa nóng 1 chunk hoặc quản lý version cũ/mới. |
| **3. Retrieval Lab** *(Thử tìm kiếm không tốn tiền LLM)* | Gõ câu hỏi bất kỳ + chọn Role → bấm Search → hiện **4 cột song song**: `Vector Search` | `FTS Keyword (có/không dấu)` | `RRF Fusion` | `Sau Reranker`. Phát hiện chính xác trong 1 giây xem lỗi nằm ở parser, embedding, keyword, hay reranker! |
| **4. Prompt & Model A/B Arena** | Trình sửa System Prompt có Version History (`Draft / Published / Rollback`), tinh chỉnh `top_k`, `min_rerank_score`, `temperature`; chế độ **Split A/B** chạy 1 câu hỏi qua 2 cấu hình cùng lúc (ví dụ `Gemini 2.5 Flash` vs `Gemini 2.5 Pro` hoặc `Prompt v1` vs `v2`) để so sánh tốc độ và chất lượng. |
| **5. Memory Brain Inspector** | Tra cứu theo `user_id`: xem Tầng 1 (Redis Working Window), Tầng 2 (`Persona JSONB` có thể sửa tay), Tầng 3 (Danh sách `Semantic Facts` kèm độ tương đồng khi test query), nút **Force Extract Memory** để kiểm tra thuật toán học thói quen hoạt động đúng hay chưa. |
| **6. Golden Eval & Analytics** | Quản lý bộ câu hỏi kiểm chuẩn (ví dụ 30 câu hỏi thật về Livestream, HR, COGS, CEO); bấm **Run Eval** để máy tự chấm *Recall@5, Faithfulness, Relevance, TTFT, Cost*; biểu đồ theo dõi chi phí token hằng ngày và danh sách tin nhắn bị user bấm 👎 từ Mobile. |

---

## Phần 8. Lộ Trình Triển Khai Chi Tiết Theo Phase (Python AI Server + Playground)

| Phase | Mục tiêu & Deliverable cụ thể | Tiêu chí nghiệm thu (Exit Criteria) |
| :--- | :--- | :--- |
| **Phase 0: Foundation & Core Integration** *(2–3 ngày)* | - Khởi tạo `Picare_Core_Server/services/core_ai/` (`uv`, Python 3.12, FastAPI + `uvloop`, Alembic, Docker Compose với `pgvector/pgvector:pg16`).<br>- Tạo đầy đủ migration 6 nhóm bảng + extensions (`vector`, `pg_trgm`, `unaccent`).<br>- Kết nối `Picare Core gRPC` (`AuthService` + `S3Service`) + Mock dev mode; Seed 5 `ai_bots` (`Prototype-1..5`) + Prompt v1. | - `GET /health/ready` xanh 100%.<br>- Xác thực JWT thật từ Core Hub và lọc đúng `GET /api/v1/bots` theo từng `UserRole` (`ceo` thấy 5 bot, `intern` không thấy `P2/P5`). |
| **Phase 1: Streaming Engine & Basic Playground** *(3–4 ngày)* | - Xây `LlmProvider` (`GeminiProvider` async + `OpenAiCompatProvider` sẵn cho Phase 5) & `ModelRouter`.<br>- Xây `POST /api/v1/chat/stream` với `StreamMoodParser` (bóc `[MOOD:...]`), Working Memory Redis, lịch sử hội thoại DB, hủy stream qua Redis.<br>- Dựng khung **Web Playground UI** (Tab 1 Chat + X-Ray cơ bản + Tab 4 Prompt Studio). | - TTFT < 1.0s trên `gemini-2.5-flash`.<br>- Markdown bảng biểu chạy mượt, `[MOOD:...]` đổi trạng thái không bao giờ lọt chữ ra UI.<br>- Đổi Prompt trên Playground có hiệu lực ngay lập tức. |
| **Phase 2: RAG 2.0 Ingestion & Retrieval Lab** *(5–7 ngày)* | - Dựng **ARQ Worker** + Redis Pub/Sub `GET /api/v1/events/stream`.<br>- Triển khai Parsers (`pymupdf4llm`, `docling`, `docx` có bảng, `openpyxl`, **Gemini Vision OCR** cho PDF scan).<br>- Triển khai **Parent-Child Chunker + Contextual Header (Flash-Lite) + `gemini-embedding-001` (1536 halfvec) + Dual FTS (`vi` + `unaccent`) + RRF + Multilingual Reranker**.<br>- Xây Tab 2 **Knowledge Studio** & Tab 3 **Retrieval Lab** trên Web Playground. | - Nạp lại file PDF livestream mẫu và tài liệu bảng biểu Word/Excel thật của Picare.<br>- Hỏi cả câu có dấu, không dấu, mã văn bản, và câu hỏi nối tiếp nhiều lượt → Retrieval Lab đạt Recall@5 > 90%, không bịa thông tin khi tài liệu không có. |
| **Phase 3: Shared Memory Brain, CEO Hybrid & Tools** *(4–5 ngày)* | - Triển khai **Shared Memory** 3 tầng + ARQ Extractor có **Redis Debounce** (4–5 lượt / 3 phút) + cô lập namespace `ceo_private`.<br>- Bật **Dual-Context (Internal RAG + Google Search Grounding)** cho `Prototype-5` kèm phân tách chip nguồn `[Internal]` / `[Web]`.<br>- Gắn Read-only Tools đầu tiên (HR/Finance/Sales summary) + Tab 5 **Memory Inspector**. | - Chat 5 lượt với `Prototype-1` về gu trình bày → chuyển sang `Prototype-2` lập tức nhớ gu mà không cần nhắc lại.<br>- `Prototype-5` trả lời câu hỏi chiến lược trích dẫn rõ cả nguồn nội bộ lẫn link Web thật. |
| **Phase 4: Golden Eval, Mobile Integration & Core Bridge** *(4–5 ngày)* | - Xây Tab 6 **Golden Eval & Analytics** (chạy 30+ câu test chuẩn của Picare tự động chấm điểm).<br>- Nối **Mobile App (`Picare_Office_Mobile`)** vào `POST /api/v1/chat/stream` (thay demo mock) + nối **Redis Event Bus** sang `Picare_Core_Server` Socket.IO cho thông báo tác vụ dài.<br>- Tối ưu Gemini **Context Caching** cho bộ nội quy dùng nhiều. | - Bộ Golden Eval đạt điểm Faithfulness > 92% và Recall@5 > 90%.<br>- App Mobile chạy chat thật với 5 bot 3D mượt mà, chi phí token hiển thị minh bạch trên Dashboard. |
| **Phase 5: Local GPU Hybrid Routing & Live WebSocket** *(Khi nâng cấp hạ tầng)* | - Cắm `vLLM` / `Ollama` (Qwen2.5/3 / DeepSeek) vào `OpenAiCompatProvider` + self-host `BAAI/bge-reranker-v2-m3` & `bge-m3`.<br>- Bật policy `local_only` cho tài liệu Tài chính/HR nhạy cảm (0 byte rời server nội bộ).<br>- Mở WebSocket `/ws/v1/live/{bot_id}` cho Voice Live (barge-in) và luồng duyệt hành động Agent (Human-in-the-Loop). | - Chuyển đổi Cloud ↔ Local chỉ bằng cấu hình `ai_model_routes` trên Playground, không sửa code Mobile/Web. |
