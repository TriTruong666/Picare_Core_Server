# Phase 4: Shared Member Memory Brain, CEO Dual-Context (`Prototype-5`), Tools & Context Caching

> **Mục tiêu Phase 4:** Biến 5 bot từ "trợ lý tra cứu đơn lẻ" thành **Đội Trợ Lý Đồng Bộ Thấu Hiểu Từng Thành Viên**: `Prototype-1` học gu giao tiếp và chia sẻ mượt sang `Prototype-2..5` theo RBAC chặt; `Prototype-5` (độc quyền CEO) kết hợp song song **Nội bộ Picare + Google Search Grounding** với nguồn trích dẫn minh bạch; kết nối Read-only Internal Tools có audit đầy đủ và bật Gemini Context Caching giảm chi phí 75–90%.
>
> - **Thời lượng ước tính (làm kỹ):** 5–6 ngày.
> - **Phụ thuộc:** Phase 3 hoàn tất & đạt ngưỡng chất lượng Retrieval Lab.

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 4.1 — Shared Member Memory Retriever (Tầng 2 Persona + Tầng 3 Semantic Facts)
- **Tạo `app/services/memory/retriever.py`:**
  - Quy tắc cô lập Namespace tuyệt đối:
    - Mọi user bình thường (`P1..P4`): chỉ đọc `namespace = 'standard'` và `access_scope IN ('shared_squad', 'bot_only' WHERE source_bot_id = current_bot)`.
    - User role `ceo` đang trò chuyện với `prototype-5`: đọc cả `standard` lẫn `ceo_private` (`access_scope IN ('shared_squad', 'ceo_only')`).
    - User role `ceo` đang trò chuyện với `P1..P4`: **chỉ đọc `standard`** (tuyệt đối không rò rỉ thông tin mật chiến lược `ceo_private` sang ngữ cảnh bot phòng ban!).
    - Phiên có `simulated_role != null` trên Playground: **tắt đọc/ghi memory thật** (hoặc chỉ cho đọc read-only nếu chọn test user riêng).
  - Chạy **song song trong `asyncio.gather()`** cùng với RAG Hybrid Search:
    - Query 1: Load `user_memory_personas` (`WHERE user_id = :uid AND namespace IN (...)`).
    - Query 2: Vector search Top-5 `user_memory_facts` (`halfvec_cosine_ops`, `is_active = true`, `expires_at IS NULL OR expires_at > now()`, `cosine_sim >= 0.45`) theo `query_embedding`.
  - Format khối `<member_memory_context>` siêu gọn (`Persona <= 300 tokens` + `5 Facts <= 200 tokens`) và ghi snapshot vào `chat_traces.memory_snapshot` để soi trên X-Ray!

### Phase 4.2 — Async Memory Extractor Worker Có Redis Debounce & Chống Xung Đột
- **Tạo `app/services/memory/extractor.py` & ARQ Job `extract_user_memory_job`:**
  - **Cơ chế Debounce tiết kiệm 75–80% chi phí:**
    - Sau mỗi lượt chat hoàn tất (bỏ qua `simulated_role`, bỏ qua câu user `< 15 ký tự`, bỏ qua nếu `bot.enable_memory == false`):
      - `turns = await redis.incr(f"ai:mem:turns:{user_id}:{conv_id}")`
      - `await redis.set(f"ai:mem:last_ts:{user_id}:{conv_id}", now_ts, ex=3600)`
      - Nếu `turns >= 5`: reset counter về 0 và enqueue ngay `extract_user_memory_job`.
      - Ngược lại: enqueue 1 job trễ `_defer_by=180` giây (dùng `_job_id=f"mem_idle:{user_id}:{conv_id}:{bucket}"` để tránh nhân bản job); khi job thức dậy, kiểm tra `now - last_ts >= 175` và `turns > 0` rồi mới chạy!
  - **Thuật toán Extraction có kiểm soát (`gemini-2.5-flash-lite`, Structured JSON):**
    - Đầu vào: `persona_json` hiện tại + 15 facts active gần nhất + 6–10 tin nhắn chưa trích xuất.
    - Chỉ trích xuất thông tin **có giá trị bền vững** (gu trình bày, cách xưng hô, phòng ban/dự án đang phụ trách, mục tiêu KPI, ràng buộc công việc); cấm lưu mật khẩu, số CCCD, dữ liệu nhạy cảm nhất thời.
    - Trả về `{persona_patch, facts_to_add, facts_to_supersede_ids}`.
    - **Chống phình Persona (`< 300 tokens`):** Merge `persona_patch` → đếm token → nếu vượt 280 tokens, nén tự động giữ các thuộc tính ưu tiên nhất.
    - **Chống trùng lặp Fact:** Tính embedding cho từng `fact_to_add` → kiểm tra cosine similarity với các facts active cùng `user_id` + `namespace`; nếu `>= 0.90` thì cập nhật `fact_text` & `confidence` bản cũ thay vì tạo bản sao.
    - Phát sự kiện Redis Pub/Sub `memory.updated` để tab Memory Inspector trên Playground cập nhật realtime!

### Phase 4.3 — `Prototype-5` (CEO Strategist): Dual-Context Internal + Google Search Grounding
- **Cập nhật `app/services/llm/gemini_provider.py` & `app/services/orchestrator.py`:**
  - Khóa bảo mật 2 lớp: Chỉ kích hoạt Google Search Grounding khi đồng thời thỏa:
    1. `bot_id == "prototype-5"` và `bot.enable_web_search == True`
    2. `effective_role == "ceo"` (hoặc Admin ở chế độ sandbox `hub_playground`)
    3. `QueryPlanner` đánh dấu `needs_web_search == True` (hoặc toggle Web Search bật tay trên Playground)
    4. **KHÔNG có chunk `local_only` nào trong context** (bảo vệ Residency Guard!).
  - Truyền `tools=[types.Tool(google_search=types.GoogleSearch())]` cho `gemini-2.5-pro`.
  - **Bóc tách `grounding_metadata` chuẩn xác:**
    - Đọc `chunk.grounding_metadata.grounding_chunks` và `web_search_queries` từ stream cuối của Gemini.
    - Đánh số tiếp nối sau các nguồn nội bộ: ví dụ `[1], [2]` là `type: "internal"` (từ `kb_documents`), `[3], [4]` là `type: "web"` (kèm `title` + `url` thật từ Google Grounding).
    - Lưu `web_search_queries` và `grounding_chunks` vào `chat_traces.web_grounding_meta`.
  - Prompt đặc thù của `Prototype-5`: Cấu trúc **Executive Briefing 3 phần**: *(1) Bối cảnh thị trường & bên ngoài [Web]* → *(2) Thực trạng nội bộ Picare [Nội bộ]* → *(3) Đề xuất hành động chiến lược & Rủi ro*.

### Phase 4.4 — Internal Read-Only Tools Framework & Squad Cross-Bot Delegation
- **Tạo `app/services/tools/registry.py`:**
  - `BaseTool` khai báo: `name`, `description`, `input_schema` (Pydantic), `allowed_bots`, `allowed_roles`, `is_read_only=True`, `timeout_s=8.0`.
  - Mọi lời gọi tool đều đi qua `ToolExecutor`:
    1. Kiểm tra lại RBAC (`effective_role in tool.allowed_roles` và `bot_id in tool.allowed_bots`) — **chống Prompt Injection tự gọi tool vượt quyền**.
    2. Validate input bằng Pydantic, chạy với `asyncio.wait_for(timeout_s)`.
    3. Tự động redact tham số nhạy cảm và ghi bản ghi vào **`ai_tool_audit_logs`**.
    4. Bắn SSE `event: tool_call` (`status: "running"`) và `event: tool_result` (`status: "done" | "error"`) cho UI hiển thị đẹp.
- **Triển khai nhóm Read-Only Tools đợt 1 (`app/services/tools/core_office_tools.py` & `squad_delegate.py`):**
  - `lookup_employee_directory`: tra cứu phòng ban/vai trò nhân sự qua `CoreAuthGrpcClient` (chỉ trả thông tin không nhạy cảm).
  - `get_kb_document_list`: liệt kê danh sách tài liệu/SOP mới nhất trong phạm vi quyền của user (giúp trả lời câu *"Công ty mình có những quy định nào về livestream?"*).
  - `consult_specialist_bot` (cho `Prototype-1` & `Prototype-5`): cho phép P1/P5 gọi tóm tắt nội bộ có kiểm soát từ `Prototype-2` (Finance) / `Prototype-3` (HR) / `Prototype-4` (Sales) khi user có quyền tương ứng.
  - Khung connector chuẩn (`httpx` + `X-Service-Token`) sẵn sàng cắm API đọc báo cáo từ `Picare-Office-Server`, `Picare_OMS_Server`, `Picare-WMS-Server`.

### Phase 4.5 — Gemini Context Caching Cho Bộ Tài Liệu Tĩnh Tần Suất Cao
- **Tạo `app/services/llm/context_cache.py`:**
  - Cho phép Admin đánh dấu các tài liệu lõi hay được hỏi lặp lại (vd: *Nội quy công ty, Bộ quy định Livestream, Quy chế tài chính*) để nạp vào **Gemini Context Cache** (`client.aio.caches.create(...)`, TTL 60 phút, tự renew bằng ARQ cron nếu có traffic).
  - Lưu `context_cache_name` và `context_cache_exp_at` trên `ai_prompt_versions`.
  - Khi gọi `GeminiProvider.stream_chat`, tự động gắn `cached_content=cache_name` nếu còn hạn → theo dõi cột `cached_tokens` trên `chat_messages` và `ai_usage_daily` để đo trực tiếp mức tiết kiệm chi phí **75–90%**.

### Phase 4.6 — Dựng Workspace 5 (`Memory Inspector`) & CEO Dual-Source UI Trong `Picare_Hub_Client`
- **Tạo `app/api/v1/memory.py`:**
  - Cho user thường: `GET/PATCH /api/v1/memory/me/persona`, `GET/DELETE /api/v1/memory/me/facts` (minh bạch & kiểm soát quyền riêng tư).
  - Cho Admin Playground: `GET/PATCH /api/v1/playground/memory/{user_id}`, `POST /api/v1/playground/memory/{user_id}/extract-now` (chạy ngay bỏ qua Debounce).
- **Dựng `pages/private/ai-playground/memory/MemoryInspectorPage.tsx`:**
  - Ô chọn/tìm `user_id` → hiển thị 3 khung trực quan:
    - Tier 1: Redis Working Memory messages + TTL đếm ngược.
    - Tier 2: Persona JSONB editor + thanh đo token (`xxx / 300 tokens`) + tab `standard` vs `ceo_private`.
    - Tier 3: Bảng Semantic Facts (lọc category, scope, confidence, nút Xóa/Vô hiệu hóa) + ô test *"Nhập câu hỏi để xem Top-5 Facts nào sẽ được kéo lên"* + nút **Force Extract Now**.
- **Nâng cấp `MarkdownMessageView.tsx` & `RagXRayDrawer.tsx`:**
  - Phân màu sắc rõ rệt Source Chips: **`[Nội bộ]`** (xanh dương, click mở modal trích đoạn & số trang) vs **`[Web]`** (xanh ngọc, click mở URL thật ở tab mới).
  - Hiển thị thẻ `Tool Calls` (tên tool + thời gian chạy) và tab `Memory Injected` trong X-Ray Drawer.

---

## Kế Hoạch Kiểm Thử & Nghiệm Thu (Phase 4 Exit Criteria)

- [ ] **Test Shared Memory xuyên suốt 5 bots:**
  - Chat 5 lượt với `Prototype-1` nói rõ: *"Mình thích trả lời siêu ngắn gọn, luôn mở đầu bằng bảng tóm tắt và gọi mình là anh Nam"* → ARQ Memory Extractor tự chạy → chuyển sang chat mới với `Prototype-2` (Finance) → `Prototype-2` lập tức xưng hô *"anh Nam"* và trình bày dạng bảng ngắn gọn mà không cần nhắc lại!
- [ ] **Test Cô lập `ceo_private`:**
  - CEO trao đổi bí mật chiến lược M&A với `Prototype-5` → fact lưu ở `namespace='ceo_private'`, `access_scope='ceo_only'` → xác minh test query từ `Prototype-1` / `Prototype-3` của chính CEO hoặc của bất kỳ user khác **tuyệt đối không đọc được** fact này.
- [ ] **Test CEO Dual-Context (`Prototype-5`):**
  - Hỏi câu kết hợp (*"Xu hướng dược mỹ phẩm phục hồi da hiện nay trên thị trường và quy định livestream công ty mình về nhóm từ cấm công dụng mỹ phẩm ra sao?"*) → câu trả lời trích dẫn rõ cả chip `[Nội bộ]` (từ file PDF livestream) lẫn chip `[Web]` (URL thật từ Google Grounding).
- [ ] **Test Debounce & Tool RBAC:**
  - Gửi 3 tin nhắn ngắn `"ok"`, `"cảm ơn"`, `"ừ"` → 0 lần gọi Memory Extractor LLM (0 chi phí thừa).
  - Prompt injection cố ép `Prototype-3` (HR) gọi tool tài chính hoặc truy cập tài liệu CEO → bị `ToolExecutor` chặn ghi nhận `result_status='denied'` trong `ai_tool_audit_logs`.
