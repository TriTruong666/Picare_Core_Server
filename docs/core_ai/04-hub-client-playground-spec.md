# 04. Đặc Tả Tích Hợp Web Playground Trong `Picare_Hub_Client`

> **Đích tích hợp:** `/Users/it_picare/it_develop/picare_repo/Picare_Hub_Client`
> **Stack sẵn có được tái sử dụng 100%:** React 19.2 · Vite 7 · TypeScript 5.9 · Tailwind CSS v4 · React Router v7 · TanStack Query v5 · Jotai · Axios · `react-markdown` + `remark-gfm` · `chart.js` + `react-chartjs-2` · `@hugeicons/react` · `framer-motion` · `privateUiBuild` + Nginx `/_private_ui_auth`.

---

## 1. Kiến Trúc Tích Hợp Vào `Picare_Hub_Client` (Tôn Trọng Bảo Mật Private UI)

`Picare_Hub_Client` có cơ chế bảo vệ bundle giao diện nội bộ cực chặt (`privateUiBuild` trong [vite.config.ts](file:///Users/it_picare/it_develop/picare_repo/Picare_Hub_Client/vite.config.ts) kết hợp `auth_request /_private_ui_auth` trong [nginx.conf](file:///Users/it_picare/it_develop/picare_repo/Picare_Hub_Client/nginx.conf)). Vì vậy AI Playground **PHẢI** đi đúng 5 điểm nối sau:

### 1.1. Định Nghĩa Đường Dẫn (`src/config/paths.ts`)

Thêm nhánh `AI_PLAYGROUND` vào `PATHS.DASHBOARD`:

```ts
AI_PLAYGROUND: {
  ROOT: "/dashboard/ai-playground",
  CHAT: "/dashboard/ai-playground/chat",
  KNOWLEDGE: "/dashboard/ai-playground/knowledge",
  RETRIEVAL_LAB: "/dashboard/ai-playground/retrieval-lab",
  PROMPTS: "/dashboard/ai-playground/prompts",
  MEMORY: "/dashboard/ai-playground/memory",
  EVALS: "/dashboard/ai-playground/evals",
},
```

### 1.2. Chính Sách Quyền & Private UI Build (`src/config/dashboardAccess.ts`)

```ts
export const AI_PLAYGROUND_ROLES: UserRole[] = ["admin", "ceo"];
```
- Bổ sung vào `DASHBOARD_SCOPE_ROLES`:
  ```ts
  "ai-playground": AI_PLAYGROUND_ROLES,
  ```
- Bổ sung rule vào `DASHBOARD_ROUTE_POLICIES` (**đặt TRƯỚC** rule fallback `^/dashboard(?:/|$)`):
  ```ts
  { pattern: "^/dashboard/ai-playground(?:/|$)", scope: "ai-playground" },
  ```
- **Lưu ý bảo mật:** Vite sẽ tự gom toàn bộ chunk của AI Playground vào `/protected/...` và Nginx chỉ phát JS chunk đó cho session hợp lệ thuộc role `admin` hoặc `ceo`.

### 1.3. Sidebar Navigation & Lazy Routing

- **`src/config/routes.config.tsx`:** Thêm mục *"AI Playground"* vào `PRIVATE_ROUTES` (`roles: AI_PLAYGROUND_ROLES`, `showInSidebar: true`).
- **`src/routes/PrivateRoutes.tsx`:** Khai báo `lazy(() => import("@/pages/private/ai-playground/AIPlaygroundLayout"))` và các route con bọc trong `<AuthGuard allowedRoles={AI_PLAYGROUND_ROLES}>`.

### 1.4. Kết Nối API & Streaming SSE (`src/apis/ai.client.ts` + Proxy)

Do `Picare_Hub_Client` dùng **HTTP-only Cookie `token`** để xác thực, tuyệt đối dùng cùng origin qua proxy để tránh lỗi CORS/Cookie `SameSite`:

- **Biến môi trường `.env`:** `VITE_AI_API_URL=/ai-api` (dev proxy trong `vite.config.ts` đẩy `/ai-api/*` → `http://localhost:8020/*`).
- **Production `nginx.conf` (BẮT BUỘC chống buffer SSE):**
  ```nginx
  location ^~ /ai-api/ {
      proxy_pass http://core-ai-api:8020/;
      proxy_http_version 1.1;
      proxy_set_header Host $host;
      proxy_set_header Cookie $http_cookie;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
      proxy_set_header Connection "";
      proxy_buffering off;
      proxy_cache off;
      chunked_transfer_encoding on;
      proxy_read_timeout 300s;
      add_header X-Accel-Buffering "no" always;
  }

  # Dành cho Phase 6 WebSocket Live
  location ^~ /ai-ws/ {
      proxy_pass http://core-ai-api:8020/ws/;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_set_header Cookie $http_cookie;
      proxy_read_timeout 3600s;
  }
  ```
- **Client HTTP & SSE trong `src/apis/ai.client.ts`:**
  - `aiAxiosClient`: `axios.create({ baseURL: aiApiUrl, withCredentials: true })` cho toàn bộ REST CRUD (TanStack Query).
  - `streamAiChat(payload, handlers, signal)`: dùng `fetch()` native với `credentials: "include"`, đọc `response.body.getReader()` + `TextDecoder` + parser SSE chuẩn (`event:` + `data:`), hỗ trợ `AbortController` kết hợp gọi `POST /api/v1/chat/runs/{run_id}/cancel` khi user bấm nút **Dừng**.
  - `useAiEventStream()`: hook giữ kết nối `EventSource(`${aiApiUrl}/api/v1/events/stream`, { withCredentials: true })` (tự reconnect exponential backoff) để cập nhật realtime tiến độ Ingestion & Eval trên mọi tab.

---

## 2. Cấu Trúc Thư Mục Frontend Trong `Picare_Hub_Client`

```text
Picare_Hub_Client/src/
├── apis/
│   ├── ai.client.ts                  # Axios instance + Fetch SSE parser + Persistent EventSource
│   ├── ai_chat.service.ts            # Chat stream, conversations, cancel, feedback, trace
│   ├── ai_knowledge.service.ts       # Collections, upload, markdown, chunks, patch chunk, glossary
│   ├── ai_playground.service.ts      # Retrieval Lab search-compare, A/B compare, Memory, Models
│   └── ai_eval.service.ts            # Eval datasets, cases, runs, analytics
├── types/
│   └── ai.types.ts                   # Toàn bộ TypeScript types khớp 1-1 với Pydantic schemas
├── hooks/data/
│   ├── useAiChatStream.ts            # State máy streaming (status, mood, chunks, sources, trace, abort)
│   ├── useAiEventStream.ts           # SSE listener tiến độ Ingestion / Eval / Memory
│   └── useAiQueries.ts               # TanStack Query hooks + cache invalidation
└── pages/private/ai-playground/
    ├── AIPlaygroundLayout.tsx        # Shell phụ với 6 Tabs + Health Pill (PG/Redis/Gemini/Reranker)
    ├── chat/
    │   ├── ChatPlaygroundPage.tsx    # Split-screen: Conversation + Streaming Chat + X-Ray Drawer
    │   ├── BotSelectorBar.tsx        # Chọn Prototype-1..5 + Giả lập Role (Intern/HR/Finance/Sales/CEO)
    │   ├── MarkdownMessageView.tsx   # react-markdown + remark-gfm + bảng cuộn ngang + Source Chips + Mood Pill
    │   └── RagXRayDrawer.tsx         # Soi Query Rewrite, Latency Waterfall, RRF vs Rerank, Prompt Preview
    ├── knowledge/
    │   ├── KnowledgeStudioPage.tsx   # Collection sidebar + Document table + Upload modal + SSE progress bar
    │   ├── DocumentInspectorModal.tsx# Split view: Parsed Markdown vs Parent/Child Chunks + Inline Chunk Edit
    │   └── GlossaryManagerPanel.tsx  # CRUD từ điển viết tắt nội bộ Picare
    ├── retrieval-lab/
    │   └── RetrievalLabPage.tsx      # 4 cột so sánh: Vector | FTS | RRF Hybrid | After Rerank (0 LLM cost)
    ├── prompts/
    │   ├── PromptStudioPage.tsx      # Editor Prompt Draft/Published/Rollback + RAG param sliders
    │   └── ModelRouterPanel.tsx      # Quản lý routes Cloud/Local + Ping health + A/B Arena Split View
    ├── memory/
    │   └── MemoryInspectorPage.tsx   # Tra cứu user -> Tier 1 Redis | Tier 2 Persona JSON | Tier 3 Facts + Force Extract
    └── evals/
        ├── EvalDashboardPage.tsx     # Golden Q&A Datasets, Run Eval, Scorecards (Recall@5, Faithfulness)
        └── AnalyticsOverviewPanel.tsx# Chart.js: Token/Cost hằng ngày, TTFT P50/P95, Negative Feedback Queue
```

---

## 3. Thiết Kế Chi Tiết 6 Workspace Của Web Playground

### Workspace 1: Chat & Live RAG X-Ray (`/dashboard/ai-playground/chat`)
- **Bố cục 3 cột (responsive):**
  - *Cột trái (260px, thu gọn được):* Lịch sử hội thoại Playground, nút *New Chat*, bộ lọc theo `Prototype-1..5`.
  - *Cột giữa (Fluid):*
    - **Control Bar phía trên:** Dropdown chọn `Prototype-1..5`, Dropdown **Giả lập Role** (`Theo tài khoản thật` | `intern` | `hr` | `finance` | `sales` | `marketing_ecom` | `ceo` — có cảnh báo màu cam khi đang giả lập), công tắc `RAG`, `Memory`, `Web Search` (chỉ bật được cho P5), Override Model Route.
    - **Khung Chat Streaming:** Hiển thị status shimmer realtime (*"Đang viết lại câu hỏi..." → "Đang tra cứu tài liệu..."*), Badge **3D Mood** (`[approve]`, `[celebrate]`, `[alert]`...), Markdown chuẩn với bảng cuộn ngang mượt, **Source Chips** phân màu rõ ràng (`[Nội bộ]` màu xanh lam vs `[Web]` màu ngọc lục bảo — click mở thẳng đoạn trích & trang nguồn!), nút 👍/👎 + nút **Dừng** khi đang stream.
  - *Cột phải (420px, bật/tắt được — **RAG X-Ray Drawer**):*
    - **Latency Waterfall Bar:** Thanh ngang màu phân bổ `ms` từng bước (`Rewrite` | `Hybrid SQL` | `Rerank` | `TTFT` | `Generate`).
    - **Query Intelligence Card:** Câu gốc vs Câu đã viết lại (`rewritten_query`), `intent`, từ khóa FTS & thuật ngữ Glossary đã khớp.
    - **Retrieval Funnel:** Bảng so sánh Top-20 RRF vs Top-5 sau Rerank, tô màu xanh các chunk qua ngưỡng `min_rerank_score` và màu xám/đỏ các chunk bị loại (kèm điểm `cosine`, `fts`, `rrf`, `rerank`).
    - **Injected Context & Memory Tab:** Xem chính xác Parent Chunks + Persona + Facts đã đưa vào LLM và bản xem trước Prompt (có nút Copy để debug).

### Workspace 2: Knowledge Studio (`/dashboard/ai-playground/knowledge`)
- **Quản lý Collection & RBAC:** Tạo/sửa collection với badge trực quan cho `department`, `visibility`, `allowed_roles`, `residency_policy` (`Cloud Allowed` vs `Local Only 🔒`).
- **Upload & SSE Progress Stepper:** Kéo thả nhiều file PDF/DOCX/XLSX/MD/TXT, nhập `doc_code`, ngày hiệu lực, chọn `supersedes_document_id` nếu là bản cập nhật mới; thanh tiến độ realtime cập nhật từng pha (`Downloading → Parsing → OCR (X trang) → Chunking → Contextualizing → Embedding → Indexed`).
- **Document & Chunk Inspector:**
  - Click vào bất kỳ tài liệu nào → mở trình đối chiếu **2 khung**: Trái là **Bản Markdown sau Parse/OCR** (xác minh ngay xem bảng biểu / trang scan ký tay đã bóc sạch chưa), Phải là **Cây Parent → Child Chunks** hiển thị nổi bật phần `contextual_header` (màu tím nhạt) tách biệt với `raw_content`.
  - Hỗ trợ **Chỉnh sửa nóng 1 chunk lỗi** và bấm *Save & Re-embed* ngay trên UI.
- **Sub-tab Từ điển thuật ngữ (`Glossary`):** Thêm/sửa/xoá bảng viết tắt Picare (`PIC`, `PLCKTN`, `COGS`, `OMS/WMS/SFA`).

### Workspace 3: Retrieval Lab (`/dashboard/ai-playground/retrieval-lab`)
- Màn hình chuyên dụng để **trị dứt điểm lỗi RAG mà không tốn 1 xu tiền LLM**.
- Nhập câu hỏi (thử cả câu có dấu, không dấu, mã số văn bản), chọn **Role giả lập**, chỉnh nhanh sliders (`rrf_weight_vector`, `rrf_weight_fts`, `min_rerank_score`, `rerank_top_n`) → bấm **Test Retrieval**.
- Hiển thị **4 cột so sánh song song**:
  1. `Vector Search (pgvector)` — kèm `cosine_sim`
  2. `Keyword FTS + Trigram` — kèm `fts_score`
  3. `RRF Fusion (Top-20)` — kèm thứ hạng tăng/giảm
  4. `After Reranker (Final)` — kèm điểm Cross-Encoder + đường cắt `min_rerank_score` màu đỏ.

### Workspace 4: Prompt Studio & Model A/B Arena (`/dashboard/ai-playground/prompts`)
- **Versioned Prompt Editor:** Chọn `Prototype-1..5`, xem lịch sử phiên bản (`v1`, `v2`, `v3`), tạo Draft từ bản đang chạy, sửa `system_prompt`, `formatting_contract` và JSON/Sliders `rag_config`, xem **Diff** giữa Draft và Published, bấm **Publish** hoặc **Rollback**.
- **A/B Split Arena:** Chia 2 khung trái/phải chạy đồng thời 1 câu hỏi trên 2 cấu hình (vd: `Prompt v1` vs `Prompt v2` hoặc `Gemini 2.5 Flash` vs `Gemini 2.5 Pro`), so sánh trực tiếp câu trả lời, TTFT, số token và chi phí `\$`.
- **Model Routes Panel:** Quản lý danh sách model Cloud/Local + nút **Ping Health Check**.

### Workspace 5: Shared Memory Brain Inspector (`/dashboard/ai-playground/memory`)
- Ô tìm kiếm `user_id` (mặc định là tài khoản đang đăng nhập).
- Hiển thị 3 thẻ trực quan:
  - **Tier 1 (Redis Working Memory):** Tin nhắn đang đệm + TTL còn lại.
  - **Tier 2 (Persona JSONB):** Giao diện form/JSON cho phép xem & sửa gu giao tiếp, kèm đồng hồ đếm token (`185 / 300 tokens`).
  - **Tier 3 (Semantic Facts):** Bảng sự kiện dài hạn lọc theo `standard` / `ceo_private`, ô test nhập câu hỏi để xem top-5 facts nào sẽ được kéo lên, nút **Force Extract Now** để kiểm tra pipeline trích xuất ngay lập tức.

### Workspace 6: Golden Eval & Analytics (`/dashboard/ai-playground/evals`)
- **Golden Eval Runner:** Quản lý bộ test case (có thể tạo 1 test case mới ngay từ 1 câu hỏi bị 👎 trong Chat!), bấm **Run Dataset** → theo dõi tiến độ qua SSE → xem bảng kết quả màu xanh/đỏ cho từng case (`Recall@5`, `MRR`, `Faithfulness`, `Relevance`, `RBAC Check`, lý do của LLM-as-a-Judge).
- **Telemetry & Feedback Queue:** Biểu đồ `chart.js` chi phí `\$`/ngày theo từng `Prototype`, đường cong `TTFT P50 / P95`, và danh sách tin nhắn bị nhân viên bấm 👎 từ Mobile App kèm nút *Mở X-Ray* để sửa RAG tận gốc.

---

## 4. Mapping Tích Hợp Theo Từng Phase (Làm Cuốn Chiếu, Test Được Ngay)

| Phase Backend | Phần UI được dựng đồng bộ trong `Picare_Hub_Client` |
| :--- | :--- |
| **Phase 1** | Wiring `paths.ts`, `dashboardAccess.ts`, `PrivateRoutes.tsx`, `ai.client.ts`, Vite/Nginx proxy + **Workspace 1 (Chat Streaming + Basic X-Ray)** + **Workspace 4 (Prompt Editor cơ bản)**. |
| **Phase 2** | `useAiEventStream` (Persistent SSE) + **Workspace 2 (Knowledge Studio + Upload Stepper + Document/Chunk Inspector + Glossary)**. |
| **Phase 3** | **Workspace 3 (Retrieval Lab 4 cột)** + nâng cấp **Full RAG X-Ray Drawer** trong Workspace 1. |
| **Phase 4** | **Workspace 5 (Memory Brain Inspector)** + hiển thị chip `[Internal]` / `[Web]` cho CEO `Prototype-5` trong Workspace 1. |
| **Phase 5** | **Workspace 6 (Golden Eval Runner + Analytics Charts + Negative Feedback Queue)** + **A/B Split Arena** trong Workspace 4. |
| **Phase 6** | Panel điều khiển Local GPU Route (`local_only`) + WebSocket Live Voice & Tool Approval Tester trong Workspace 1. |
