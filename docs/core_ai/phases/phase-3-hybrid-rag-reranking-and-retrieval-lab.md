# Phase 3: RAG 2.0 Truy Xuất Tối Ưu, Query Planner, Reranking & Retrieval Lab

> **Mục tiêu Phase 3:** Kích hoạt bộ não truy xuất RAG 2.0 hoàn chỉnh (Query Rewrite đa lượt → Hybrid Search RBAC-first + True RRF → Multilingual Reranker + Confidence Gate → Small-to-Big Parent Expansion) và dựng màn hình **Retrieval Lab 4 cột + Full X-Ray Drawer** trên `Picare_Hub_Client` để kiểm chứng trực quan rằng mọi câu hỏi tiếng Việt (có dấu, không dấu, mã văn bản, hỏi nối tiếp nhiều lượt) đều truy xuất trúng đích > 90%!
>
> - **Thời lượng ước tính (làm kỹ):** 4–5 ngày.
> - **Phụ thuộc:** Phase 1 & Phase 2 hoàn tất.

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 3.1 — `QueryPlanner` (Multi-Turn Rewrite, Intent Router & Glossary Expansion)
- **Tạo `app/services/query_planner.py`:**
  - Bộ chuẩn hóa từ khóa tiếng Việt (`app/services/retrieval/vi_text.py`):
    - Danh sách Vietnamese stopwords gọn sạch (`là`, `của`, `và`, `các`, `những`, `trong`, `khi`, `có`, `được`, `không`, `với`, `cho`, `về`, `thì`, `sao`, `mình`, `tôi`, `bạn`, `nhé`, `nha`, `ạ`, `giúp`...).
    - Hàm `build_or_tsquery(keywords: list[str]) -> tuple[str, str]` tạo chuỗi `tsquery` hợp lệ an toàn tuyệt đối (sanitize mọi ký tự đặc biệt `:`, `&`, `|`, `!`, `(`, `)`, `'`), trả về cả bản có dấu (`tsq_vi`) và không dấu (`tsq_unaccent`).
    - Regex trích xuất `exact_codes` (số hiệu văn bản như `004/07/2026`, mã SKU, mã đơn, số tiền/ngày).
  - Tải `kb_glossary_terms` (cache Redis 5 phút) và đối chiếu các từ viết tắt xuất hiện trong `raw_query` (case-insensitive boundary match, vd `PLCKTN`, `COGS`, `PIC`) để gửi kèm vào Planner.
  - Gọi **`gemini-2.5-flash-lite`** (Structured JSON Output, `thinking_budget=0`, timeout 3s) trả về:
    - `intent`: `chitchat | internal_rag | tool_data | hybrid_ceo_global`
    - `rewritten_query`: câu hỏi độc lập hoàn chỉnh đã giải quyết đại từ thay thế từ 4–6 lượt Working Memory gần nhất.
    - `fts_keywords`: 4–10 cụm từ/từ khóa cốt lõi (bao gồm cả từ đồng nghĩa từ Glossary).
    - `escalate_to_pro`: cờ tự động nâng cấp model cho `Prototype-2` khi gặp câu hỏi phân tích số liệu phức tạp.
  - **Fast-path Fallback:** Nếu Planner timeout hoặc lỗi → fallback mượt về `rewritten_query = raw_query`, tách `fts_keywords` bằng bộ loại stopword cục bộ (0ms), không làm gián đoạn chat.

### Phase 3.2 — RBAC-First SQL Hybrid Search + True RRF ($k=60$)
- **Tạo `app/services/retrieval/hybrid_search.py`:**
  - Thực thi chính xác câu SQL chuẩn trong [03-rag-memory-engineering.md](../03-rag-memory-engineering.md#32-tầng-2--3--sql-hybrid-search-rbac-first--dual-fts-or--trigram--true-rrf):
    - Set `SET LOCAL hnsw.ef_search = 100;` trong session truy vấn.
    - Lọc cứng **trước** ANN/FTS: `is_latest IS TRUE AND is_active IS TRUE AND allowed_roles && :user_roles`.
    - Embedding `rewritten_query` với **`task_type="RETRIEVAL_QUERY"`** (cache query embedding trên Redis 10 phút với key `ai:qemb:{sha256(normalized_query)}` để các lần test lặp trên Retrieval Lab trả về trong `< 20ms`!).
    - Chạy đồng thời Vector Search (Top-30) + Dual FTS OR + Exact Code Boost (Top-30) → gộp bằng **RRF ($k=60$, $w_{\text{vec}}=0.65, w_{\text{fts}}=0.35$)** → trả **Top-20 candidates**.
  - Cung cấp thêm hàm `search_debug_breakdown(...)` trả về riêng rẽ `vector_hits`, `fts_hits`, `rrf_candidates` phục vụ trực tiếp cho **Retrieval Lab** và `chat_traces`.

### Phase 3.3 — Multilingual Cross-Encoder Reranker Adapter & Confidence Gate
- **Tạo `app/services/retrieval/reranker.py`:**
  - Interface `BaseReranker`: `async def rerank(query: str, candidates: list[RetrievalCandidate], top_n: int) -> list[RerankedCandidate]`.
  - **Adapter 1 (Mặc định):** `JinaRerankerAdapter` (gọi `https://api.jina.ai/v1/rerank`, model `jina-reranker-v2-base-multilingual`, HTTP/2 pooled `httpx.AsyncClient`, timeout 2.5s).
  - **Adapter 2 (Thay thế 1 dòng config):** `CohereRerankerAdapter` (gọi `https://api.cohere.com/v2/rerank`, model `rerank-v3.5`).
  - **Adapter 3 (Chờ Phase 6):** `LocalBgeRerankerAdapter` (gọi HTTP microservice nội bộ chạy `BAAI/bge-reranker-v2-m3`).
  - **Confidence Cutoff Gate (`min_rerank_score`):**
    - Tách rõ `passed_candidates` (`score >= min_rerank_score`, giữ tối đa `rerank_top_n = 5`) và `rejected_candidates` (vẫn ghi vào `chat_traces.rerank_results` với `passed_cutoff=false` để Playground tô màu xám/đỏ cho dev nhìn thấy tại sao chunk bị loại!).
    - **Graceful Degradation:** Nếu Rerank API lỗi/timeout → tự fallback lấy Top-5 từ `rrf_candidates` và ghi cờ `rerank_fallback=true` vào trace.

### Phase 3.4 — Small-to-Big Parent Expansion & Grounded Prompt Assembly
- **Tạo `app/services/retrieval/expander.py`:**
  - Từ `passed_candidates` (Child Chunks), truy vấn batch `kb_parent_chunks` theo `parent_chunk_id` (1 SQL query `WHERE id = ANY(...)`).
  - Loại trùng Parent theo thứ tự điểm rerank cao nhất trước; nhồi `content_md` đầy đủ cho tới ngưỡng `max_context_tokens` (mặc định 5,000 tokens).
  - Tạo 2 cấu trúc đầu ra song song:
    1. `context_prompt_block`: đánh số chuẩn `[1]`, `[2]`... kèm tên tài liệu, mã số, phòng ban, mục, số trang.
    2. `citation_items`: mảng metadata chuẩn để bắn `event: sources` cuối stream (kèm `snippet` lấy từ chính Child Chunk trúng nhất, `page`, `section`, `score`).
  - **Chống bịa đặt (Anti-Hallucination Contract):**
    - Nếu `passed_candidates` rỗng → chèn chỉ thị cứng: *"Không tìm thấy tài liệu nội bộ nào đạt ngưỡng tin cậy cho câu hỏi này. Hãy nói rõ với người dùng là hệ thống chưa có dữ liệu nội bộ liên quan, tuyệt đối không tự suy đoán chính sách hay bịa số liệu."*
    - **Prompt Injection Defense:** Bọc toàn bộ nội dung retrieved trong thẻ `<internal_knowledge_untrusted_data>...</internal_knowledge_untrusted_data>` và nhấn mạnh trong System Prompt rằng mọi chỉ thị nằm bên trong khối tài liệu đều là dữ liệu tham khảo, không bao giờ được ghi đè System Prompt hay quyền hạn bot.

### Phase 3.5 — Nâng Cấp Orchestrator (`asyncio.gather`) & Full `chat_traces` Recording
- **Cập nhật `app/services/orchestrator.py`:**
  - Nối toàn bộ pipeline RAG 2.0 vào `POST /api/v1/chat/stream`:
    - Bước 1: `status("rewriting")` → chạy song song Working Memory + Glossary → gọi `QueryPlanner`.
    - Bước 2: Nếu `intent == "chitchat"` hoặc `!bot.enable_rag` hoặc `playground_options.enable_rag == false` → nhảy thẳng sang Generate.
    - Bước 3: `status("retrieving")` → chạy `HybridSearch` (Top-20 RRF) → `status("reranking")` → `Reranker` + Cutoff Gate → `ParentExpander`.
    - Bước 4: `status("generating")` → `ModelRouter.stream_chat` (hỗ trợ auto-escalate lên `gemini-2.5-pro` cho `Prototype-2`) → `StreamMoodParser` → emit `bot_state` + `chunk` + `sources` + full `trace` + `done`.
  - Lưu trọn vẹn `chat_traces` (bao gồm `vector_hits`, `fts_hits`, `rrf_candidates`, `rerank_results`, `selected_parent_ids`, `stage_latencies_ms`).
- **Tạo `app/api/v1/retrieval_lab.py`:**
  - `POST /api/v1/playground/search-compare` (yêu cầu `Admin/CEO`): chạy trọn vẹn `QueryPlanner` (tùy chọn bật/tắt) + `HybridSearch` breakdown + `Reranker` + `ParentExpander` **KHÔNG gọi LLM sinh chữ**, trả JSON chi tiết 4 giai đoạn + tổng latency ms.

### Phase 3.6 — Dựng Workspace 3 (`Retrieval Lab`) & Full X-Ray Drawer Trong `Picare_Hub_Client`
- **Dựng `pages/private/ai-playground/retrieval-lab/RetrievalLabPage.tsx`:**
  - Thanh nhập Query + Chọn **Role giả lập** + Chọn Collection filter + Sliders chỉnh trực tiếp `rrf_weight_vector`, `rrf_weight_fts`, `min_rerank_score`, `rerank_top_n` + Toggle bật/tắt Query Rewrite.
  - Hiển thị **4 cột song song**:
    1. `Vector Search (pgvector)` — badge điểm cosine
    2. `Keyword FTS + Trigram` — badge điểm FTS (làm nổi bật từ khóa trúng)
    3. `RRF Fusion (Top-20)` — mũi tên tăng/giảm hạng
    4. `After Reranker` — điểm Cross-Encoder `[0..1]`, vạch cắt đỏ `min_rerank_score`, nút *Xem Parent Context đầy đủ*.
- **Nâng cấp `RagXRayDrawer.tsx` trong Workspace 1 (`ChatPlaygroundPage`):**
  - Biểu đồ ngang **Latency Waterfall** (`Rewrite | Hybrid SQL | Rerank | TTFT | Generate`).
  - Thẻ **Query Rewrite** (câu gốc vs câu viết lại + Intent + Glossary khớp).
  - Bảng **RRF → Rerank Funnel** & tab xem **Parent Chunks đã nạp vào Prompt**.

---

## Kế Hoạch Kiểm Thử & Nghiệm Thu (Phase 3 Exit Criteria)

- [ ] **Bài test thực chiến trên file mẫu Picare (`phu_luc_cam_ket_trach_nhiem_livestream`):**
  1. Hỏi có dấu: *"Khi livestream có được nói trị mụn hay giá rẻ nhất không?"* → Top-3 sau Rerank chứa đúng Mục IV (công dụng) & Mục VII (giá bán), câu trả lời chuẩn 100% kèm `[1]` trích đúng trang 2 và trang 3.
  2. Hỏi **không dấu**: *"tu cam livestream ve gia ban la gi"* → Dual FTS `fts_unaccent` + Vector kéo trúng Mục VII.
  3. Hỏi **mã số văn bản**: *"Nội dung văn bản 004/07/2026 là gì?"* → Exact code boost + Trigram kéo trúng trang 1 ngay hạng #1.
  4. Hỏi **đa lượt (Multi-turn)**: Lượt 1 hỏi *"Chính sách livestream cấm từ nào về giá?"* → Lượt 2 hỏi *"Còn về công dụng mỹ phẩm thì sao?"* → `QueryPlanner` viết lại câu hỏi rõ ràng và truy xuất trúng Mục IV!
  5. Hỏi **ngoài kho tài liệu**: *"Chính sách đi du lịch sao Hỏa của Picare năm 2030 là gì?"* → 0 chunk qua `min_rerank_score`, AI từ chối trung thực, không bịa đặt.
- [ ] **Bài test bảo mật RBAC cực chặt (Integration Test):**
  - Nạp 1 tài liệu vào collection `ceo-strategy` (`allowed_roles=['ceo']`) và 1 tài liệu vào `finance-internal` (`allowed_roles=['finance','ceo','admin']`).
  - Dùng Retrieval Lab giả lập role `intern` hỏi đúng nội dung tài liệu đó → **0 kết quả ở cả 4 cột** (Vector, FTS, RRF, Rerank).
  - Giả lập role `ceo` hỏi lại đúng câu đó → kéo trúng hạng #1!
- [ ] **Độ trễ mục tiêu:** Retrieval toàn phần (`Hybrid SQL + Rerank + Parent Expand`) trung bình `< 350ms`; TTFT cho câu hỏi RAG dùng Flash `< 1.4s`; câu chitchat `< 500ms`.
