# Phase 1: Unified Model Router, Chat SSE Engine, `[MOOD]` Parser & Hub Playground Chat

> **Mục tiêu Phase 1:** Đưa luồng Chat Streaming mượt mà đi vào hoạt động end-to-end từ **Python FastAPI → `Picare_Hub_Client` Playground**, kèm bộ Router LLM sẵn sàng đổi Cloud ↔ Local, quản lý hội thoại + Working Memory Redis, bộ bóc thẻ `[MOOD:...]` chuẩn xác 100%, hủy stream đa worker, và trình chỉnh sửa Prompt có phiên bản (Draft / Publish / Rollback).
>
> - **Thời lượng ước tính (làm kỹ):** 3–4 ngày.
> - **Phụ thuộc:** Phase 0 hoàn tất 100%.
> - **Không làm trong Phase 1:** Chưa chạy RAG tìm tài liệu (Phase 2–3), chưa chạy Memory Extractor dài hạn (Phase 4).

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 1.1 — Abstract `LlmProvider`, `GeminiProvider` & `OpenAiCompatProvider`
- **Tạo `app/services/llm/base.py`:**
  - Định nghĩa dataclasses chuẩn: `ChatMessageInput`, `LlmStreamChunk(delta, usage, finish_reason, grounding_chunks)`, `LlmUsage(input_tokens, output_tokens, cached_tokens)`.
  - Interface `BaseLlmProvider`:
    - `async def stream_chat(messages, system_instruction, config, tools=None) -> AsyncIterator[LlmStreamChunk]`
    - `async def generate_json(prompt, response_schema, config) -> tuple[dict, LlmUsage]`
    - `async def embed_texts(texts, task_type, output_dim) -> list[list[float]]`
    - `async def health_check() -> HealthCheckResult`
- **Tạo `app/services/llm/gemini_provider.py`:**
  - Sử dụng SDK chính chủ **`google-genai`** (`genai.Client(api_key=...).aio`).
  - Hỗ trợ đầy đủ:
    - `client.aio.models.generate_content_stream(...)`
    - `thinking_config=ThinkingConfig(thinking_budget=...)` (mặc định `0` cho `gemini-2.5-flash` để TTFT cực nhanh!).
    - Ghi nhận chính xác `usage_metadata` (`prompt_token_count`, `candidates_token_count`, `cached_content_token_count`).
    - Map lỗi SDK (`429 ResourceExhausted`, `503 Unavailable`, `TimeoutError`) sang hệ thống exception chuẩn `ProviderRetryableError` / `ProviderFatalError`.
- **Tạo `app/services/llm/openai_provider.py`:**
  - Sử dụng **`openai.AsyncOpenAI(base_url=..., api_key=...)`** (dùng sẵn chuẩn cho `vLLM` / `Ollama` ở Phase 6 hoặc test local bằng Ollama ngay trên Mac nếu muốn).
- **Tạo `app/services/llm/router.py` (`ModelRouter`):**
  - Đọc `ai_model_routes` (có cache TTL 60s + invalidate qua Redis Pub/Sub `ai:cache:invalidate`).
  - Resolve API key từ `os.environ.get(route.secret_env_key)` — **fail closed** nếu thiếu env.
  - Tính `cost_usd` chính xác theo bảng giá trong `ai_model_routes` (`input`, `output`, `cached`).
  - Hỗ trợ **Fallback Chain**: nếu model chính ném `ProviderRetryableError` trước khi emit token đầu tiên → tự động chuyển sang `fallback_route_id` (tôn trọng `residency_policy`!).

### Phase 1.2 — `StreamMoodParser` (Bóc Thẻ `[MOOD:...]` Tuyệt Đối Không Lọt Ra UI)
- **Tạo `app/services/llm/stream_parser.py`:**
  - Implement máy trạng thái 2 pha (`BUFFERING` → `PASSTHROUGH`):
    - Xử lý mọi trường hợp biên khi token LLM bị cắt rời ngang giữa thẻ:
      - Chunk 1: `"["`, Chunk 2: `"MOOD:"`, Chunk 3: `"cele"`, Chunk 4: `"brate]\n\n### Xin chào"` → emit `bot_state("celebrate")`, sau đó emit `chunk("### Xin chào")`.
      - Chunk 1 không bắt đầu bằng `[` (kể cả có khoảng trắng đầu dòng `"  ### Tóm tắt"`): xả ngay không chờ.
      - Thẻ mood không nằm trong `bot.supported_moods` (vd LLM bịa `[MOOD:dancing]`): fallback về `"idle"`, vẫn lọc bỏ thẻ rác không để lộ ra UI.
      - Stream quá 32 ký tự vẫn chưa thấy `]`: xả toàn bộ buffer thành text thường để tránh treo stream.
- **Bắt buộc viết bộ Unit Tests 12 edge cases** trong `tests/phase1/test_stream_mood_parser.py`.

### Phase 1.3 — Conversation Persistence, Working Memory Redis & Multi-Worker Cancel
- **Tạo `app/services/memory/working.py`:**
  - Key Redis: `ai:wm:{conversation_id}` lưu list JSON các tin nhắn gần nhất (giữ 12 tin mới nhất, TTL 2 giờ).
  - Nếu Redis miss → tự động load 12 tin gần nhất từ `chat_messages` (Postgres) và hydrate lại Redis.
  - Nếu `simulated_role` khác `null`: cô lập key riêng `ai:wm:sim:{conversation_id}`.
- **Tạo `app/services/chat_cancel.py`:**
  - `request_cancel(run_id, user_id)`: xác minh ownership qua key `ai:run:{run_id}:owner`, đặt `SET ai:cancel:{run_id} 1 EX 60`.
  - Trong vòng lặp stream của FastAPI: kiểm tra `is_cancelled(run_id)` mỗi 5 chunks hoặc khi `await request.is_disconnected()` → lập tức dừng stream LLM, lưu nội dung đã sinh kèm cờ `cancelled=true` và emit `event: done`.
- **Tạo `app/api/v1/chat.py` (REST Conversations + Feedback + Cancel):**
  - `GET /api/v1/conversations`, `GET/PATCH/DELETE /api/v1/conversations/{id}`, `GET /api/v1/conversations/{id}/messages`, `POST /api/v1/messages/{id}/feedback`, `POST /api/v1/chat/runs/{run_id}/cancel`.
  - **Rate Limiter phân tán trên Redis (`app/core/rate_limit.py`):** Sliding window theo `user_id` (mặc định 30 req/phút cho Mobile, 60 req/phút cho Admin Playground).

### Phase 1.4 — Chat Streaming Endpoint (`POST /api/v1/chat/stream`) & Trace Cơ Bản
- **Tạo `app/services/orchestrator.py` (Phiên bản Phase 1 — Chưa bật RAG):**
  - Luồng xử lý:
    1. Kiểm tra `require_bot_access` (có xử lý `simulated_role` hợp lệ cho Admin trên `hub_playground`).
    2. Tạo mới hoặc tải `chat_conversations` + lưu `chat_messages` (role=`user`).
    3. Emit `event: meta` + `event: status ("Đang kết nối trợ lý...")` ngay trong `< 50ms`.
    4. Tải song song (`asyncio.gather`): `active_prompt_version` (hoặc `prompt_version_id` override trên Playground) + `Working Memory` (Redis).
    5. Gọi `ModelRouter.stream_chat(...)` chạy qua `StreamMoodParser` → emit `event: bot_state` + `event: chunk`.
    6. Khi kết thúc: lưu `chat_messages` (role=`assistant`, `mood`, `usage`, `ttft_ms`, `total_ms`, `cost_usd`), cập nhật `chat_conversations.last_message_at` + auto-tạo tiêu đề ngắn cho hội thoại mới, lưu `chat_traces` (bản Phase 1: `stage_latencies_ms`, `assembled_prompt_preview`), cộng dồn `ai_usage_daily`, cập nhật Redis Working Memory.
    7. Emit `event: trace` (nếu Playground) + `event: done`.
- **Đặt đủ anti-buffering headers:** `X-Accel-Buffering: no`, `Cache-Control: no-cache, no-transform`.

### Phase 1.5 — Prompt Versioning & Model Routes Admin APIs
- **Tạo `app/api/v1/bots.py` & `app/api/v1/models_router.py`:**
  - Full CRUD Draft Prompt (`POST /bots/{id}/prompts`, `PATCH /bots/{id}/prompts/{ver_id}` chặn sửa bản đã publish!).
  - `POST /bots/{id}/prompts/{ver_id}/publish`: chuyển bản cũ thành `archived`, bản mới thành `published`, cập nhật `ai_bots.active_prompt_version_id` trong 1 transaction, bắn Redis Pub/Sub `ai:cache:invalidate` để toàn bộ workers cập nhật prompt trong `< 10ms`.
  - `GET/POST/PATCH /models/routes` + `POST /models/routes/{id}/health` (ping thật tới Gemini API để báo latency).

### Phase 1.6 — Dựng Khung Web Playground Phase 1 Trong `Picare_Hub_Client`
- **Tích hợp vào `Picare_Hub_Client` đúng chuẩn bảo mật Private UI** (chi tiết xem [04-hub-client-playground-spec.md](../04-hub-client-playground-spec.md)):
  - Cập nhật `src/config/paths.ts`, `src/config/dashboardAccess.ts` (`AI_PLAYGROUND_ROLES = ["admin", "ceo"]`, `DASHBOARD_SCOPE_ROLES["ai-playground"]`, `DASHBOARD_ROUTE_POLICIES`), `src/config/routes.config.tsx`, `src/routes/PrivateRoutes.tsx`.
  - Thêm Vite dev proxy `/ai-api` → `http://localhost:8020` trong `vite.config.ts` và cấu hình Nginx `/ai-api/` (`proxy_buffering off`) trong `nginx.conf`.
  - Xây `src/apis/ai.client.ts` (`aiAxiosClient` với `withCredentials: true` + `streamAiChat` bằng `fetch` + `AbortController`) và `src/types/ai.types.ts`.
  - Dựng `AIPlaygroundLayout.tsx` với thanh 6 Tabs (Tab 1 & Tab 4 active, các tab Phase 2–5 hiển thị trạng thái chờ sẵn khung sạch sẽ) + Health Status Pill.
  - **Dựng Workspace 1 (`ChatPlaygroundPage.tsx`):**
    - Chọn `Prototype-1..5`, Giả lập Role, Override Model Route, Stream Markdown + Bảng (`react-markdown` + `remark-gfm`), Badge Mood 3D, nút **Dừng (Cancel)**, nút 👍/👎, Basic X-Ray Drawer (TTFT, Total latency, Token/Cost, Prompt Preview).
  - **Dựng Workspace 4 (`PromptStudioPage.tsx` — bản cốt lõi):**
    - Xem danh sách version Prompt, tạo Draft, sửa System Prompt / Formatting Contract / Temperature, bấm **Publish / Rollback**, và bảng Model Routes + nút **Ping Health**.

---

## Kế Hoạch Kiểm Thử & Nghiệm Thu (Phase 1 Exit Criteria)

- [ ] **Unit Tests:** `StreamMoodParser` pass 100% 12 trường hợp cắt chunk ngẫu nhiên; `ModelRouter` fallback & cost calculator pass 100%.
- [ ] **Integration Tests:**
  - Stream thật với `gemini-2.5-flash` qua `POST /api/v1/chat/stream`: **event `status` < 100ms, TTFT < 1.2s**.
  - Bấm **Dừng** giữa chừng khi đang stream → `POST /chat/runs/{run_id}/cancel` dừng sinh token trong `< 300ms` và lưu bản ghi `cancelled=true`.
  - Publish Prompt v2 trên Hub Playground → gửi câu chat tiếp theo lập tức áp dụng Prompt v2 mà **không cần restart server**.
  - Đăng nhập trên `Picare_Hub_Client` bằng tài khoản `admin` truy cập `/dashboard/ai-playground/chat` mượt mà; tài khoản không có quyền (vd `warehouse`) bị chặn `403`.
- [ ] **Frontend Check:** `npm run lint` và `npm run build` trong `Picare_Hub_Client` pass 0 lỗi (xác minh `privateUiBuild` gom đúng chunk vào `/protected/`).
