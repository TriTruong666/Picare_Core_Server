# Phase 2: Document Ingestion Pipeline (ARQ Worker), Smart Parsers, Dual OCR & Knowledge Studio

> **Mục tiêu Phase 2:** Xây dựng dây chuyền nạp tài liệu nội bộ **bền vững, không mất bảng biểu, không cắt cụt ngữ cảnh, đọc được cả PDF scan ký tay**, kèm màn hình **Knowledge Studio** trên `Picare_Hub_Client` để tận mắt kiểm tra từng file Markdown và từng Parent/Child Chunk trước khi đưa vào RAG!
>
> - **Thời lượng ước tính (làm kỹ):** 5–6 ngày.
> - **Phụ thuộc:** Phase 0 & Phase 1 hoàn tất.
> - **Điểm mấu chốt:** Làm thật kỹ khâu **Parse → OCR → Parent-Child Chunking → Contextual Header → Embedding**. Dữ liệu đầu vào sạch và giàu ngữ cảnh là 70% thắng lợi của RAG!

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 2.1 — ARQ Background Worker & Persistent SSE (`GET /api/v1/events/stream`)
- **Thiết lập `app/worker.py` (ARQ trên Redis):**
  - Định nghĩa `WorkerSettings` với startup/shutdown hooks (khởi tạo Async DB Pool, Redis, Core S3 gRPC channel, Gemini client, HTTP/2 client).
  - Cấu hình retry có kiểm soát (`max_tries=3`, `job_timeout=600` cho PDF dày 100+ trang).
- **Xây `app/services/event_bus.py` (Redis Pub/Sub Multi-Worker):**
  - `publish_user_event(user_id, event_type, payload)` → bắn lên `ai:events:user:{user_id}` và `ai:events:broadcast:admin`.
  - `subscribe_events(principal)` → async generator subscribe Redis Pub/Sub + heartbeat `: keepalive\n\n` mỗi 15 giây + tự đóng sạch khi client ngắt kết nối.
- **Tạo `app/api/v1/events.py`:** `GET /api/v1/events/stream` (Persistent SSE thay thế hoàn toàn `SSEService._queues` trong RAM của repo cũ).

### Phase 2.2 — Collections, File Upload (S3 gRPC) & Document Versioning
- **Tạo `app/api/v1/knowledge.py` (Nhóm Collections & Documents):**
  - `CRUD /api/v1/kb/collections`: Khi cập nhật `allowed_roles`, `department`, `residency_policy`, hoặc `is_active` trên collection → chạy `UPDATE kb_chunks SET ... WHERE collection_id = :id` trong cùng transaction!
  - `POST /api/v1/kb/documents/upload`:
    1. Kiểm tra phần mở rộng hợp lệ (`pdf`, `docx`, `xlsx`, `csv`, `md`, `txt`), kiểm tra **magic bytes** (chống giả mạo đuôi file) và giới hạn kích thước (`<= 50 MB`).
    2. Tính `checksum_sha256`. Kiểm tra trùng trong cùng `collection_id` (`is_latest=true`) → trả `409 ERR_AI_DUPLICATE_DOC` trừ khi gửi `supersedes_document_id`.
    3. Upload file gốc lên S3 qua `CoreS3GrpcClient` vào prefix `core-ai/knowledge/{collection_slug}/{doc_id}/`.
    4. Xử lý Versioning: nếu có `supersedes_document_id`, tăng `version = old.version + 1` (chỉ chuyển bản cũ sang `is_latest = false` **SAU KHI** bản mới index thành công, tránh khoảng trống mất dữ liệu giữa chừng!).
    5. Tạo bản ghi `kb_documents` + `kb_ingestion_jobs` và enqueue ARQ job `ingest_document_job`.

### Phase 2.3 — Format Parsers Chuyên Biệt (Triệt Tiêu Lỗi Mất Bảng & Mất Trang)
- **Tạo `app/services/ingestion/parsers.py`:**
  - Định nghĩa cấu trúc đầu ra chuẩn `ParsedPage(page_number: int, markdown: str, used_ocr: bool, char_count: int, image_ratio: float)`.
  - **Parser 1 — Digital PDF (`pymupdf4llm` + tùy chọn `docling`):**
    - Tách theo từng trang (`page_chunks=True`) để bảo toàn chính xác `page_number`.
    - Phát hiện và gỡ bỏ lặp header/footer vô nghĩa (vd số trang `Trang 1/4` lặp đều ở mép dưới).
    - Hỗ trợ chọn `parser="docling"` cho PDF báo cáo tài chính nhiều bảng gộp ô phức tạp.
  - **Parser 2 — DOCX XML Body + Table Walker (`python-docx`):**
    - **FIX TRIỆT ĐỂ LỖI REPO CŨ:** Duyệt trực tiếp `doc.element.body` theo đúng thứ tự xuất hiện của `<w:p>` (Paragraph + Heading 1/2/3/4 + List bullets) và `<w:tbl>` (Table).
    - Chuyển mọi `<w:tbl>` thành **Markdown Table chuẩn** (xử lý cả ô gộp ngang/dọc đơn giản, thoát ký tự `|` và xuống dòng trong ô bằng `<br>`).
  - **Parser 3 — Excel & CSV (`openpyxl` + `pandas`):**
    - Đọc từng Sheet có dữ liệu; bỏ các dòng/cột hoàn toàn trống; tự động nhận diện dòng Header của bảng; xuất Markdown Table kèm metadata tên Sheet, số dòng, đơn vị tính (nếu phát hiện ở dòng tiêu đề).
  - **Parser 4 — Markdown / Plain Text:** Chuẩn hoá encoding UTF-8 (fallback `charset-normalizer`), chuẩn hoá dấu xuống dòng `\n`.

### Phase 2.4 — Smart Scanned-PDF Detector & Dual OCR (`Gemini Vision` + `core_ocr`)
- **Tạo `app/services/ingestion/vision_ocr.py`:**
  - Chạy heuristic kiểm tra từng trang PDF sau bước PyMuPDF:
    - Nếu `char_count < 60 and image_ratio > 0.35`, hoặc tỷ lệ ký tự lỗi font `> 15%`, hoặc `force_ocr=true` → render trang ra ảnh PNG 200 DPI bằng `fitz.Pixmap`.
  - **Nhánh A (`residency_policy == "cloud_allowed"` — Mặc định):**
    - Gọi `GeminiProvider.vision_ocr(png_bytes)` dùng **`gemini-2.5-flash`** (chạy song song tối đa 4 trang cùng lúc bằng `asyncio.Semaphore(4)`).
    - Prompt chuyên biệt cho tài liệu Việt Nam: giữ nguyên đề mục `I, II, III, Điều 1`, giữ danh sách bullet, chuyển bảng thành Markdown Table, giữ chính xác con số/mã hiệu (`004/07/2026/...`), đánh dấu `[Chữ ký / Con dấu]` thay vì bịa chữ.
  - **Nhánh B (`residency_policy == "local_only"`):**
    - Gửi ảnh trang qua `httpx.AsyncClient` tới **`http://core-ocr:8010`** kèm `X-Service-Token` (tái sử dụng 100% engine PaddleOCR nội bộ của `Picare_Core_Server`).
- **Lưu bản Markdown tổng hợp sau Parse/OCR lên S3** (`parsed_markdown_s3_key`) để phục vụ xem lại trên Document Inspector mà không tốn tiền parse/OCR lại!

### Phase 2.5 — Structure-Aware Parent-Child Chunker
- **Tạo `app/services/ingestion/chunker.py`:**
  - Đếm token chính xác bằng `tiktoken` (`cl100k_base` làm xấp xỉ ổn định nhanh, không phải tải tokenizer nặng).
  - **Bước 1 — Tách Parent Sections (`target = 1,200`, `max = 2,000` tokens):**
    - Nhận diện ranh giới mục từ cả Heading Markdown (`#`, `##`, `###`) lẫn mẫu văn bản hành chính Việt Nam (`^(?:CHƯƠNG|PHẦN|MỤC|ĐIỀU)\s+[IVXLCDM0-9]+`, `^[IVXLCDM]+\.\s+`).
    - Xây `section_path` kiểu breadcrumb (vd: `Phụ lục Livestream > IV. Nhóm từ cấm về công dụng mỹ phẩm`).
    - **Bảo toàn bảng biểu:** Nhận diện khối Markdown Table (`|...|`). Nếu bảng vượt `1,800` tokens, cắt theo batch dòng và **chèn lại 2 dòng Header bảng** ở đầu mỗi khối cắt!
  - **Bước 2 — Tách Child Chunks từ từng Parent (`target = 350`, `max = 450`, `overlap = 60` tokens):**
    - Ưu tiên cắt ở ranh giới đoạn `\n\n`, kế đến là ranh giới bullet `\n- ` / `\n• `, tuyệt đối không cắt ngang giữa 1 dòng bảng.
    - Bảo đảm cứng **Invariant:** `chunk_tokens <= 480` (luôn nhỏ hơn `2,048` của `gemini-embedding-001` trên 4 lần!).

### Phase 2.6 — Batch Contextualizer (`Flash-Lite`), Dual Embedding & Transactional Persist
- **Tạo `app/services/ingestion/contextualizer.py`:**
  - Lấy bản tóm tắt ngắn (600 ký tự đầu của tài liệu + metadata `title`, `doc_code`, `department`, `effective_from`).
  - Với mỗi Child Chunk, gọi song song (`Semaphore(8)`) bằng `gemini-2.5-flash-lite` sinh `contextual_header` (tối đa 45 tokens, định dạng `[Tài liệu: ... | Mục: ... | Ngữ cảnh: ...]`).
  - Nếu collection là `local_only` (chưa có Local LLM ở Phase 2): tự động dùng **Deterministic Breadcrumb Header** (`[Tài liệu: {title} ({doc_code}) | Phòng: {dept} | Mục: {section_path} | Trang: {page}]`) — 0 byte gửi ra ngoài!
- **Tạo `app/services/ingestion/pipeline.py`:**
  - Tạo embedding theo batch 64 chunks bằng **`gemini-embedding-001`** (`task_type="RETRIEVAL_DOCUMENT"`, `output_dimensionality=1536`).
  - Ghi DB trong **1 Transaction nguyên tử**:
    1. Xóa chunks cũ của `document_id` (nếu là re-index).
    2. Bulk insert `kb_parent_chunks` và `kb_chunks` (cột `fts_vi` và `fts_unaccent` tự sinh bởi Postgres `GENERATED ALWAYS AS ... STORED`).
    3. Cập nhật `kb_documents.status = 'indexed'`, `page_count`, `parent_chunk_count`, `child_chunk_count`, `indexed_at = now()`.
    4. Nếu có `superseded_by` (bản cũ): đặt `is_latest = false` trên cả `kb_documents` lẫn `kb_chunks` của bản cũ!
  - Cập nhật `kb_ingestion_jobs` và bắn sự kiện `ingestion.progress` ở từng chặng (`10% -> 30% -> 50% -> 70% -> 90% -> 100%`) qua Redis Pub/Sub.
- **Tạo API Inspector & Glossary (`app/api/v1/knowledge.py`):**
  - `GET /kb/documents/{id}/markdown`, `GET /kb/documents/{id}/chunks`, `PATCH /kb/chunks/{chunk_id}` (chỉnh sửa nóng & re-embed 1 chunk), `POST /kb/documents/{id}/reindex`, `CRUD /kb/glossary`.

### Phase 2.7 — Dựng Workspace 2 (`Knowledge Studio`) Trong `Picare_Hub_Client`
- Dựng `useAiEventStream.ts` kết nối `GET /ai-api/api/v1/events/stream`.
- Dựng `KnowledgeStudioPage.tsx`:
  - Sidebar Collections (tạo/sửa quyền `allowed_roles`, badge `Cloud` / `Local Only`).
  - Bảng Documents kèm thanh tiến độ SSE realtime trực tiếp trên từng hàng đang nạp, nút Upload nhiều file (nhập `doc_code`, ngày hiệu lực, chọn bản bị thay thế), nút Re-index (có checkbox *Bật Force OCR*), nút Xoá.
  - **`DocumentInspectorModal.tsx`:** Giao diện 2 cột — Trái xem **Markdown gốc sau Parse/OCR** (nhấn mạnh trang nào đã chạy OCR), Phải xem **Cây Parent → Child Chunks** làm nổi bật `contextual_header` màu tím và cho phép **Edit & Re-embed** từng chunk.
  - **`GlossaryManagerPanel.tsx`:** Bảng quản lý từ viết tắt Picare (`PIC`, `PLCKTN`, `COGS`, `SKU`, `OMS/WMS/SFA`).

---

## Kế Hoạch Kiểm Thử & Nghiệm Thu (Phase 2 Exit Criteria)

- [ ] **Test trên tài liệu thật của Picare:**
  - Nạp file mẫu `phu_luc_cam_ket_trach_nhiem_livestream-...-ky_tay.pdf` (có danh sách kéo dài qua trang + chữ ký trang 4):
    - Kiểm tra trên Document Inspector: trang 2 các bullet `• Chắc chắn khỏi`, `• Bao khỏi` có đầy đủ `contextual_header` chỉ rõ thuộc **Mục III: Từ cấm cam kết hiệu quả tuyệt đối khi livestream**.
    - Toàn bộ chunks đều có `page_number` chính xác (`1..4`, không còn `"N/A"`).
  - Nạp 1 file **DOCX có bảng biểu** (hợp đồng / bảng chính sách): kiểm tra bảng xuất hiện nguyên vẹn dạng Markdown Table trong Parent & Child Chunks (không mất như repo cũ!).
  - Nạp 1 file **Excel `.xlsx`** (bảng số liệu COGS / báo giá): kiểm tra đọc đủ các Sheet, bảng lớn tự lặp lại Header khi tách.
  - Nạp 1 file **PDF scan ảnh thuần**: xác nhận tự động kích hoạt Gemini Vision OCR (với `cloud_allowed`) hoặc `core_ocr` (với `local_only`).
- [ ] **Test Versioning & RBAC Sync:** Upload bản v2 thay thế bản v1 → xác nhận bản v1 tự chuyển `is_latest=false` ở cả `kb_documents` và `kb_chunks`; đổi quyền collection → đồng bộ ngay xuống `kb_chunks`.
- [ ] **Test Invariant & Unit Tests:** `pytest tests/phase2/` pass 100%, khẳng định không có bất kỳ chunk nào vượt 480 tokens.
