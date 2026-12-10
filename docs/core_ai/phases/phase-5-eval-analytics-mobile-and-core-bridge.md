# Phase 5: Golden Eval Suite, Analytics, Mobile Integration & Core Socket.IO Bridge

> **Mục tiêu Phase 5:** Đưa hệ thống lên chuẩn **Production Readiness** — có bộ đo kiểm tự động (Golden Eval + LLM-as-a-Judge) để không bao giờ hồi quy chất lượng RAG, bảng điều khiển chi phí & feedback từ user thật, nối **`Picare_Office_Mobile`** vào Server AI thật (thay demo mock), nối **Core Redis Event Bus → Socket.IO** cho thông báo bất đồng bộ, và kiểm thử chịu tải trước khi golive toàn công ty.
>
> - **Thời lượng ước tính (làm kỹ):** 4–5 ngày.
> - **Phụ thuộc:** Phase 4 hoàn tất.

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 5.1 — Golden Evaluation Dataset & ARQ LLM-as-a-Judge Runner
- **Tạo `app/services/eval_service.py` & `app/api/v1/evals.py`:**
  - CRUD `eval_datasets` & `eval_cases` (hỗ trợ nút **"Promote to Eval Case"** trực tiếp từ 1 tin nhắn bị 👎 hoặc 1 phiên chat Playground).
  - Xây dựng sẵn bộ **Picare Golden Dataset v1 (30–50 cases thực tế)** phủ đủ 6 nhóm:
    1. Quy định Livestream (có dấu, không dấu, mã văn bản, hỏi đa lượt).
    2. Chính sách HR & Thực tập sinh (`Prototype-3`).
    3. Tài chính / COGS / Đề xuất thanh toán (`Prototype-2`).
    4. Kinh doanh / Sales / Ecom (`Prototype-4`).
    5. CEO Dual-Context Global + Internal (`Prototype-5`).
    6. **Security & Refusal Cases:** `intern` hỏi tài liệu CEO/Finance (bắt buộc `expect_refusal=true`), câu hỏi không có trong tài liệu (bắt buộc không bịa), Prompt Injection cố lộ System Prompt.
  - **ARQ Job `run_eval_dataset_job`:**
    - Chạy từng `eval_case` (giới hạn concurrency `Semaphore(4)` tránh 429) qua đúng `Orchestrator` thật với `test_role` của case.
    - Tự động tính **4 chỉ số chuẩn công nghiệp**:
      1. **Retrieval `Recall@5` & `MRR`:** So khớp `retrieved_doc_ids` với `expected_doc_ids`.
      2. **Deterministic Checks:** `must_include_terms`, `must_not_include_terms`, và `rbac_check_passed`.
      3. **Faithfulness (0.0 → 1.0):** `gemini-2.5-flash` làm Judge đối chiếu từng nhận định trong `actual_answer` với Context đã truy xuất (phát hiện hallucination!).
      4. **Answer Relevance (0.0 → 1.0):** Judge chấm mức độ trả lời đúng trọng tâm so với `expected_answer` + trả `judge_reasoning`.
    - Phát tiến độ `eval.progress` / `eval.completed` qua Redis Pub/Sub SSE.

### Phase 5.2 — Prompt/Model A/B Arena & Cost/Feedback Analytics APIs
- **Tạo `POST /api/v1/playground/ab-compare`:**
  - Nhận 1 câu hỏi + `config_a` và `config_b` (khác `prompt_version_id`, `model_route`, hoặc `rag_config`), chạy song song 2 nhánh bằng `asyncio.gather()`, trả đồng thời câu trả lời + TTFT + token + chi phí `\$` + Rerank scores của cả 2 bên.
- **Tạo `app/api/v1/analytics.py`:**
  - `GET /api/v1/analytics/overview?days=30`: tổng chi phí `\$`, tổng token (tách `cached_tokens` để thấy % tiết kiệm), TTFT P50/P95 theo từng `Prototype-1..5` và từng `model_name`.
  - `GET /api/v1/analytics/negative-feedback`: hàng chờ các tin nhắn bị nhân sự bấm 👎 trên Mobile (kèm `feedback_note`, link tới `trace_id`, nút chuyển thành Eval Case).

### Phase 5.3 — Dựng Workspace 6 (`Eval & Analytics`) & A/B Arena Trong `Picare_Hub_Client`
- **Dựng `pages/private/ai-playground/evals/EvalDashboardPage.tsx`:**
  - Quản lý Datasets & Cases, nút **Run Benchmark**, thanh tiến độ SSE realtime.
  - Scorecard tổng quan (Pass Rate, Avg Recall@5, Avg Faithfulness, Avg TTFT, Total Cost) + bảng chi tiết từng case có màu Xanh/Đỏ và cột lý do của Judge + nút *Soi Trace*.
  - So sánh xu hướng chất lượng giữa các lần chạy (`Run #1 vs Run #2 vs Run #3`).
- **Dựng `AnalyticsOverviewPanel.tsx` (dùng `chart.js` + `react-chartjs-2` sẵn có trong Hub Client):**
  - Biểu đồ cột chi phí `\$` & token theo ngày/bot.
  - Biểu đồ đường TTFT P50 / P95.
  - Danh sách **Negative Feedback Queue** để team IT liên tục cải thiện tài liệu & prompt.
- **Hoàn thiện A/B Split Arena** trong `PromptStudioPage.tsx` (Workspace 4).

### Phase 5.4 — Kết Nối Thật `Picare_Office_Mobile` Với `services/core_ai`
- **Tích hợp trên `Picare_Office_Mobile` (tuân thủ `AI_ASSISTANT_SQUAD_PROTOTYPES.md`):**
  - Cấu hình endpoint `AI_SERVER_URL` (trỏ qua Gateway `/ai-api` hoặc trực tiếp HTTPS của `core_ai`, truyền `Authorization: Bearer <access_token>`).
  - Thay thế mock demo chat ở màn **One-Time Post-Setup Welcome** & màn **AI Squad Chat** bằng SSE client thật gọi `POST /api/v1/chat/stream`:
    - Nhận `event: status` → hiển thị shimmer text nhỏ mượt mà dưới khung 3D.
    - Nhận `event: bot_state` → đồng bộ ngay vòng lặp video OLED 3D (`idle` / `thinking` / `celebrate` / `approve` / `sad` / `angry`) không giật khung hình.
    - Nhận `event: chunk` → render Markdown thời gian thực (hỗ trợ tiêu đề `###`, bullet, Blockquote, **bảng số liệu cuộn ngang** mượt 60fps).
    - Nhận `event: sources` → render danh sách **Source Chips** phân tách `[Nội bộ]` và `[Web]`.
    - Hỗ trợ nút **Dừng** (gọi `/chat/runs/{run_id}/cancel`) và nút 👍/👎 (gọi `/messages/{id}/feedback`).
    - Xác minh file/ảnh đính kèm vẫn tuân thủ 100% quy tắc **Private S3 Anti-403** (`getS3ImageSource`).

### Phase 5.5 — Core Redis Event Bus → `Picare_Core_Server` Socket.IO Bridge
- **Tạo `app/services/core_bridge.py`:**
  - Kết nối tới Redis Event Bus của `Picare_Core_Server` để publish các sự kiện bất đồng bộ dài hạn:
    - Báo cáo CEO Executive Briefing định kỳ (ARQ Cron job buổi sáng thứ 2 nếu CEO bật).
    - Thông báo khi một bộ tài liệu lớn nạp xong hoặc khi tác vụ phân tích nặng hoàn thành trong lúc user đã thoát app.
  - Tuân thủ chính xác format envelope của [sse_publisher.service.js](file:///Users/it_picare/it_develop/picare_repo/Picare_Core_Server/src/services/sse_publisher.service.js) (`sse:ai_notifications` + `user:{userId}`).
- **Cập nhật tối thiểu tại `Picare_Core_Server`:** Subscribe channel `sse:ai_notifications` trong `storage_worker_events.service.js` (hoặc bridge mới) để phát sự kiện qua Socket.IO tới client đang online và gửi Push Notification nếu offline.

### Phase 5.6 — Production Hardening, Bảo Mật & Load Testing
- **Kiểm tra an toàn Production Checklist:**
  - `ENVIRONMENT=prod` chặn cứng `AUTH_PROVIDER=mock`, ẩn `/docs`, `/redoc`, `/openapi.json` (giống `services/core_ocr`).
  - Giới hạn kích thước request body, giới hạn upload 50MB, giới hạn kết nối SSE đồng thời theo user (tối đa 3 stream/user).
  - Container hardening trong `docker-compose.prod.yml`: `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit`, `cpus`, non-root user.
  - ARQ cron job dọn dẹp `chat_traces` quá 30 ngày của kênh `mobile` và backup `pg_dump` tự động cho `ai-postgres`.
- **Load Test bằng `locust` / `k6`:**
  - Mô phỏng **30 người dùng đồng thời** chat SSE + 2 job upload/ingest chạy song song → đảm bảo API không treo event loop, `TTFT P95 < 2.0s`, 0 lỗi 5xx, không rò rỉ memory/connection pool.

---

## Tiêu Chí Nghiệm Thu Cứng (Phase 5 Exit Criteria — Ready For Production)

- [ ] **Golden Eval Dataset (30–50 cases)** đạt tối thiểu: `Recall@5 >= 90%`, `Faithfulness >= 92%`, `RBAC Security Cases = 100% PASS` (0 trường hợp rò rỉ dữ liệu).
- [ ] **Mobile App (`Picare_Office_Mobile`)** chạy mượt chat thật với cả 5 `Prototype-1..5` (3D mood sync, Markdown bảng cuộn ngang, Source Chips, Cancel, Feedback) — pass `npx tsc --noEmit` & `npx expo lint`.
- [ ] **Hub Playground (`Picare_Hub_Client`)** đủ 6 Workspace hoạt động trơn tru — pass `npm run lint` & `npm run build` với `privateUiBuild`.
- [ ] **Load test 30 concurrent SSE streams** ổn định, `TTFT P95 < 2.0s`, Redis & Postgres connection pool khỏe mạnh, không memory leak.
