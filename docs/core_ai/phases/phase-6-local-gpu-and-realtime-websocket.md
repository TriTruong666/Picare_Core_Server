# Phase 6: Local GPU Hybrid Routing (`vLLM`/`Ollama`) & Realtime WebSocket (`/ws/v1/live`)

> **Mục tiêu Phase 6 (Mở rộng hạ tầng tương lai):** Khi công ty đầu tư máy chủ GPU nội bộ, cắm **Local LLM + Local Embedding + Local Reranker** thẳng vào `ModelRouter` mà **không sửa 1 dòng code Mobile App hay Hub Playground**; thực thi chế độ **Air-Gap `local_only`** cho dữ liệu siêu nhạy cảm (Tài chính/HR/Hợp đồng); và mở kênh **WebSocket 2 chiều** cho Voice Chat realtime (barge-in) và luồng Agent xin phê duyệt trực tiếp (Human-in-the-Loop).
>
> - **Điều kiện tiên quyết:** Phase 5 đã ổn định ở Production + Có GPU nội bộ (tối thiểu 1× RTX 4090 / A100 / L40S 24–48GB VRAM, hoặc Apple Silicon Ultra RAM ≥ 64GB).

---

## Phân Rã Chi Tiết Từng Sub-Phase

### Phase 6.1 — Triển Khai Local Model Serving (`vLLM` Production / `Ollama` Dev)
- **LLM Serving (`docker-compose.gpu.yml`):**
  - **Production:** Chạy `vllm/vllm-openai:latest` với model tiếng Việt mạnh nhất phù hợp VRAM (vd: `Qwen/Qwen2.5-32B-Instruct-AWQ` hoặc dòng `Qwen3` / `DeepSeek` lượng tử hoá FP8/AWQ), bật `--enable-prefix-caching` (tương đương Context Caching trên local!), `--enable-auto-tool-choice`.
  - **Dev / Mac:** Chạy `Ollama` tương thích OpenAI API (`/v1/chat/completions`).
- **Kết nối vào `ModelRouter`:**
  - Cập nhật bản ghi `ai_model_routes` (`provider='vllm'`, `base_url='http://vllm-server:8000/v1'`, `residency_policy='local_only'`, `is_active=true`) trực tiếp trên **Hub Playground → Model Routes Panel** và bấm **Ping Health**.
  - Kiểm chứng `OpenAiCompatProvider` stream Markdown + `[MOOD:...]` + tool calling mượt ngang ngửa `GeminiProvider`.

### Phase 6.2 — Local Multilingual Embedding (`BAAI/bge-m3`) & Reranker (`BAAI/bge-reranker-v2-m3`)
- **Dựng microservice mỏng `services/core_ai_local_models/` (hoặc container TEI — Text Embeddings Inference của HuggingFace):**
  - Chạy `BAAI/bge-m3` (`1024-dim`, hỗ trợ ngữ cảnh lên tới 8,192 tokens, tiếng Việt xuất sắc).
  - Chạy `BAAI/bge-reranker-v2-m3` (Cross-Encoder đa ngôn ngữ SOTA cho tiếng Việt, thay thế API Jina/Cohere với độ trễ ~30–60ms trên GPU, chi phí `\$0`).
- **Chiến lược Zero-Downtime Embedding Space Migration (Không làm gián đoạn hệ thống đang chạy):**
  1. Thêm cột `embedding_local HALFVEC(1024)` + HNSW index riêng trên `kb_chunks` & `user_memory_facts` qua Alembic migration.
  2. Chạy ARQ Backfill Worker tạo vector `bge-m3` cho toàn bộ chunks hiện hữu (hoặc riêng các collection `local_only`).
  3. Dùng **Retrieval Lab** + **Golden Eval Dataset** so sánh `Recall@5` giữa `gemini-embedding-001` vs `bge-m3` và `Jina v2` vs `bge-reranker-v2-m3`.
  4. Chuyển cấu hình route sang Local khi điểm benchmark đạt yêu cầu.

### Phase 6.3 — Thực Thi Cứng Air-Gap Residency Policy (`local_only` Cho Finance & HR)
- **Định tuyến lai (Hybrid Cloud + Local):**
  - Collection `finance-internal`, `hr-payroll`, `contracts-confidential` gắn `residency_policy = 'local_only'`.
  - Khi Ingestion: Parse nội bộ + OCR bằng `http://core-ocr:8010` + Contextualizer bằng Local `vLLM` + Embed bằng Local `bge-m3` → **0 byte rời khỏi mạng công ty**.
  - Khi Inference: Nếu bất kỳ chunk nào được chọn (hoặc chính `bot_id` được cấu hình `local_only`) mang cờ `local_only` → `ModelRouter` bắt buộc định tuyến qua Local `vLLM` + Local `bge-reranker-v2-m3`, **khóa cứng mọi fallback sang Cloud** (nếu Local GPU down → trả lỗi `ERR_AI_PROVIDER_UNAVAILABLE`, tuyệt đối không âm thầm đẩy dữ liệu mật lên Google Cloud!).
  - Giữ Cloud Gemini cho `Prototype-5` (CEO Web Search Grounding) khi cần tìm dữ liệu Internet thời gian thực.
- **Network Egress Audit Test:** Chạy test giả lập cắt internet khỏi container worker/inference chế độ `local_only` → chứng minh toàn bộ luồng upload, OCR, chunk, embed, search, rerank, chat vẫn chạy thành công 100%.

### Phase 6.4 — Native WebSocket Gateway (`/ws/v1/live/{bot_id}`) Cho Voice Live & Barge-In
- **Tạo `app/api/ws/live.py` & `app/services/live_session.py`:**
  - Xác thực an toàn qua first-frame JWT `{"type": "auth", "token": "..."}` (timeout 5s) hoặc Cookie Hub.
  - Quản lý vòng đời kết nối song công (full-duplex):
    - Task đọc socket nhận `audio.chunk` (PCM16 16kHz), `chat.send`, `chat.interrupt`, `tool.approval_decision`.
    - Task ghi socket đẩy `status`, `bot_state`, `text.delta`, `audio.delta`, `sources`, `turn.complete`.
  - **Voice Live Pipeline:**
    - Chế độ Cloud: Bridge trực tiếp sang **Gemini Live API** (WebSocket song công siêu thấp độ trễ) kèm RAG tool hook.
    - Chế độ Local: Faster-Whisper (STT) → Local `vLLM` streaming → Piper/XTTS Vietnamese (TTS).
  - **Instant Barge-In (Ngắt lời tự nhiên):** Khi client phát hiện user nói đè lên trợ lý 3D → gửi `{"type": "chat.interrupt"}` → server hủy tức thì generator hiện tại trong `< 20ms` và trả `{"type": "turn.interrupted"}`.

### Phase 6.5 — Human-in-the-Loop Tool Approvals (Agent Hành Động An Toàn)
- Mở rộng `ToolExecutor` hỗ trợ các tool có ghi dữ liệu (`is_read_only = False`, vd: *Tạo nháp phiếu đề xuất thanh toán*, *Gửi tóm tắt cuộc họp qua email nội bộ*):
  1. Thay vì tự ý thực thi, `ToolExecutor` tạo bản ghi `ai_tool_audit_logs` trạng thái `pending_approval` và chờ trên `asyncio.Event` (hoặc Redis Pub/Sub).
  2. Gửi frame `tool.approval_required` (kèm bản xem trước chính xác hành động và tham số) qua WebSocket tới UI Mobile / Hub Playground.
  3. Chỉ khi user bấm **Xác nhận** (trong timeout 120s), tool mới thực thi qua API của Core/Office kèm `approved_by = user_id`; nếu user từ chối hoặc hết hạn → hủy an toàn và thông báo lại cho LLM.

---

## Tiêu Chí Nghiệm Thu Cứng (Phase 6 Exit Criteria)

- [ ] **Zero-Code-Change Switch:** Chuyển `Prototype-2` (Finance) từ Gemini Cloud sang Local `vLLM` + `bge-reranker-v2-m3` hoàn toàn trên màn hình Hub Playground; app Mobile không sửa 1 dòng code nào vẫn chạy mượt 60fps.
- [ ] **Air-Gap Compliance Test:** Bật `local_only` cho collection Finance, ngắt egress internet của đường inference → truy xuất và trả lời vẫn thành công 100%, kiểm tra log proxy chứng minh **0 outbound request** ra internet.
- [ ] **Golden Eval Comparison:** Chạy lại đúng bộ Golden Eval Dataset 50 cases trên Local Stack, đối chiếu trực tiếp `Recall@5`, `Faithfulness`, `TTFT` với bản Cloud trên Eval Dashboard.
- [ ] **WebSocket Barge-In & Tool Approval:** Ngắt lời phản hồi `< 50ms`; hành động Agent có tác động bắt buộc dừng chờ người dùng phê duyệt và ghi vết 100% vào `ai_tool_audit_logs`.
