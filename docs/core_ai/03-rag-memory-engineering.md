# 03. Đặc Tả Kỹ Thuật: RAG 2.0, Ingestion, Shared Memory Brain & Model Router

> Tài liệu mô tả chính xác thuật toán lõi của `services/core_ai` — được thiết kế trực tiếp để triệt tiêu toàn bộ **7 nguyên nhân gây trả lời sai** của repo cũ `Medimate-RAG-Service` và tối ưu hoá đặc thù tiếng Việt doanh nghiệp Picare.

---

## 1. Bảng Đối Chiếu Invariants (Khắc Phục Triệt Để Repo Cũ)

| Lỗi trong `Medimate-RAG-Service` | Invariant bắt buộc trong `services/core_ai` |
| :--- | :--- |
| Chunk 1024 tokens nhưng MiniLM-L12-v2 chỉ đọc 128 tokens (cắt cụt 88%) | Child chunk **300–450 tokens**, embedding **`gemini-embedding-001`** (`2,048` tokens, `1536 halfvec`). Unit test assert `child_max_tokens <= embed_max_tokens * 0.25`. |
| `BAAI/bge-reranker-base` chỉ biết Anh/Trung, không lọc ngưỡng rác | Dùng **Jina Reranker v2 Multilingual** / **Cohere Rerank v3.5** (Phase 6: `BAAI/bge-reranker-v2-m3`) + **Confidence Cutoff Gate** (`min_rerank_score >= 0.30`). |
| FTS `AND` toàn câu + cộng thô `0.7*cos + 0.3*ts_rank >= 0.5` | Dual FTS (`fts_vi` + `fts_unaccent`) nối bằng **`OR`** trên từ khóa đã bỏ stopword + `pg_trgm` + **True RRF ($k = 60$)** không cắt ngưỡng cosine cứng trước Rerank. |
| `python-docx` bỏ qua `doc.tables`; `pypdf` dính 2 cột, mất số trang, mù PDF scan | Body+Table XML walker cho DOCX; `pymupdf4llm` / `docling` giữ trang & bảng cho PDF; Auto-OCR **Gemini 2.5 Flash Vision** (hoặc `core_ocr:8010` cho `local_only`); `openpyxl` cho Excel. |
| Chunk cắt ngang danh sách/trang mất tiêu đề mục | **Parent-Child Hierarchy** + **Contextual Header Enrichment** (`gemini-2.5-flash-lite`) gắn breadcrumb & bối cảnh vào đầu mọi Child Chunk. |
| Không có lịch sử chat, không Query Rewrite | Working Memory Redis (8–12 tin) + **`QueryPlanner`** viết lại câu hỏi độc lập theo ngữ cảnh + mở rộng thuật ngữ từ `kb_glossary_terms`. |
| Blocking I/O & `LlamaIndex` hộp đen | 100% Native Async (`asyncpg`, `redis.asyncio`, `httpx`, `google-genai` aio, `openai` aio) + ghi đầy đủ `chat_traces` cho Playground X-Ray. |

---

## 2. Pipeline Nạp Tài Liệu (Offline Ingestion Engine — ARQ Worker)

### 2.1. Định Tuyến Parser Theo Loại File & Bảo Mật

```mermaid
flowchart TD
    Upload["File Upload -> Validate MIME & Magic Bytes -> S3 gRPC"] --> Ext{"Định dạng file?"}
    Ext -- ".pdf" --> PageScan["Quét từng trang bằng PyMuPDF (fitz)"]
    PageScan --> Density{"Mật độ text trang\n< 60 ký tự hoặc là trang scan ảnh?"}
    Density -- "Không (Digital PDF)" --> MuPDF["pymupdf4llm (hoặc Docling nếu nhiều bảng phức tạp)\n-> Markdown theo trang"]
    Density -- "Có (Scanned / Ký tay)" --> Policy{"Collection residency?"}
    Policy -- "cloud_allowed" --> GVision["Gemini 2.5 Flash Vision\n(Render PNG 200 DPI -> Clean Markdown)"]
    Policy -- "local_only" --> CoreOCR["HTTP POST http://core-ocr:8010\n(PaddleOCR nội bộ -> Text/Markdown)"]
    Ext -- ".docx" --> DocxWalk["DOCX XML Body+Table Walker\n(Bảo toàn H1/H2/H3 + Paragraph + Markdown Table)"]
    Ext -- ".xlsx / .csv" --> Excel["OpenPyXL / Pandas\n(Sheet -> Markdown Tables + Schema Summary)"]
    Ext -- ".md / .txt" --> Plain["UTF-8 / Chardet Normalize -> Clean Markdown"]
    MuPDF & GVision & CoreOCR & DocxWalk & Excel & Plain --> StoreMD["Lưu bản Markdown sạch lên S3\n(parsed_markdown_s3_key)"]
    StoreMD --> Chunk["Structure-Aware Parent-Child Chunker"]
    Chunk --> Context["Batch Contextual Header (Flash-Lite)"]
    Context --> Embed["Batch Embedding (gemini-embedding-001, RETRIEVAL_DOCUMENT)"]
    Embed --> Commit["Transaction: Upsert Parent + Child + Sync RBAC + Mark Indexed"]
```

### 2.2. Quy Tắc Phát Hiện PDF Scan / Ký Tay (Chính Xác Cho Hồ Sơ Picare)

Trên mỗi trang PDF (`page_idx = 1..N`):
- Trích xuất text thô bằng `fitz` (`page.get_text("text")`) và đếm diện tích vùng ảnh (`page.get_image_info()`).
- Chuyển trang đó sang nhánh OCR nếu thỏa **bất kỳ** điều kiện nào:
  1. `len(cleaned_text) < 60` **và** trang có ít nhất 1 ảnh chiếm `> 35%` diện tích trang.
  2. Hoặc tỷ lệ ký tự rác / vỡ font (CID / `` / non-Vietnamese mojibake) `> 15%`.
  3. Hoặc Admin chủ động tích `force_ocr=true` khi upload / re-index trên Knowledge Studio.
- **Prompt chuẩn cho Gemini 2.5 Flash Vision OCR:** Yêu cầu chuyển trang ảnh sang Markdown giữ nguyên tiêu đề mục, danh sách bullet, cấu trúc bảng biểu `| ... |`, giữ nguyên chữ hoa/số hiệu văn bản (`004/07/2026/...`), không thêm bình luận thừa.

### 2.3. Thuật Toán Structure-Aware Parent-Child Chunking

1. **Tầng Parent (`kb_parent_chunks`, mục tiêu 1,000–2,000 tokens):**
   - Quét Markdown và duy trì **Heading Breadcrumb Stack** (`H1 > H2 > H3`, đồng thời nhận diện mục kiểu văn bản hành chính Việt Nam: `Điều 1.`, `I.`, `II.`, `III.`, `IV.`, `1.1.`, `Khoản 1`).
   - Gom toàn bộ nội dung thuộc 1 mục thành 1 Parent Chunk.
   - **Quy tắc bất khả xâm phạm về bảng biểu:** Nếu gặp Markdown Table (`|...|`), giữ nguyên cả bảng trong 1 Parent; nếu bảng cực dài (như bảng giá Excel > 1,800 tokens), chia theo nhóm dòng nhưng **tự động lặp lại 2 dòng Header của bảng** ở đầu mỗi phần cắt!
   - Ghi nhận chính xác `page_start`, `page_end`, `section_path`, `has_table`.
2. **Tầng Child (`kb_chunks`, mục tiêu 300–450 tokens, overlap 60 tokens):**
   - Chia từng Parent thành các Child Chunk nhỏ bám theo ranh giới đoạn văn (`\n\n`) hoặc nhóm bullet (`\n• ` / `\n- `).
   - Không bao giờ cắt giữa 1 dòng bảng hay giữa 1 câu.
3. **Contextual Header Enrichment (Anthropic Contextual Retrieval):**
   - Gọi song song (`asyncio.Semaphore(8)`) bằng `gemini-2.5-flash-lite` (đầu vào gồm: `title`, `doc_code`, `department`, `effective_from`, `section_path`, 1 đoạn tóm tắt tài liệu đầu trang + `raw_content` của Child).
   - Yêu cầu sinh **1–2 câu ngữ cảnh súc tích (tối đa 45 tokens)** đặt trong ngoặc vuông:
     - *Ví dụ:* `[Tài liệu: Phụ lục Cam kết Livestream (004/07/2026/PLCKTNLIVESTREAM/PIC) | Hiệu lực: 15/07/2026 | Mục III: Nhóm từ cấm về cam kết hiệu quả tuyệt đối khi livestream — tuyệt đối không được phát biểu]`
   - Lưu `enriched_content = contextual_header + "\n\n" + raw_content`.
   - Tính embedding **từ `enriched_content`** với `task_type="RETRIEVAL_DOCUMENT"` và `output_dimensionality=1536`.

---

## 3. Pipeline Truy Xuất 7 Tầng (Online Inference Engine)

### 3.1. Tầng 1 — `QueryPlanner` (Multi-Turn Rewrite + Intent + Glossary)

Chạy bằng `gemini-2.5-flash-lite` với Structured JSON Output (`response_mime_type="application/json"`, latency ~120–180ms), nhận:
- `raw_query` hiện tại
- 4–6 lượt hội thoại gần nhất từ Redis Working Memory
- Danh sách `kb_glossary_terms` khớp (nếu câu hỏi chứa viết tắt như `COGS`, `PLCKTN`, `PIC`)
- Khả năng của `bot_id` hiện tại (`enable_rag`, `enable_web_search`, `enabled_tools`)

**Output JSON chuẩn:**
```json
{
  "intent": "internal_rag",
  "needs_rag": true,
  "needs_web_search": false,
  "needs_tools": [],
  "escalate_to_pro": false,
  "rewritten_query": "Quy định livestream Picare cấm những từ nào liên quan đến công dụng mỹ phẩm?",
  "fts_keywords": ["livestream", "từ cấm", "công dụng", "mỹ phẩm", "trị mụn", "trị nám"],
  "exact_codes": []
}
```
- **Tối ưu tốc độ cho chitchat:** Nếu `intent == "chitchat"` (vd: chào hỏi, cảm ơn, hỏi thăm, trò chuyện hằng ngày với `Prototype-1`), bỏ qua hoàn toàn bước Embed/SQL/Rerank → gọi LLM ngay (**TTFT < 450ms**!).
- **Tự động nâng cấp model cho `Prototype-2`:** Nếu `bot_id == "prototype-2"` và `escalate_to_pro == true` (câu hỏi phân tích sâu bảng COGS, tính toán chênh lệch đa kỳ, dòng tiền), `ModelRouter` tự chuyển từ `gemini-2.5-flash` sang `escalation_route_id` (`gemini-2.5-pro`).

### 3.2. Tầng 2 & 3 — SQL Hybrid Search (RBAC-First + Dual FTS OR + Trigram + True RRF)

Trước khi thực thi SQL, tạo `query_embedding` từ `rewritten_query` với **`task_type="RETRIEVAL_QUERY"`** và xây chuỗi `tsquery_or` nối các cụm từ khóa bằng `|` (OR) thay vì `&` (AND):

```sql
SET LOCAL hnsw.ef_search = 100;

WITH eligible AS MATERIALIZED (
    SELECT
        c.id,
        c.document_id,
        c.parent_chunk_id,
        c.collection_id,
        c.raw_content,
        c.contextual_header,
        c.enriched_content,
        c.embedding,
        c.fts_vi,
        c.fts_unaccent,
        c.page_number,
        c.section_path,
        c.department
    FROM kb_chunks c
    WHERE c.is_latest IS TRUE
      AND c.is_active IS TRUE
      AND c.allowed_roles && CAST(:user_roles AS text[])
      AND (:collection_ids IS NULL OR c.collection_id = ANY(CAST(:collection_ids AS uuid[])))
      AND (:require_local_only IS FALSE OR c.residency_policy = 'local_only')
),
vec_ranked AS (
    SELECT
        id,
        1.0 - (embedding <=> CAST(:query_vec AS halfvec(1536))) AS cosine_sim,
        ROW_NUMBER() OVER (ORDER BY embedding <=> CAST(:query_vec AS halfvec(1536))) AS rnk
    FROM eligible
    WHERE embedding IS NOT NULL
    ORDER BY embedding <=> CAST(:query_vec AS halfvec(1536))
    LIMIT :top_k_vector
),
fts_ranked AS (
    SELECT
        id,
        (
            ts_rank_cd(fts_vi, to_tsquery('simple', :tsq_vi)) * 0.6 +
            ts_rank_cd(fts_unaccent, to_tsquery('simple', :tsq_unaccent)) * 0.4 +
            CASE
                WHEN :exact_code_pattern IS NOT NULL AND enriched_content ILIKE :exact_code_pattern THEN 0.5
                ELSE 0.0
            END
        ) AS fts_score,
        ROW_NUMBER() OVER (
            ORDER BY (
                ts_rank_cd(fts_vi, to_tsquery('simple', :tsq_vi)) * 0.6 +
                ts_rank_cd(fts_unaccent, to_tsquery('simple', :tsq_unaccent)) * 0.4 +
                CASE
                    WHEN :exact_code_pattern IS NOT NULL AND enriched_content ILIKE :exact_code_pattern THEN 0.5
                    ELSE 0.0
                END
            ) DESC
        ) AS rnk
    FROM eligible
    WHERE fts_vi @@ to_tsquery('simple', :tsq_vi)
       OR fts_unaccent @@ to_tsquery('simple', :tsq_unaccent)
       OR (:exact_code_pattern IS NOT NULL AND enriched_content ILIKE :exact_code_pattern)
    ORDER BY fts_score DESC
    LIMIT :top_k_fts
),
rrf AS (
    SELECT
        COALESCE(v.id, f.id) AS id,
        COALESCE(:w_vec / (:rrf_k + v.rnk), 0.0) + COALESCE(:w_fts / (:rrf_k + f.rnk), 0.0) AS rrf_score,
        v.cosine_sim,
        v.rnk AS vec_rank,
        f.fts_score,
        f.rnk AS fts_rank
    FROM vec_ranked v
    FULL OUTER JOIN fts_ranked f ON v.id = f.id
)
SELECT
    e.id, e.document_id, e.parent_chunk_id, e.collection_id,
    e.raw_content, e.contextual_header, e.enriched_content,
    e.page_number, e.section_path, e.department,
    d.title AS doc_title, d.doc_code, d.effective_from,
    r.rrf_score, r.cosine_sim, r.vec_rank, r.fts_score, r.fts_rank
FROM rrf r
JOIN eligible e ON e.id = r.id
JOIN kb_documents d ON d.id = e.document_id
ORDER BY r.rrf_score DESC
LIMIT :rrf_top_n;
```

### 3.3. Tầng 4 — Multilingual Cross-Encoder Reranking & Confidence Gate

- Gửi `(rewritten_query, [cand.enriched_content for cand in rrf_top_20])` tới `BaseReranker`:
  - **Phase 3 (Mặc định):** `JinaRerankerAdapter` (`jina-reranker-v2-base-multilingual`) hoặc `CohereRerankerAdapter` (`rerank-v3.5`).
  - **Phase 6 (Local GPU):** `LocalBgeRerankerAdapter` (`BAAI/bge-reranker-v2-m3`).
  - **Fallback an toàn:** Nếu API Rerank timeout (> 2.5s) hoặc lỗi 5xx → tự động fallback lấy Top-5 theo `rrf_score` và ghi cảnh báo vào `chat_traces` (không làm chết chat của user!).
- **Confidence Cutoff Gate:**
  - Chỉ giữ các chunk có `rerank_score >= min_rerank_score` (mặc định `0.30`), tối đa `rerank_top_n` (mặc định `5`).
  - Nếu **0 chunk vượt ngưỡng**: gắn cờ `context_status = "NO_VERIFIED_INTERNAL_CONTEXT"` để LLM trả lời trung thực rằng kho tài liệu nội bộ không có thông tin (hoặc chỉ dùng Web Search nếu là `Prototype-5` được phép), tuyệt đối không bịa đặt.

### 3.4. Tầng 5 — Small-to-Big Parent Expansion & Token Budget Packer

- Từ Top-5 Child Chunk đạt chuẩn, lấy `parent_chunk_id` tương ứng (loại trùng theo thứ tự điểm rerank cao nhất trước).
- Nạp nội dung đầy đủ `kb_parent_chunks.content_md` vào Context Pack cho tới khi chạm `max_context_tokens` (mặc định **5,000 tokens**).
- Đánh số nguồn rõ ràng `[1]`, `[2]`, `[3]` kèm header chuẩn hóa:
  ```text
  [1] Nguồn nội bộ: Phụ lục Cam kết Livestream (Mã: 004/07/2026/PLCKTNLIVESTREAM/PIC) | Phòng: ecom | Mục: IV. Nhóm từ cấm về công dụng mỹ phẩm | Trang: 2
  <Nội dung Parent Markdown đầy đủ>
  ```

---

## 4. Bộ Não Ghi Nhớ Dùng Chung (`Shared Member Memory Brain`)

### 4.1. Cô Lập 3 Tầng & Bảo Mật Namespace

| Tầng | Nơi lưu | Nội dung | Giới hạn & Chính sách |
| :--- | :--- | :--- | :--- |
| **Tầng 1: Working Memory** | Redis (`ai:wm:{conv_id}`, TTL 2h) | 8–12 tin nhắn gần nhất của hội thoại hiện tại. | Tự hydrate từ `chat_messages` nếu Redis miss; tự cắt theo token budget. |
| **Tầng 2: Structured Persona** | Postgres `user_memory_personas` | JSONB: `address_style`, `preferred_tone`, `format_preference`, `role_focus`, `work_habits`, `dislikes`. | Cứng `< 300 tokens` khi inject vào System Prompt. Chia 2 namespace: `standard` và `ceo_private`. |
| **Tầng 3: Semantic Facts** | Postgres `user_memory_facts` (`halfvec(1536)`) | Các sự kiện/ngữ cảnh dài hạn (vd: *"Đang phụ trách launch dòng serum B5 Q1/2027"*, *"Luôn muốn xem bảng % chênh lệch trước khi đọc nhận xét"*). | Truy xuất Top-5 theo `user_id` + `namespace` + `access_scope`. Chỉ `prototype-5` của role `ceo` mới đọc được `ceo_private` / `ceo_only`. |

### 4.2. Cơ Chế Redis Debounce Cho Async Memory Extractor (Tiết Kiệm 75–80% Chi Phí)

Không chạy extractor sau mọi tin nhắn. Sau khi `done` một lượt chat thật (bỏ qua `simulated_role` và tin nhắn user `< 15 ký tự`):
1. Tăng bộ đếm `INCR ai:mem:turns:{user_id}:{conv_id}` (TTL 24h) và cập nhật `SET ai:mem:last_ts:{user_id}:{conv_id} <now>`.
2. **Kích hoạt ARQ job `extract_user_memory` khi:**
   - Số lượt tích lũy đạt **5 lượt** (reset counter về 0), **HOẶC**
   - Lên lịch 1 delayed ARQ job sau **180 giây (3 phút)**; khi job thức dậy, kiểm tra `now - last_ts >= 175s` (tức user đã tạm ngừng chat) rồi mới chạy!
3. **Thuật toán Upsert Chống Trùng Lặp / Xung Đột:**
   - Gọi `gemini-2.5-flash-lite` (Structured JSON) với: Persona hiện tại + 10 facts gần nhất + các lượt hội thoại mới.
   - Model trả về thao tác có cấu trúc: `persona_patch`, `facts_to_add`, `facts_to_supersede` (đánh dấu `is_active = false` với fact cũ đã lỗi thời, vd: đổi sở thích trình bày).
   - Trước khi insert `facts_to_add`, kiểm tra cosine similarity với facts đang active; nếu `> 0.90` thì merge/update thay vì tạo bản sao trùng lặp.

---

## 5. Cơ Chế `Prototype-5` (CEO Dual-Context) & Unified Model Router

### 5.1. Dual-Context Synthesis Cho CEO (`Prototype-5`)

Khi `bot_id == "prototype-5"` (đã qua cửa RBAC cứng `canonical_role == "ceo"`):
1. `QueryPlanner` đánh giá xem câu hỏi cần: `Internal only`, `Global Web only`, hay **`Dual (Internal + Global)`**.
2. Chạy song song bằng `asyncio.gather()`:
   - **Nhánh Internal:** Hybrid RAG trên toàn bộ kho tri thức (bao gồm `ceo_only`) + optional Tool tóm tắt từ `Prototype-2` (Finance) / `Prototype-4` (Sales).
   - **Nhánh Global:** Truyền `tools=[types.Tool(google_search=types.GoogleSearch())]` cho `GeminiProvider` (`gemini-2.5-pro`).
3. **Phân tách trích dẫn tuyệt đối minh bạch:**
   - Nguồn nội bộ gắn `[1]` → `type: "internal"` kèm tên tài liệu, phòng ban, trang.
   - Nguồn Internet lấy trực tiếp từ `response.candidates[0].grounding_metadata.grounding_chunks` → đánh số tiếp nối `[3]`, `[4]` với `type: "web"` kèm `title` và `url` thật (không để LLM tự bịa URL!).

### 5.2. Hợp Đồng Định Dạng Markdown & `StreamMoodParser`

Mọi `ai_prompt_versions.formatting_contract` dùng chung quy tắc:
- Bắt buộc bắt đầu câu trả lời bằng 1 thẻ duy nhất: `[MOOD:<mood_name>]` thuộc `ai_bots.supported_moods`.
- Đi thẳng câu trả lời chính trong 1–2 câu đầu, dùng `###`, gạch đầu dòng `- **Từ khóa:**`, **Bảng Markdown** cho số liệu/so sánh, Blockquote `> **Lưu ý:**` cho cảnh báo, và trích dẫn `[1]`, `[2]`.
- **`StreamMoodParser` State Machine:**
  - Trạng thái `BUFFERING`: tích lũy chunk đầu tiên tối đa 32 ký tự.
  - Nếu ký tự đầu khác `[` → lập tức xả toàn bộ ra `chunk` và chuyển sang `PASSTHROUGH` (0ms overhead).
  - Nếu gặp `]`: đối chiếu Regex `^\[MOOD:([a-z_]+)\]\s*`. Nếu hợp lệ và nằm trong `supported_moods` → emit `event: bot_state`, xả phần dư sau thẻ ra `chunk`, chuyển `PASSTHROUGH`. Nếu không khớp hoặc vượt 32 ký tự chưa thấy `]` → xả nguyên văn ra `chunk` (không bao giờ nuốt mất chữ của user).

### 5.3. Unified Model Router & Residency Guard

- Interface `BaseLlmProvider`: `stream_chat()`, `generate_json()`, `embed_texts()`, `vision_ocr()`, `health_check()`.
- 2 Implementation sẵn sàng ngay từ Phase 1:
  1. `GeminiProvider` (`google-genai` async SDK).
  2. `OpenAiCompatProvider` (`openai` async SDK — trỏ được tới `vLLM`, `Ollama`, hoặc bất kỳ endpoint OpenAI-compatible nào).
- **Residency Guard (Chuẩn bị sẵn cho Phase 6 Local GPU):** Nếu bất kỳ chunk nào được chọn thuộc collection `residency_policy == "local_only"`, Router **cấm cứng** định tuyến ra `provider == "google_genai"` — bắt buộc chọn route `local_only` hoặc trả lỗi `ERR_AI_RESIDENCY_BLOCKED`.
