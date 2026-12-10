# 01. Thiết Kế Cơ Sở Dữ Liệu — Picare Core AI (`picare_ai_db`)

> **Engine:** PostgreSQL 16 (`pgvector/pgvector:pg16`) tách biệt hoàn toàn với `picare_core_db`.
> **Extensions bắt buộc:** `vector` (pgvector ≥ 0.7 hỗ trợ `halfvec` + HNSW), `pg_trgm`, `unaccent`.
> **ORM & Migration:** SQLAlchemy 2.0 Async (`asyncpg`) + Alembic. Tuyệt đối **KHÔNG** dùng `Base.metadata.create_all()` hoặc auto-drop trên runtime.

---

## 1. Quy Ước Thiết Kế Bắt Buộc

1. **Khóa chính:** Dùng `UUID` (sinh `UUIDv7` từ Python ở tầng application để index B-Tree tuần tự, chống phân mảnh trang đĩa; bảng `ai_bots` dùng natural string key như `prototype-1`..`prototype-5`).
2. **Thời gian:** Toàn bộ cột ngày giờ dùng `TIMESTAMPTZ` (UTC), mặc định `now()`.
3. **Vector Storage (`halfvec(1536)`):**
   - Dùng `gemini-embedding-001` với `output_dimensionality=1536` (Matryoshka Representation).
   - Lưu kiểu `HALFVEC(1536)` (float16) thay vì `VECTOR(1536)` (float32): **giảm 50% dung lượng RAM & đĩa**, tăng tốc độ quét HNSW ~1.6x, độ chính xác Recall@10 giữ nguyên >99.5%.
   - Luôn lưu kèm `embedding_model` và `embedding_dim` để Phase 6 có thể chuyển sang `BAAI/bge-m3` (`1024-dim`) theo chiến lược dual-column hoặc migration có kiểm soát mà không làm hỏng dữ liệu cũ.
4. **Tiếng Việt Không Dấu (`immutable_unaccent`):**
   - Postgres mặc định đánh dấu `unaccent()` là `STABLE` nên không dùng được trong `GENERATED ALWAYS AS ... STORED` hoặc expression index.
   - Bắt buộc tạo hàm wrapper `IMMUTABLE` ngay ở migration đầu tiên (`0001_init_extensions.py`):

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

CREATE OR REPLACE FUNCTION public.immutable_unaccent(text)
RETURNS text
LANGUAGE sql
IMMUTABLE PARALLEL SAFE STRICT
AS $$
  SELECT public.unaccent('public.unaccent', $1)
$$;
```

5. **Denormalize RBAC lên `kb_chunks`:**
   - Cột `allowed_roles TEXT[]`, `department VARCHAR(50)`, `is_latest BOOLEAN`, `is_active BOOLEAN`, `residency_policy VARCHAR(20)` được đồng bộ xuống từng hàng `kb_chunks` (và cập nhật transactionally khi document/collection đổi quyền hoặc có version mới).
   - **Lợi ích:** Khi truy vấn Hybrid Search, Postgres lọc ngay trên `kb_chunks` bằng GIN/B-Tree mà không cần `JOIN` qua 3 bảng trước khi quét HNSW.

---

## 2. Sơ Đồ Quan Hệ Thực Thể (ERD)

```mermaid
erDiagram
    ai_model_routes ||--o{ ai_bots : default_or_escalation
    ai_bots ||--o{ ai_prompt_versions : has_versions
    ai_bots ||--o{ chat_conversations : serves

    kb_collections ||--o{ kb_documents : groups
    kb_documents ||--o{ kb_parent_chunks : splits_to_parents
    kb_parent_chunks ||--o{ kb_chunks : splits_to_children
    kb_documents ||--o{ kb_ingestion_jobs : tracked_by

    chat_conversations ||--o{ chat_messages : contains
    chat_messages ||--o| chat_traces : inspected_by
    chat_messages ||--o{ ai_tool_audit_logs : invokes

    user_memory_personas ||--o{ user_memory_facts : scoped_by_user_ns

    eval_datasets ||--o{ eval_cases : defines
    eval_datasets ||--o{ eval_runs : executes
    eval_runs ||--o{ eval_results : scores
```

---

## 3. Chi Tiết DDL 20 Bảng (Chia Theo 6 Domain)

### Domain 1: Bot Registry, Prompt Versioning & Model Routing

#### 1.1. `ai_model_routes`
Lưu cấu hình mọi provider/model (Chat, Embedding, Reranker, Vision OCR). **KHÔNG lưu API key thô.**

```sql
CREATE TABLE ai_model_routes (
    id                  UUID PRIMARY KEY,
    name                VARCHAR(100) NOT NULL UNIQUE, -- vd: gemini-2.5-flash, gemini-2.5-pro, jina-rerank-v2, local-qwen-32b
    provider            VARCHAR(40)  NOT NULL,        -- google_genai | openai_compat | vllm | ollama | jina | cohere | local_reranker
    capability          VARCHAR(30)  NOT NULL,        -- chat | embedding | rerank | vision_ocr
    model_name          VARCHAR(150) NOT NULL,        -- vd: gemini-2.5-flash, gemini-embedding-001
    base_url            VARCHAR(255),                 -- null cho Google AI Studio; http://vllm:8000/v1 cho Local GPU
    secret_env_key      VARCHAR(100),                 -- vd: GEMINI_API_KEY, JINA_API_KEY (chỉ lưu tên env ref)
    residency_policy    VARCHAR(30)  NOT NULL DEFAULT 'cloud_allowed', -- cloud_allowed | local_only
    fallback_route_id   UUID REFERENCES ai_model_routes(id) ON DELETE SET NULL,
    max_context_tokens  INTEGER NOT NULL DEFAULT 128000,
    max_output_tokens   INTEGER NOT NULL DEFAULT 8192,
    default_params      JSONB   NOT NULL DEFAULT '{}'::jsonb, -- thinking_budget, timeout_s, output_dimensionality
    price_input_per_1m  NUMERIC(10, 4) NOT NULL DEFAULT 0,
    price_output_per_1m NUMERIC(10, 4) NOT NULL DEFAULT 0,
    price_cached_per_1m NUMERIC(10, 4) NOT NULL DEFAULT 0,
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_model_routes_provider CHECK (
        provider IN ('google_genai', 'openai_compat', 'vllm', 'ollama', 'jina', 'cohere', 'local_reranker')
    ),
    CONSTRAINT ck_model_routes_capability CHECK (
        capability IN ('chat', 'embedding', 'rerank', 'vision_ocr')
    ),
    CONSTRAINT ck_model_routes_residency CHECK (
        residency_policy IN ('cloud_allowed', 'local_only')
    )
);
```

#### 1.2. `ai_bots`
Định nghĩa 5 trợ lý 3D (`prototype-1` → `prototype-5`) và phân quyền truy cập cứng.

```sql
CREATE TABLE ai_bots (
    id                        VARCHAR(50) PRIMARY KEY, -- prototype-1 .. prototype-5
    code                      VARCHAR(50) NOT NULL UNIQUE,
    display_name              VARCHAR(120) NOT NULL,
    specialty                 VARCHAR(200) NOT NULL,
    description               TEXT NOT NULL DEFAULT '',
    allowed_roles             TEXT[] NOT NULL,          -- Canonical roles; prototype-5 = ARRAY['ceo']
    supported_moods           TEXT[] NOT NULL DEFAULT ARRAY['idle','wave','thinking','celebrate','sad','angry'],
    avatar_pack_meta          JSONB  NOT NULL DEFAULT '{}'::jsonb, -- themeColor, accentColor, silhouette, assetKeys
    default_route_id          UUID REFERENCES ai_model_routes(id) ON DELETE RESTRICT,
    escalation_route_id       UUID REFERENCES ai_model_routes(id) ON DELETE SET NULL,
    active_prompt_version_id  UUID,                     -- FK deferred sang ai_prompt_versions.id
    enable_rag                BOOLEAN NOT NULL DEFAULT TRUE,
    enable_web_search         BOOLEAN NOT NULL DEFAULT FALSE, -- chỉ TRUE cho prototype-5
    enable_memory             BOOLEAN NOT NULL DEFAULT TRUE,
    enabled_tools             TEXT[]  NOT NULL DEFAULT '{}',
    default_collection_slugs  TEXT[]  NOT NULL DEFAULT '{}',
    sort_order                INTEGER NOT NULL DEFAULT 0,
    is_active                 BOOLEAN NOT NULL DEFAULT TRUE,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_ai_bots_allowed_roles ON ai_bots USING GIN (allowed_roles);
```

#### 1.3. `ai_prompt_versions`
Lưu phiên bản Prompt bất biến khi đã publish — hỗ trợ chỉnh sửa Draft trên Hub Playground, chạy A/B test, Publish và Rollback tức thì.

```sql
CREATE TABLE ai_prompt_versions (
    id                   UUID PRIMARY KEY,
    bot_id               VARCHAR(50) NOT NULL REFERENCES ai_bots(id) ON DELETE CASCADE,
    version_number       INTEGER NOT NULL,
    status               VARCHAR(20) NOT NULL DEFAULT 'draft', -- draft | published | archived
    change_note          VARCHAR(300) NOT NULL DEFAULT '',
    system_prompt        TEXT NOT NULL,
    formatting_contract  TEXT NOT NULL, -- Quy tắc Markdown + [MOOD:xxx] + inline citation [1]
    rag_config           JSONB NOT NULL DEFAULT '{
        "top_k_vector": 30,
        "top_k_fts": 30,
        "rrf_k": 60,
        "rrf_weight_vector": 0.65,
        "rrf_weight_fts": 0.35,
        "rrf_top_n": 20,
        "rerank_top_n": 5,
        "min_rerank_score": 0.30,
        "max_context_tokens": 5000,
        "temperature": 0.2,
        "thinking_budget": 0
    }'::jsonb,
    context_cache_name   VARCHAR(255), -- Tên cache trên Gemini API (nếu có)
    context_cache_exp_at TIMESTAMPTZ,
    created_by           VARCHAR(100) NOT NULL,
    published_by         VARCHAR(100),
    published_at         TIMESTAMPTZ,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_prompt_bot_version UNIQUE (bot_id, version_number),
    CONSTRAINT ck_prompt_status CHECK (status IN ('draft', 'published', 'archived'))
);
CREATE INDEX ix_prompt_versions_bot_status ON ai_prompt_versions (bot_id, status);
```

---

### Domain 2: Knowledge Base & Hierarchical RAG (`pgvector` + Dual FTS)

#### 2.1. `kb_collections`

```sql
CREATE TABLE kb_collections (
    id               UUID PRIMARY KEY,
    slug             VARCHAR(100) NOT NULL UNIQUE, -- vd: company-general, hr-policies, finance-cogs, sales-playbooks, ceo-strategy
    name             VARCHAR(200) NOT NULL,
    description      TEXT NOT NULL DEFAULT '',
    department       VARCHAR(50)  NOT NULL,        -- general | hr | finance | sales | ecom | marketing | logistics | warehouse | ceo_only
    visibility       VARCHAR(30)  NOT NULL DEFAULT 'department', -- public | department | role_restricted | ceo_only
    allowed_roles    TEXT[]       NOT NULL,
    residency_policy VARCHAR(30)  NOT NULL DEFAULT 'cloud_allowed', -- cloud_allowed | local_only
    is_active        BOOLEAN      NOT NULL DEFAULT TRUE,
    created_by       VARCHAR(100) NOT NULL,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_kb_collections_visibility CHECK (
        visibility IN ('public', 'department', 'role_restricted', 'ceo_only')
    ),
    CONSTRAINT ck_kb_collections_residency CHECK (
        residency_policy IN ('cloud_allowed', 'local_only')
    )
);
CREATE INDEX ix_kb_collections_roles ON kb_collections USING GIN (allowed_roles);
```

#### 2.2. `kb_documents`

```sql
CREATE TABLE kb_documents (
    id                     UUID PRIMARY KEY,
    collection_id          UUID NOT NULL REFERENCES kb_collections(id) ON DELETE RESTRICT,
    title                  VARCHAR(300) NOT NULL,
    doc_code               VARCHAR(120),             -- vd: 004/07/2026/PLCKTNLIVESTREAM/PIC
    file_name              VARCHAR(300) NOT NULL,
    s3_key                 VARCHAR(500) NOT NULL,    -- Chỉ lưu S3 key từ Core gRPC, KHÔNG lưu presigned URL
    parsed_markdown_s3_key VARCHAR(500),             -- Lưu bản Markdown sạch để xem lại trên Playground
    mime_type              VARCHAR(150) NOT NULL,
    file_ext               VARCHAR(20)  NOT NULL,    -- pdf | docx | xlsx | csv | md | txt
    file_size_bytes        BIGINT       NOT NULL DEFAULT 0,
    checksum_sha256        VARCHAR(64)  NOT NULL,
    status                 VARCHAR(30)  NOT NULL DEFAULT 'uploaded',
    version                INTEGER      NOT NULL DEFAULT 1,
    is_latest              BOOLEAN      NOT NULL DEFAULT TRUE,
    superseded_by_id       UUID REFERENCES kb_documents(id) ON DELETE SET NULL,
    effective_from         DATE,
    effective_to           DATE,
    department             VARCHAR(50)  NOT NULL,
    allowed_roles          TEXT[]       NOT NULL,
    residency_policy       VARCHAR(30)  NOT NULL DEFAULT 'cloud_allowed',
    tags                   TEXT[]       NOT NULL DEFAULT '{}',
    parse_engine           VARCHAR(40),              -- pymupdf4llm | docling | gemini_vision | core_ocr | docx_walker | openpyxl
    page_count             INTEGER      NOT NULL DEFAULT 0,
    parent_chunk_count     INTEGER      NOT NULL DEFAULT 0,
    child_chunk_count      INTEGER      NOT NULL DEFAULT 0,
    error_message          TEXT,
    meta                   JSONB        NOT NULL DEFAULT '{}'::jsonb,
    uploaded_by            VARCHAR(100) NOT NULL,
    indexed_at             TIMESTAMPTZ,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_kb_documents_status CHECK (
        status IN ('uploaded', 'queued', 'parsing', 'chunking', 'contextualizing', 'embedding', 'indexed', 'failed')
    )
);
CREATE UNIQUE INDEX uq_kb_documents_collection_checksum_latest
    ON kb_documents (collection_id, checksum_sha256)
    WHERE is_latest IS TRUE;
CREATE INDEX ix_kb_documents_collection_status ON kb_documents (collection_id, status, is_latest);
CREATE INDEX ix_kb_documents_doc_code ON kb_documents (doc_code) WHERE doc_code IS NOT NULL;
CREATE INDEX ix_kb_documents_tags ON kb_documents USING GIN (tags);
```

#### 2.3. `kb_parent_chunks`
Đoạn ngữ cảnh cha — bảo toàn trọn vẹn 1 mục văn bản hoặc 1 bảng biểu đầy đủ.

```sql
CREATE TABLE kb_parent_chunks (
    id           UUID PRIMARY KEY,
    document_id  UUID NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    parent_index INTEGER NOT NULL,
    section_path TEXT NOT NULL DEFAULT '', -- vd: Phụ lục Livestream > IV. Nhóm từ cấm về công dụng
    heading      TEXT NOT NULL DEFAULT '',
    content_md   TEXT NOT NULL,
    has_table    BOOLEAN NOT NULL DEFAULT FALSE,
    page_start   INTEGER,
    page_end     INTEGER,
    token_count  INTEGER NOT NULL DEFAULT 0,
    meta         JSONB   NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_parent_doc_index UNIQUE (document_id, parent_index)
);
CREATE INDEX ix_kb_parent_chunks_doc ON kb_parent_chunks (document_id);
```

#### 2.4. `kb_chunks`
Đơn vị truy xuất Child — bảng nóng nhất của toàn bộ hệ thống RAG.

```sql
CREATE TABLE kb_chunks (
    id                UUID PRIMARY KEY,
    document_id       UUID NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    parent_chunk_id   UUID NOT NULL REFERENCES kb_parent_chunks(id) ON DELETE CASCADE,
    collection_id     UUID NOT NULL REFERENCES kb_collections(id) ON DELETE RESTRICT,
    chunk_index       INTEGER NOT NULL,
    raw_content       TEXT NOT NULL,
    contextual_header TEXT NOT NULL DEFAULT '',
    enriched_content  TEXT NOT NULL,               -- contextual_header + "\n\n" + raw_content
    embedding         HALFVEC(1536),               -- gemini-embedding-001 (1536-dim float16)
    embedding_model   VARCHAR(100) NOT NULL,
    embedding_dim     INTEGER NOT NULL DEFAULT 1536,
    fts_vi            TSVECTOR GENERATED ALWAYS AS (
                          to_tsvector('simple', coalesce(enriched_content, ''))
                      ) STORED,
    fts_unaccent      TSVECTOR GENERATED ALWAYS AS (
                          to_tsvector('simple', public.immutable_unaccent(lower(coalesce(enriched_content, ''))))
                      ) STORED,
    -- Denormalized RBAC & Filter Columns (Zero-JOIN pre-filter)
    allowed_roles     TEXT[]      NOT NULL,
    department        VARCHAR(50) NOT NULL,
    residency_policy  VARCHAR(30) NOT NULL DEFAULT 'cloud_allowed',
    is_latest         BOOLEAN     NOT NULL DEFAULT TRUE,
    is_active         BOOLEAN     NOT NULL DEFAULT TRUE,
    page_number       INTEGER,
    section_path      TEXT        NOT NULL DEFAULT '',
    token_count       INTEGER     NOT NULL DEFAULT 0,
    is_manually_edited BOOLEAN    NOT NULL DEFAULT FALSE,
    meta              JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chunk_doc_index UNIQUE (document_id, chunk_index)
);

-- HNSW Vector Index (chỉ index chunk active & latest)
CREATE INDEX ix_kb_chunks_embedding_hnsw
    ON kb_chunks USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 128)
    WHERE is_latest IS TRUE AND is_active IS TRUE AND embedding IS NOT NULL;

-- Dual FTS GIN Indexes (có dấu + không dấu)
CREATE INDEX ix_kb_chunks_fts_vi_gin ON kb_chunks USING GIN (fts_vi);
CREATE INDEX ix_kb_chunks_fts_unaccent_gin ON kb_chunks USING GIN (fts_unaccent);

-- Trigram Index hỗ trợ tìm mã số / SKU / số hiệu văn bản chính xác
CREATE INDEX ix_kb_chunks_trgm
    ON kb_chunks USING GIN (enriched_content gin_trgm_ops);

-- RBAC & Metadata Filter Indexes
CREATE INDEX ix_kb_chunks_allowed_roles_gin ON kb_chunks USING GIN (allowed_roles);
CREATE INDEX ix_kb_chunks_doc_parent ON kb_chunks (document_id, parent_chunk_id);
CREATE INDEX ix_kb_chunks_active_dept ON kb_chunks (collection_id, department)
    WHERE is_latest IS TRUE AND is_active IS TRUE;
```

#### 2.5. `kb_glossary_terms`
Từ điển từ viết tắt, biệt ngữ nội bộ và từ đồng nghĩa của Picare — dùng trong `QueryPlanner` để mở rộng truy vấn.

```sql
CREATE TABLE kb_glossary_terms (
    id          UUID PRIMARY KEY,
    term        VARCHAR(100) NOT NULL UNIQUE, -- vd: PLCKTN, COGS, PIC, SKU, OMS
    expansion   TEXT NOT NULL,                -- vd: Phụ lục cam kết trách nhiệm
    synonyms    TEXT[] NOT NULL DEFAULT '{}', -- vd: ARRAY['phụ lục livestream', 'từ cấm livestream']
    department  VARCHAR(50) NOT NULL DEFAULT 'general',
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_by  VARCHAR(100) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

#### 2.6. `kb_ingestion_jobs`

```sql
CREATE TABLE kb_ingestion_jobs (
    id                    UUID PRIMARY KEY,
    document_id           UUID NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    arq_job_id            VARCHAR(100),
    status                VARCHAR(20) NOT NULL DEFAULT 'queued', -- queued | running | succeeded | failed | cancelled
    stage                 VARCHAR(40) NOT NULL DEFAULT 'queued', -- queued | downloading | parsing | ocr | chunking | contextualizing | embedding | persisting | done
    progress              INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    stage_timings_ms      JSONB   NOT NULL DEFAULT '{}'::jsonb,
    ocr_pages_count       INTEGER NOT NULL DEFAULT 0,
    total_tokens_embedded INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd    NUMERIC(10, 6) NOT NULL DEFAULT 0,
    error_detail          TEXT,
    triggered_by          VARCHAR(100) NOT NULL,
    started_at            TIMESTAMPTZ,
    finished_at           TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_ingestion_jobs_doc_created ON kb_ingestion_jobs (document_id, created_at DESC);
```

---

### Domain 3: Hội Thoại, Tin Nhắn & RAG X-Ray Trace

#### 3.1. `chat_conversations`

```sql
CREATE TABLE chat_conversations (
    id              UUID PRIMARY KEY,
    user_id         VARCHAR(100) NOT NULL,
    user_role       VARCHAR(50)  NOT NULL,
    bot_id          VARCHAR(50)  NOT NULL REFERENCES ai_bots(id) ON DELETE RESTRICT,
    title           VARCHAR(255) NOT NULL DEFAULT 'Cuộc trò chuyện mới',
    source_channel  VARCHAR(30)  NOT NULL DEFAULT 'mobile', -- mobile | hub_playground | office_web | onboarding_demo
    simulated_role  VARCHAR(50),                            -- CHỈ cho Admin test trên hub_playground
    summary         TEXT,
    message_count   INTEGER      NOT NULL DEFAULT 0,
    last_message_at TIMESTAMPTZ,
    archived_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_conv_channel CHECK (
        source_channel IN ('mobile', 'hub_playground', 'office_web', 'onboarding_demo')
    ),
    CONSTRAINT ck_simulated_role_playground_only CHECK (
        simulated_role IS NULL OR source_channel = 'hub_playground'
    )
);
CREATE INDEX ix_chat_conv_user_bot_last ON chat_conversations (user_id, bot_id, last_message_at DESC)
    WHERE archived_at IS NULL;
```

#### 3.2. `chat_messages`

```sql
CREATE TABLE chat_messages (
    id                UUID PRIMARY KEY,
    conversation_id   UUID NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
    turn_index        INTEGER NOT NULL,
    role              VARCHAR(20) NOT NULL, -- user | assistant | tool
    content           TEXT NOT NULL,
    mood              VARCHAR(30),          -- idle | wave | thinking | celebrate | sad | angry | approve | alert
    citations         JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_calls        JSONB NOT NULL DEFAULT '[]'::jsonb,
    attachments       JSONB NOT NULL DEFAULT '[]'::jsonb, -- [{s3_key, mime_type, filename}]
    model_used        VARCHAR(120),
    provider          VARCHAR(40),
    prompt_version_id UUID REFERENCES ai_prompt_versions(id) ON DELETE SET NULL,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    ttft_ms           INTEGER,
    total_ms          INTEGER,
    cost_usd          NUMERIC(10, 6) NOT NULL DEFAULT 0,
    feedback_score    SMALLINT NOT NULL DEFAULT 0 CHECK (feedback_score IN (-1, 0, 1)),
    feedback_note     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_chat_msg_role CHECK (role IN ('user', 'assistant', 'tool'))
);
CREATE INDEX ix_chat_messages_conv_turn ON chat_messages (conversation_id, turn_index ASC);
CREATE INDEX ix_chat_messages_negative_feedback ON chat_messages (created_at DESC)
    WHERE feedback_score = -1;
```

#### 3.3. `chat_traces` (Xương Sống X-Ray Của Hub Playground)

```sql
CREATE TABLE chat_traces (
    id                       UUID PRIMARY KEY,
    message_id               UUID NOT NULL UNIQUE REFERENCES chat_messages(id) ON DELETE CASCADE,
    run_id                   VARCHAR(64) NOT NULL UNIQUE,
    raw_query                TEXT NOT NULL,
    rewritten_query          TEXT,
    detected_intent          VARCHAR(40), -- chitchat | internal_rag | tool_data | hybrid_ceo_global
    extracted_keywords       TEXT[] NOT NULL DEFAULT '{}',
    glossary_expansions      JSONB  NOT NULL DEFAULT '[]'::jsonb,
    vector_hits              JSONB  NOT NULL DEFAULT '[]'::jsonb, -- Top-30 [{chunk_id, doc_name, cosine_sim, rank}]
    fts_hits                 JSONB  NOT NULL DEFAULT '[]'::jsonb, -- Top-30 [{chunk_id, doc_name, fts_rank, rank}]
    rrf_candidates           JSONB  NOT NULL DEFAULT '[]'::jsonb, -- Top-20 [{chunk_id, rrf_score, vec_rank, fts_rank}]
    rerank_results           JSONB  NOT NULL DEFAULT '[]'::jsonb, -- Top-20 scored [{chunk_id, rerank_score, passed_cutoff}]
    selected_parent_ids      UUID[] NOT NULL DEFAULT '{}',
    memory_snapshot          JSONB  NOT NULL DEFAULT '{}'::jsonb, -- persona + top facts injected
    web_grounding_meta       JSONB  NOT NULL DEFAULT '{}'::jsonb,
    assembled_prompt_preview TEXT,                                -- Chỉ lưu đầy đủ ở Playground hoặc non-sensitive
    stage_latencies_ms       JSONB  NOT NULL DEFAULT '{}'::jsonb,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_chat_traces_created ON chat_traces (created_at DESC);
```

---

### Domain 4: Bộ Não Ghi Nhớ Dùng Chung (`Shared Member Memory Brain`)

#### 4.1. `user_memory_personas` (Tầng 2 — Structured Member Persona, giới hạn < 300 tokens)

```sql
CREATE TABLE user_memory_personas (
    user_id           VARCHAR(100) NOT NULL,
    namespace         VARCHAR(30)  NOT NULL DEFAULT 'standard', -- standard | ceo_private
    persona_json      JSONB        NOT NULL DEFAULT '{}'::jsonb,
    token_estimate    INTEGER      NOT NULL DEFAULT 0,
    version           INTEGER      NOT NULL DEFAULT 1,
    last_extracted_at TIMESTAMPTZ,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, namespace),
    CONSTRAINT ck_persona_namespace CHECK (namespace IN ('standard', 'ceo_private'))
);
```

#### 4.2. `user_memory_facts` (Tầng 3 — Semantic Long-Term Facts)

```sql
CREATE TABLE user_memory_facts (
    id                     UUID PRIMARY KEY,
    user_id                VARCHAR(100) NOT NULL,
    namespace              VARCHAR(30)  NOT NULL DEFAULT 'standard', -- standard | ceo_private
    category               VARCHAR(30)  NOT NULL,                    -- preference | habit | project_context | goal | constraint
    fact_text              TEXT         NOT NULL,
    embedding              HALFVEC(1536),
    embedding_model        VARCHAR(100) NOT NULL,
    access_scope           VARCHAR(30)  NOT NULL DEFAULT 'shared_squad', -- shared_squad | bot_only | ceo_only
    source_bot_id          VARCHAR(50)  REFERENCES ai_bots(id) ON DELETE SET NULL,
    source_conversation_id UUID         REFERENCES chat_conversations(id) ON DELETE SET NULL,
    confidence             REAL         NOT NULL DEFAULT 0.8 CHECK (confidence >= 0 AND confidence <= 1),
    is_active              BOOLEAN      NOT NULL DEFAULT TRUE,
    expires_at             TIMESTAMPTZ,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_fact_namespace CHECK (namespace IN ('standard', 'ceo_private')),
    CONSTRAINT ck_fact_category CHECK (category IN ('preference', 'habit', 'project_context', 'goal', 'constraint')),
    CONSTRAINT ck_fact_scope CHECK (access_scope IN ('shared_squad', 'bot_only', 'ceo_only'))
);
CREATE INDEX ix_memory_facts_user_ns_active ON user_memory_facts (user_id, namespace) WHERE is_active IS TRUE;
CREATE INDEX ix_memory_facts_embedding_hnsw
    ON user_memory_facts USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE is_active IS TRUE AND embedding IS NOT NULL;
```

---

### Domain 5: Tool Audit & Usage Metering

#### 5.1. `ai_tool_audit_logs`

```sql
CREATE TABLE ai_tool_audit_logs (
    id                 UUID PRIMARY KEY,
    run_id             VARCHAR(64) NOT NULL,
    message_id         UUID REFERENCES chat_messages(id) ON DELETE SET NULL,
    user_id            VARCHAR(100) NOT NULL,
    user_role          VARCHAR(50)  NOT NULL,
    bot_id             VARCHAR(50)  NOT NULL,
    tool_name          VARCHAR(100) NOT NULL,
    arguments_redacted JSONB        NOT NULL DEFAULT '{}'::jsonb,
    result_status      VARCHAR(20)  NOT NULL, -- success | denied | error | timeout | pending_approval
    latency_ms         INTEGER      NOT NULL DEFAULT 0,
    approved_by        VARCHAR(100),
    error_message      TEXT,
    created_at         TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX ix_tool_audit_user_created ON ai_tool_audit_logs (user_id, created_at DESC);
```

#### 5.2. `ai_usage_daily`

```sql
CREATE TABLE ai_usage_daily (
    usage_date      DATE         NOT NULL,
    user_id         VARCHAR(100) NOT NULL,
    bot_id          VARCHAR(50)  NOT NULL,
    model_name      VARCHAR(120) NOT NULL,
    provider        VARCHAR(40)  NOT NULL,
    request_count   INTEGER      NOT NULL DEFAULT 0,
    input_tokens    BIGINT       NOT NULL DEFAULT 0,
    output_tokens   BIGINT       NOT NULL DEFAULT 0,
    cached_tokens   BIGINT       NOT NULL DEFAULT 0,
    total_cost_usd  NUMERIC(12, 6) NOT NULL DEFAULT 0,
    sum_ttft_ms     BIGINT       NOT NULL DEFAULT 0,
    PRIMARY KEY (usage_date, user_id, bot_id, model_name, provider)
);
```

---

### Domain 6: Golden Evaluation Suite (Playground QA Automation)

#### 6.1. `eval_datasets` & `eval_cases`

```sql
CREATE TABLE eval_datasets (
    id          UUID PRIMARY KEY,
    name        VARCHAR(200) NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_by  VARCHAR(100) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE eval_cases (
    id                    UUID PRIMARY KEY,
    dataset_id            UUID NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    bot_id                VARCHAR(50) NOT NULL REFERENCES ai_bots(id) ON DELETE RESTRICT,
    test_role             VARCHAR(50) NOT NULL, -- vd: intern, hr, finance, sale_staff, ceo
    question              TEXT NOT NULL,
    conversation_history  JSONB NOT NULL DEFAULT '[]'::jsonb, -- Cho phép test câu hỏi multi-turn!
    expected_answer       TEXT NOT NULL,
    expected_doc_ids      UUID[] NOT NULL DEFAULT '{}',
    must_include_terms    TEXT[] NOT NULL DEFAULT '{}',
    must_not_include_terms TEXT[] NOT NULL DEFAULT '{}',
    expect_refusal        BOOLEAN NOT NULL DEFAULT FALSE, -- Test RBAC hoặc câu hỏi ngoài phạm vi
    tags                  TEXT[] NOT NULL DEFAULT '{}',
    is_active             BOOLEAN NOT NULL DEFAULT TRUE,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_eval_cases_dataset ON eval_cases (dataset_id) WHERE is_active IS TRUE;
```

#### 6.2. `eval_runs` & `eval_results`

```sql
CREATE TABLE eval_runs (
    id                   UUID PRIMARY KEY,
    dataset_id           UUID NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    label                VARCHAR(200) NOT NULL, -- vd: Prompt v2 + Jina Rerank
    config_snapshot      JSONB NOT NULL,        -- prompt_version_ids, model_route, rag_config
    status               VARCHAR(20) NOT NULL DEFAULT 'queued', -- queued | running | completed | failed
    total_cases          INTEGER NOT NULL DEFAULT 0,
    completed_cases      INTEGER NOT NULL DEFAULT 0,
    avg_recall_at_5      REAL,
    avg_mrr              REAL,
    avg_faithfulness     REAL,
    avg_relevance        REAL,
    pass_rate            REAL,
    avg_ttft_ms          INTEGER,
    total_cost_usd       NUMERIC(10, 6) NOT NULL DEFAULT 0,
    triggered_by         VARCHAR(100) NOT NULL,
    started_at           TIMESTAMPTZ,
    finished_at          TIMESTAMPTZ,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE eval_results (
    id                 UUID PRIMARY KEY,
    run_id             UUID NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    case_id            UUID NOT NULL REFERENCES eval_cases(id) ON DELETE CASCADE,
    actual_answer      TEXT NOT NULL,
    retrieved_doc_ids  UUID[] NOT NULL DEFAULT '{}',
    recall_at_5        REAL,
    mrr                REAL,
    faithfulness_score REAL,  -- 0.0 -> 1.0 (LLM-as-a-Judge)
    relevance_score    REAL,  -- 0.0 -> 1.0 (LLM-as-a-Judge)
    term_check_passed  BOOLEAN NOT NULL DEFAULT FALSE,
    rbac_check_passed  BOOLEAN NOT NULL DEFAULT TRUE,
    overall_passed     BOOLEAN NOT NULL DEFAULT FALSE,
    judge_reasoning    TEXT,
    ttft_ms            INTEGER,
    total_ms           INTEGER,
    cost_usd           NUMERIC(10, 6) NOT NULL DEFAULT 0,
    trace_snapshot     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_eval_results_run ON eval_results (run_id);
```

---

## 4. Chính Sách Bảo Trì & Dọn Dẹp Dữ Liệu

- **`chat_traces`:** Chạy ARQ cron job hằng đêm lúc `02:00 UTC+7` xóa các `chat_traces` cũ hơn **30 ngày** của kênh `mobile` (giữ lại 100% trace của tin nhắn bị `feedback_score = -1` và kênh `hub_playground` trong 90 ngày).
- **`kb_chunks` Re-index:** Khi nâng cấp embedding model ở Phase 6, tạo bảng hoặc cột song song, chạy backfill qua ARQ Worker, kiểm tra trên Retrieval Lab rồi mới swap index (Zero-Downtime Re-index).
- **Backup:** `pg_dump -Fc` container `ai-postgres` hằng ngày (tách lịch backup với `picare-core-postgres`).
