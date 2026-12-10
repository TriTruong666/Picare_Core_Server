# 02. Đặc Tả Giao Thức: Auth, REST APIs, SSE, WebSocket & Core Bridge

> Tài liệu khóa hợp đồng giao tiếp giữa **`services/core_ai` (FastAPI :8020)** với **3 client chính**:
> 1. `Picare_Office_Mobile` (React Native / Expo — `Authorization: Bearer <jwt>`)
> 2. `Picare_Hub_Client` (React 19 Web Playground — HTTP-only `Cookie: token=<jwt>`, `credentials: "include"`)
> 3. Các dịch vụ nội bộ (`Picare_Core_Server`, `Picare-Office-Server`, `OMS/WMS/SFA` — `X-Service-Token`)

---

## 1. Xác Thực (Dual Auth) & Chuẩn Hoá RBAC

### 1.1. Luồng Xác Thực Token

Mọi request tới `/api/v1/*` (trừ `/health/live`, `/health/ready`) đi qua `AuthDependency`:

1. **Đọc credential theo thứ tự ưu tiên:**
   - `X-Service-Token` (so sánh `hmac.compare_digest` giống `services/core_ocr`) → cấp principal kiểu `service` (có thể truyền kèm `X-Act-As-User-Id` & `X-Act-As-Role` nếu gọi thay mặt user từ Core Server).
   - `Authorization: Bearer <jwt>` (từ Mobile App).
   - `Cookie: token=<jwt>` (từ `Picare_Hub_Client` gửi qua `withCredentials: true` / `credentials: "include"`).
2. **Xác thực qua Picare Core gRPC (`AuthService.VerifyToken` trên `picare-core-server:50051`):**
   - Dùng `grpc.aio.insecure_channel` tái sử dụng **1 persistent channel duy nhất** trong `app.state` (KHÔNG mở/đóng channel mới mỗi request như `Medimate-RAG-Service`!).
   - **Redis Cache (TTL = 60 giây):** Key `ai:auth:tok:{sha256(token)}` lưu `{user_id, name, raw_role, canonical_role, department_group}`. Giảm latency auth từ ~8ms xuống < 1ms.
   - **Dev Mock Mode (`AUTH_PROVIDER=mock` chỉ cho `ENVIRONMENT=dev|test`):** Khóa cứng `RuntimeError` nếu bật mock trên `prod`.

### 1.2. Bảng Chuẩn Hoá Role (`RoleNormalizer`)

Do `Picare_Core_Server` ([role.enum.js](file:///Users/it_picare/it_develop/picare_repo/Picare_Core_Server/src/common/enum/role.enum.js)) và `Picare_Hub_Client` ([User.ts](file:///Users/it_picare/it_develop/picare_repo/Picare_Hub_Client/src/types/User.ts)) có một số biến thể tên role, `core_ai` chuẩn hoá ngay tại tầng Auth:

| Raw Role từ Core / Hub | Canonical Role | Nhóm Phòng Ban (`dept_groups`) | Đội Trợ Lý 3D Được Phép Thấy |
| :--- | :--- | :--- | :--- |
| `ceo` | `ceo` | `["general","hr","finance","sales","ecom","marketing","logistics","warehouse","ceo_only"]` | `P1`, `P2`, `P3`, `P4`, **`P5` (Độc quyền)** |
| `admin` | `admin` | `["general","hr","finance","sales","ecom","marketing","logistics","warehouse"]` *(KHÔNG tự động xem `ceo_only` trừ cờ giả lập Playground có audit)* | `P1`, `P2`, `P3`, `P4` *(Playground Admin có thể test P5 ở mode sandbox)* |
| `finance` | `finance` | `["general","finance"]` | `P1`, `P2`, `P3` |
| `hr` | `hr` | `["general","hr"]` | `P1`, `P3` |
| `sale_lead`, `sale_staff`, `sales`, `business_development` | `sales` | `["general","sales"]` | `P1`, `P3`, `P4` |
| `ecom_lead`, `ecom_staff`, `ecom`, `marketing`, `admin_brand` | `marketing_ecom` | `["general","ecom","marketing","sales"]` | `P1`, `P3`, `P4` |
| `logistics`, `warehouse`, `supply_chain`, `qc` | `operations` | `["general","logistics","warehouse"]` | `P1`, `P3` |
| `intern`, `default`, `demo` | `intern` | `["general"]` | `P1`, `P3` |

### 1.3. Quy Tắc Giả Lập Role Trên Web Playground (`simulated_role`)

- Chỉ tài khoản có `canonical_role == "admin"` hoặc `"ceo"` trên kênh `source_channel == "hub_playground"` mới được gửi `playground_options.simulate_role`.
- Khi `simulate_role` được bật:
  - Toàn bộ SQL RAG filter, danh sách bot, và Tool ACL chạy theo quyền của `simulate_role` (giúp Admin kiểm chứng *"nếu là Intern hỏi câu về lương/COGS/CEO thì AI có chặn sạch không?"*).
  - **Không bao giờ** ghi đè `user_memory_personas` hay `user_memory_facts` thật của user trong phiên giả lập.

---

## 2. Chuẩn Response Envelope & Mã Lỗi

Đồng bộ phong cách với `Picare_Core_Server` và `services/core_ocr`:

```json
// Thành công
{
  "success": true,
  "message": "OK",
  "data": { ... },
  "request_id": "a1b2c3d4e5f6..."
}

// Lỗi
{
  "success": false,
  "error": {
    "code": "ERR_AI_FORBIDDEN_BOT",
    "message": "Vai trò của bạn không có quyền truy cập trợ lý này."
  },
  "request_id": "a1b2c3d4e5f6..."
}
```

**Danh mục mã lỗi chuẩn (`ERR_AI_*`):**
- `ERR_AI_UNAUTHORIZED` (401) — Thiếu hoặc hết hạn JWT/Cookie/Service Token.
- `ERR_AI_FORBIDDEN_BOT` (403) — Truy cập bot vượt quyền (vd: non-CEO gọi `prototype-5`).
- `ERR_AI_FORBIDDEN_PLAYGROUND` (403) — Truy cập API Playground/Admin không đủ quyền.
- `ERR_AI_RATE_LIMITED` (429) — Vượt hạn mức request/phút theo `user_id` (trả kèm header `Retry-After`).
- `ERR_AI_FILE_UNSUPPORTED` (400) — MIME/magic-bytes không hợp lệ hoặc vượt giới hạn kích thước (mặc định 50 MB).
- `ERR_AI_DUPLICATE_DOC` (409) — Trùng `checksum_sha256` trong cùng collection (trừ khi gửi `force_new_version=true`).
- `ERR_AI_RESIDENCY_BLOCKED` (403) — Tài liệu `local_only` không được phép đẩy ra model Cloud.
- `ERR_AI_PROVIDER_UNAVAILABLE` (503) — Cả model chính lẫn fallback đều lỗi/timeout.

---

## 3. Danh Mục Toàn Bộ REST APIs (`/api/v1`)

### 3.1. Nhóm Health & System
| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :--- | :--- |
| `GET` | `/health/live` | Public | Trả 200 nếu tiến trình sống. |
| `GET` | `/health/ready` | Public | Ping PostgreSQL (`SELECT 1`), Redis (`PING`), trạng thái gRPC channel & Model Router config. |

### 3.2. Nhóm Bots & Prompt Versioning
| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/bots` | User | Danh sách `Prototype-1..5` đã lọc cứng theo role hiện tại (kèm metadata 3D, moods, active prompt version). |
| `GET` | `/api/v1/bots/{bot_id}` | User | Chi tiết 1 bot (403 nếu vượt quyền). |
| `PATCH` | `/api/v1/bots/{bot_id}` | Admin | Cập nhật model route, escalation route, tools, collections mặc định, `enable_web_search`. |
| `GET` | `/api/v1/bots/{bot_id}/prompts` | Admin | Liệt kê tất cả phiên bản prompt (`draft`, `published`, `archived`). |
| `POST` | `/api/v1/bots/{bot_id}/prompts` | Admin | Tạo phiên bản Draft mới (copy từ bản published gần nhất hoặc từ payload). |
| `PATCH` | `/api/v1/bots/{bot_id}/prompts/{version_id}` | Admin | Chỉnh sửa bản `draft` (từ chối 409 nếu bản đã `published` — đảm bảo bất biến!). |
| `POST` | `/api/v1/bots/{bot_id}/prompts/{version_id}/publish` | Admin | Publish bản draft (hoặc rollback về bản cũ), đồng thời bắn Redis Pub/Sub `ai:cache:invalidate` trên mọi worker. |

### 3.3. Nhóm Chat, Conversations & Feedback
| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/chat/stream` | User | **SSE Chat chính** (xem mục 4.1). |
| `POST` | `/api/v1/chat/runs/{run_id}/cancel` | User (owner) | Set key Redis `ai:cancel:{run_id}` (TTL 60s) để dừng sinh token ngay lập tức trên bất kỳ worker nào. |
| `GET` | `/api/v1/conversations` | User | Danh sách hội thoại (`?bot_id=&source_channel=&cursor=&limit=20`). |
| `GET` | `/api/v1/conversations/{id}` | User (owner) | Chi tiết hội thoại. |
| `PATCH` | `/api/v1/conversations/{id}` | User (owner) | Đổi tiêu đề hoặc archive (`archived_at`). |
| `DELETE` | `/api/v1/conversations/{id}` | User (owner) | Xóa hội thoại + tin nhắn + working memory Redis tương ứng. |
| `GET` | `/api/v1/conversations/{id}/messages` | User (owner) | Phân trang lịch sử tin nhắn (kèm `citations`, `mood`, `feedback_score`). |
| `POST` | `/api/v1/messages/{message_id}/feedback` | User (owner) | Body: `{"score": 1 | -1 | 0, "note": "..."}`. |
| `GET` | `/api/v1/messages/{message_id}/trace` | Admin | Trả toàn bộ bản ghi `chat_traces` (X-Ray) của 1 câu trả lời. |

### 3.4. Nhóm Knowledge Studio (Collections, Documents, Chunks, Glossary)
| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :--- | :--- |
| `GET/POST` | `/api/v1/kb/collections` | Admin | Liệt kê / tạo collection (`department`, `visibility`, `allowed_roles`, `residency_policy`). |
| `PATCH/DELETE` | `/api/v1/kb/collections/{id}` | Admin | Sửa quyền (tự động đồng bộ `allowed_roles` xuống `kb_chunks` trong 1 transaction) hoặc vô hiệu hoá. |
| `POST` | `/api/v1/kb/documents/upload` | Admin | Multipart upload 1 hoặc nhiều file + metadata (`collection_id`, `doc_code`, `effective_from`, `effective_to`, `tags`, `supersedes_document_id`, `auto_ingest=true`). |
| `GET` | `/api/v1/kb/documents` | Admin | Lọc theo `collection_id`, `status`, `is_latest`, `search`, phân trang. |
| `GET` | `/api/v1/kb/documents/{id}` | Admin | Chi tiết tài liệu + lịch sử `kb_ingestion_jobs` + URL/endpoint xem Markdown đã parse. |
| `GET` | `/api/v1/kb/documents/{id}/markdown` | Admin | Trả về nội dung Markdown sạch sau bước Parse/OCR (đọc từ S3 qua gRPC). |
| `POST` | `/api/v1/kb/documents/{id}/reindex` | Admin | Enqueue lại ARQ Ingestion Job (tùy chọn `force_ocr=true`, `parser="docling"`). |
| `DELETE` | `/api/v1/kb/documents/{id}` | Admin | Xóa file trên S3 gRPC + cascade xóa parent/child chunks. |
| `GET` | `/api/v1/kb/documents/{id}/chunks` | Admin | Trả về cây `Parent Chunks -> Child Chunks` kèm `contextual_header`, `token_count`, `page_number`. |
| `PATCH` | `/api/v1/kb/chunks/{chunk_id}` | Admin | Chỉnh sửa nóng `raw_content` hoặc `contextual_header` của 1 chunk và tự động re-embed ngay lập tức. |
| `GET/POST/PATCH/DELETE` | `/api/v1/kb/glossary` | Admin | Quản lý từ điển viết tắt & từ đồng nghĩa nội bộ Picare. |

### 3.5. Nhóm Playground Lab, Memory, Models, Evals & Analytics
| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/playground/search-compare` | Admin | **Retrieval Lab (không gọi LLM):** Nhập `{query, simulate_role, collection_ids, bot_id, rag_config_override}` → trả 4 danh sách song song: `vector_only`, `fts_only`, `rrf_hybrid`, `after_rerank` + `latencies_ms`. |
| `POST` | `/api/v1/playground/ab-compare` | Admin | Chạy song song 2 cấu hình A vs B (khác Prompt Version hoặc Model Route) trên cùng câu hỏi. |
| `GET/PATCH` | `/api/v1/memory/me/persona` | User | User tự xem hoặc chỉnh sửa gu giao tiếp cá nhân. |
| `GET/DELETE` | `/api/v1/memory/me/facts` | User | User xem và xoá từng long-term fact AI đã lưu về mình. |
| `GET/PATCH` | `/api/v1/playground/memory/{user_id}` | Admin | Soi Tầng 1 (Redis), Tầng 2 (Persona), Tầng 3 (Facts) của tài khoản test. |
| `POST` | `/api/v1/playground/memory/{user_id}/extract-now` | Admin | Chạy ngay ARQ Memory Extractor bỏ qua Debounce để kiểm thử. |
| `GET/POST/PATCH` | `/api/v1/models/routes` | Admin | Quản lý danh sách model routes Cloud/Local (tự động che giấu `secret_env_key` value). |
| `POST` | `/api/v1/models/routes/{id}/health` | Admin | Ping kiểm tra kết nối & latency tới Gemini / Jina / vLLM / Ollama. |
| `CRUD` | `/api/v1/evals/datasets` & `/cases` | Admin | Quản lý bộ câu hỏi kiểm chuẩn vàng. |
| `POST/GET` | `/api/v1/evals/runs` & `/{run_id}` | Admin | Khởi chạy ARQ Eval Run & xem bảng điểm chi tiết từng case. |
| `GET` | `/api/v1/analytics/overview` | Admin | Tổng hợp token, chi phí `\$`, TTFT P50/P95, tỉ lệ 👍/👎 theo bot/model/ngày. |

---

## 4. Đặc Tả Chi Tiết SSE (Server-Sent Events)

### 4.1. Kênh 1 — Request-Scoped Chat Stream (`POST /api/v1/chat/stream`)

**Request Payload:**
```json
{
  "bot_id": "prototype-2",
  "conversation_id": "0194f...",
  "message": "So sánh COGS tháng 11 với kế hoạch giúp mình",
  "source_channel": "hub_playground",
  "attachments": [],
  "playground_options": {
    "include_trace": true,
    "simulate_role": "finance",
    "prompt_version_id": null,
    "model_route_override": null,
    "enable_rag": true,
    "enable_memory": true,
    "enable_web_search": false,
    "rag_config_override": {
      "min_rerank_score": 0.30,
      "rerank_top_n": 5
    }
  }
}
```

**Response Headers bắt buộc (chống proxy gộp gói):**
```http
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache, no-transform
Connection: keep-alive
X-Accel-Buffering: no
```

**Chuỗi Events chuẩn:**
1. `meta` *(phát ngay 0ms)*: `{"run_id", "conversation_id", "user_message_id", "assistant_message_id", "bot_id"}`
2. `status` *(phát mỗi khi chuyển tầng)*: `{"step": "rewriting|retrieving|reranking|tool_calling|web_searching|generating", "message": "..."}`
3. `bot_state` *(ngay khi `StreamMoodParser` bóc được `[MOOD:xxx]` ở đầu output)*: `{"bot_id": "prototype-2", "mood": "approve"}`
4. `tool_call` / `tool_result` *(nếu bot gọi internal tool)*: `{"tool_name": "get_cogs_summary", "status": "running|done"}`
5. `chunk` *(lặp liên tục)*: `{"delta": "chuỗi Markdown..."}`
6. `sources` *(trước `done`)*: `{"items": [{"id": 1, "type": "internal", "doc_id": "...", "title": "...", "dept": "finance", "page": 2, "section": "...", "score": 0.88, "snippet": "..."}]}`
7. `trace` *(chỉ khi `include_trace=true` & role Admin)*: Full X-Ray payload (`rewritten_query`, `intent`, `rrf_candidates`, `rerank_results`, `memory_snapshot`, `stage_latencies_ms`).
8. `done` *(kết thúc bình thường)*: `{"usage": {"input_tokens", "output_tokens", "cached_tokens", "cost_usd"}, "model", "provider", "cancelled": false}`
9. `error` *(nếu lỗi giữa chừng)*: `{"code": "ERR_AI_...", "message": "..."}`
10. `: keepalive\n\n` *(comment heartbeat mỗi 15 giây nếu tool/grounding chạy lâu)*.

### 4.2. Kênh 2 — Persistent Event Stream (`GET /api/v1/events/stream`)

Dùng cho Web Playground theo dõi tiến độ **ARQ Worker** (Ingestion tài liệu, Batch Eval, Memory Extractor):
- **Cơ chế đa worker (Fix triệt để lỗi RAM queue của `Medimate-RAG-Service`):**
  - ARQ Worker publish JSON lên Redis Pub/Sub channel `ai:events:user:{user_id}` và `ai:events:broadcast:admin`.
  - FastAPI endpoint subscribe Redis Pub/Sub (kèm heartbeat 15s) và đẩy SSE xuống browser.
- **Event types:**
  - `ingestion.progress`: `{"job_id", "document_id", "file_name", "stage", "progress", "message", "ocr_pages"}`
  - `ingestion.completed`: `{"job_id", "document_id", "parent_chunks", "child_chunks", "total_ms"}`
  - `ingestion.failed`: `{"job_id", "document_id", "error"}`
  - `eval.progress` / `eval.completed`: `{"run_id", "completed_cases", "total_cases", "pass_rate"}`
  - `memory.updated`: `{"user_id", "namespace", "facts_added", "persona_updated"}`

---

## 5. Đặc Tả WebSocket (`/ws/v1/live/{bot_id}`) & Core Socket.IO Bridge

### 5.1. Bridge Với `Picare_Core_Server` Socket.IO (Phase 5)

Không dựng server Socket.IO trùng lặp trong Python. Khi tác vụ nền hoàn tất (vd: báo cáo định kỳ CEO, phân tích tài liệu lớn xong khi user đã thoát màn hình), `core_ai` publish vào **Redis Event Bus dùng chung của Core**:
- Channel: `sse:ai_notifications` (và `user:{user_id}` theo đúng format của [sse_publisher.service.js](file:///Users/it_picare/it_develop/picare_repo/Picare_Core_Server/src/services/sse_publisher.service.js)).
- Payload: `{"event": "AI_TASK_COMPLETED", "targetUserIds": ["..."], "data": {"bot_id", "conversation_id", "title", "preview"}, "timestamp": "...", "source": "core_ai"}`.
- `Picare_Core_Server` tự chuyển tiếp qua Socket.IO (nếu user đang online) hoặc Push Notification (nếu app đang nền).

### 5.2. Native FastAPI WebSocket (`/ws/v1/live/{bot_id}` — Phase 6)

Dành riêng cho bài toán **2 chiều độ trễ thấp** mà SSE không làm được:
1. **Handshake an toàn:** Client mở WS → trong vòng 5 giây bắt buộc gửi frame đầu `{"type": "auth", "token": "<jwt>"}` (hoặc Cookie tự động từ Hub). Nếu không hợp lệ → đóng mã `4001`.
2. **Voice Live & Barge-in (Ngắt lời):**
   - Client gửi `{"type": "audio.chunk", "mime": "audio/pcm;rate=16000", "data": "<base64>"}` hoặc `{"type": "chat.interrupt"}`.
   - Khi nhận `chat.interrupt`, server lập tức hủy task Gemini Live / stream đang chạy và gửi `{"type": "turn.interrupted"}` trong < 20ms.
3. **Human-in-the-Loop Tool Approval:**
   - Khi bot đề xuất gọi 1 tool có tác động (vd: tạo nháp email/đề xuất thanh toán), server tạm dừng coroutine, phát `{"type": "tool.approval_required", "approval_id": "...", "tool_name": "...", "summary": "..."}`.
   - User bấm Duyệt / Từ chối trên UI → gửi `{"type": "tool.approval_decision", "approval_id": "...", "approved": true}` → server ghi `ai_tool_audit_logs` và tiếp tục luồng ngay lập tức.
