#!/usr/bin/env python3
"""Production Performance, Concurrency & Chaos Stress Benchmark for Picare Core AI.

Runs locally against real PostgreSQL (AI + WMS + OMS + SFA + Office) & Redis without
deploying anything. Measures:
  1. Escalating SSE concurrency waves (50 -> 100 -> 200 CCU) with live DB pool & event-loop lag sampling
  2. Concurrent CPU-heavy PDF/DOCX/XLSX export during active SSE streams
  3. 5-scenario Chaos Injection Suite (429 storm, mid-stream TCP reset, chunk stall, WMS outage, bulkhead)
  4. Optional live Gemini Canary (--with-live-canary) with 15 simultaneous real upstream calls

Usage:
  uv run python scripts/load_test_production.py
  uv run python scripts/load_test_production.py --with-live-canary
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select, text

from app.core.auth import Principal, department_groups_for_role
from app.core.config import Settings
from app.core.database import build_async_engine, build_session_factory
from app.core.external_dbs import ExternalDbRegistry, ExternalDbUnavailableError
from app.core.redis import build_redis_client
from app.core.tool_cache import get_tool_swr_cache
from app.models.audit import AiToolAuditLog, AiUsageDaily
from app.models.bot import AiModelRoute
from app.models.chat import ChatConversation, ChatMessage, ChatTrace
from app.schemas.chat import ChatStreamRequest, PlaygroundStreamOptions
from app.services.export_builder import build_docx_bytes, build_pdf_bytes, build_xlsx_bytes
from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderRetryableError,
)
from app.services.llm.decision_router import TurnDecisionResult
from app.services.llm.router import ModelRouter, clear_provider_pool
from app.services.orchestrator import ChatOrchestrator

# Default local Docker host-exposed read-only DB URLs (only used locally for benchmark)
_DEFAULT_LOCAL_EXT_URLS = {
    "OMS_DATABASE_URL": "postgresql+asyncpg://picare_dev:M%40tkhau123@127.0.0.1:5437/picare_oms_db_local",
    "SFA_DATABASE_URL": "postgresql+asyncpg://picare_dev:M%40tkhau123@127.0.0.1:5434/picare_saleforce_db_local",
    "WMS_DATABASE_URL": "postgresql+asyncpg://picare_dev:M%40tkhau123@127.0.0.1:5439/picare_wms_db_local",
    "OFFICE_DATABASE_URL": "postgresql+asyncpg://picare_dev:M%40tkhau123@127.0.0.1:5433/picare_office_db_local",
    "CORE_DATABASE_URL": "postgresql+asyncpg://picare_dev:M%40tkhau123@127.0.0.1:5432/picare_core_db_local",
}


class _FakeRequest:
    async def is_disconnected(self) -> bool:
        return False


def _build_local_settings(max_sse: int = 250) -> Settings:
    base = Settings()
    overrides: dict[str, Any] = {
        "ENVIRONMENT": "dev",
        "AUTH_PROVIDER": "mock",
        "STORAGE_PROVIDER": "local",
        "SSE_MAX_CONCURRENT_STREAMS": max_sse,
        "SSE_QUEUE_WAIT_TIMEOUT_SECONDS": 25.0,
        "SSE_HEARTBEAT_INTERVAL_SECONDS": 3.0,
    }
    for attr, default_url in _DEFAULT_LOCAL_EXT_URLS.items():
        current = (getattr(base, attr, "") or "").strip()
        if current:
            overrides[attr] = current.replace("host.docker.internal", "127.0.0.1")
        else:
            overrides[attr] = default_url
    return base.model_copy(update=overrides)


class _SimulatedLlmProvider(BaseLlmProvider):
    """Deterministic zero-cost LLM stream simulating realistic TTFT + multi-chunk streaming."""

    def __init__(
        self,
        *,
        ttft_s: float = 0.6,
        chunk_count: int = 8,
        chunk_gap_s: float = 0.15,
        mode: str = "ok",  # "ok" | "429" | "midstream_drop" | "stall"
    ) -> None:
        self._ttft_s = ttft_s
        self._chunk_count = chunk_count
        self._chunk_gap_s = chunk_gap_s
        self._mode = mode

    async def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        if self._mode == "429":
            await asyncio.sleep(0.02)
            raise ProviderRetryableError(
                f"429 RESOURCE_EXHAUSTED on {config.model_name}",
                status_code=429,
                is_quota_exhausted=True,
            )

        await asyncio.sleep(self._ttft_s)

        if self._mode == "stall":
            raise ProviderRetryableError(
                f"Gemini stream quá thời gian chờ ({config.chunk_idle_timeout_seconds}s).",
                status_code=408,
                is_quota_exhausted=False,
            )

        is_continuation = any(
            m.role == "user" and "Kết nối vừa bị ngắt giữa chừng" in m.content
            for m in messages
        )
        if is_continuation:
            yield LlmStreamChunk(delta=" phần phân tích bổ sung đã được hoàn thiện đầy đủ và chính xác.")
            yield LlmStreamChunk(
                usage=LlmUsage(input_tokens=450, output_tokens=90),
                finish_reason="STOP",
            )
            return

        if self._mode == "midstream_drop":
            yield LlmStreamChunk(delta="[MOOD:focused]Báo cáo tổng hợp tồn kho WMS & kênh bán cho thấy")
            await asyncio.sleep(0.05)
            raise ProviderRetryableError(
                "Kết nối tới Gemini tạm gián đoạn: Connection reset by peer",
                status_code=503,
                is_quota_exhausted=False,
            )

        yield LlmStreamChunk(delta="[MOOD:happy]")
        for i in range(self._chunk_count):
            await asyncio.sleep(self._chunk_gap_s)
            yield LlmStreamChunk(delta=f"Mục phân tích #{i + 1}: dữ liệu ổn định. ")
        yield LlmStreamChunk(
            usage=LlmUsage(input_tokens=620, output_tokens=140, cached_tokens=120),
            finish_reason="STOP",
        )

    async def health_check(self, model_name: str) -> HealthCheckResult:
        return HealthCheckResult(ok=True, latency_ms=1, model_name=model_name, provider="sim")


@dataclass
class StreamResult:
    ok: bool
    ttft_ms: int
    total_ms: int
    text_len: int
    had_error_event: bool = False
    error_code: str | None = None
    had_queued_status: bool = False
    had_fallback_status: bool = False
    tool_cache_hits: int = 0
    tool_misses: int = 0
    exception_str: str | None = None


def _parse_sse_frame(raw: str) -> tuple[str, dict[str, Any]]:
    ev = "message"
    data_str = ""
    for line in raw.splitlines():
        if line.startswith(":"):
            return "keepalive", {}
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data_str = line[5:].strip()
    if not data_str:
        return ev, {}
    try:
        return ev, json.loads(data_str)
    except Exception:
        return ev, {}


async def _run_one_sse_turn(
    orchestrator: ChatOrchestrator,
    *,
    user_id: str,
    role: str,
    bot_id: str,
    message: str,
    include_trace: bool = False,
) -> StreamResult:
    t0 = time.perf_counter()
    ttft_ms: int | None = None
    text_chunks: list[str] = []
    had_done = False
    had_error = False
    err_code: str | None = None
    had_queued = False
    had_fallback = False
    cache_hits = 0
    misses = 0

    canonical = role if role in {"ceo", "admin", "finance", "hr", "sales", "marketing_ecom", "operations", "intern"} else "sales"
    principal = Principal(
        user_id=user_id,
        name=f"LoadUser {user_id}",
        raw_role=canonical,
        canonical_role=canonical,  # type: ignore[arg-type]
        dept_groups=department_groups_for_role(canonical),  # type: ignore[arg-type]
        auth_method="mock",
    )
    payload = ChatStreamRequest(
        bot_id=bot_id,
        message=message,
        source_channel="mobile",
        playground_options=PlaygroundStreamOptions(
            include_trace=include_trace,
            enable_web_search=False,
            deep_thinking="off",
        ),
    )
    try:
        stream = await orchestrator.prepare_and_stream(
            request=_FakeRequest(),  # type: ignore[arg-type]
            payload=payload,
            principal=principal,
        )
        async for raw_frame in stream:
            ev, data = _parse_sse_frame(raw_frame)
            if ev == "chunk":
                delta = str(data.get("delta") or "")
                if delta:
                    if ttft_ms is None:
                        ttft_ms = int((time.perf_counter() - t0) * 1000)
                    text_chunks.append(delta)
            elif ev == "status":
                step = str(data.get("step") or "")
                if step == "queued":
                    had_queued = True
                elif step == "fallback":
                    had_fallback = True
            elif ev == "trace":
                tools = (data.get("web_grounding_meta") or {}).get("db_tools_used") or []
                for t in tools:
                    cs = t.get("cache_status", "")
                    if cs in {"hit_fresh", "hit_singleflight", "hit_stale_fallback"}:
                        cache_hits += 1
                    elif cs == "miss":
                        misses += 1
            elif ev == "error":
                had_error = True
                err_code = str(data.get("code") or "ERR")
            elif ev == "done":
                had_done = True

        total_ms = int((time.perf_counter() - t0) * 1000)
        full_text = "".join(text_chunks).strip()
        return StreamResult(
            ok=had_done and not had_error and len(full_text) > 0,
            ttft_ms=ttft_ms if ttft_ms is not None else total_ms,
            total_ms=total_ms,
            text_len=len(full_text),
            had_error_event=had_error,
            error_code=err_code,
            had_queued_status=had_queued,
            had_fallback_status=had_fallback,
            tool_cache_hits=cache_hits,
            tool_misses=misses,
        )
    except Exception as exc:  # noqa: BLE001
        total_ms = int((time.perf_counter() - t0) * 1000)
        return StreamResult(
            ok=False,
            ttft_ms=total_ms,
            total_ms=total_ms,
            text_len=0,
            had_error_event=True,
            exception_str=f"{type(exc).__name__}: {exc}",
        )


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


@dataclass
class WaveMetrics:
    concurrency: int
    wall_ms: int
    ok_count: int
    error_count: int
    p50_ttft_ms: int
    p95_ttft_ms: int
    p99_ttft_ms: int
    p95_total_ms: int
    peak_ai_db_checked_out: int
    peak_ext_db_checked_out: dict[str, int] = field(default_factory=dict)
    max_event_loop_lag_ms: float = 0.0
    export_tasks_ok: int = 0
    sample_errors: list[str] = field(default_factory=list)


async def _run_load_wave(
    *,
    concurrency: int,
    settings: Settings,
    engine: Any,
    session_factory: Any,
    redis: Any,
    external_dbs: ExternalDbRegistry,
    with_concurrent_exports: bool = False,
) -> WaveMetrics:
    workload_prompts = [
        ("prototype-4", "sales", "Kiểm tra tồn kho WMS và lô cận date FEFO giúp mình"),
        ("prototype-1", "operations", "Đối chiếu tồn kho WMS với tốc độ bán OMS và SFA 30 ngày"),
        ("prototype-2", "finance", "Xem tổng hợp doanh thu và ngân sách Office giúp mình"),
        ("prototype-4", "sales", "Báo cáo doanh thu SFA tháng này thế nào"),
        ("prototype-3", "hr", "Hôm nay chạy deadline mệt quá muốn tâm sự chút"),
        ("prototype-1", "sales", "Xin chào, giới thiệu về bạn giúp mình"),
    ]

    peak_ai_db = 0
    peak_ext: dict[str, int] = Counter()
    max_lag_ms = 0.0
    stop_monitor = asyncio.Event()

    async def _monitor() -> None:
        nonlocal peak_ai_db, max_lag_ms
        while not stop_monitor.is_set():
            t_sleep = time.perf_counter()
            await asyncio.sleep(0.05)
            lag = max(0.0, (time.perf_counter() - t_sleep - 0.05) * 1000.0)
            if lag > max_lag_ms:
                max_lag_ms = lag
            ai_out = int(getattr(engine.pool, "checkedout", lambda: 0)())
            if ai_out > peak_ai_db:
                peak_ai_db = ai_out
            for db_name, st in external_dbs.pool_stats().items():
                if st["checked_out"] > peak_ext[db_name]:
                    peak_ext[db_name] = st["checked_out"]

    async def _export_worker() -> int:
        sample_card = {
            "title": "Báo cáo hiệu năng Picare AI",
            "subtitle": "Kiểm thử xuất tài liệu song song",
            "filename_base": "picare_perf_test",
            "sheets": [
                {
                    "name": "KPI",
                    "columns": ["Chỉ số", "Giá trị"],
                    "rows": [["Doanh thu", 12_500_000_000], ["Tồn khả dụng", 315_000]],
                }
            ],
        }
        md = "# Báo cáo kiểm thử\n\n| Kênh | Doanh thu |\n|---|---|\n| OMS | 4.2 tỷ |\n| SFA | 8.3 tỷ |\n"
        ok = 0
        for _ in range(3):
            pdf = await asyncio.to_thread(build_pdf_bytes, card=sample_card, assistant_content=md)
            docx = await asyncio.to_thread(build_docx_bytes, card=sample_card, assistant_content=md)
            xlsx = await asyncio.to_thread(build_xlsx_bytes, sample_card["sheets"], card=sample_card)
            if len(pdf) > 200 and len(docx) > 200 and len(xlsx) > 200:
                ok += 3
        return ok

    sim_provider = _SimulatedLlmProvider(ttft_s=0.45, chunk_count=6, chunk_gap_s=0.12, mode="ok")
    mon_task = asyncio.create_task(_monitor())
    t_wave = time.perf_counter()

    async def _fake_decide(self: Any, **_kwargs: Any) -> TurnDecisionResult:
        return TurnDecisionResult(used_decision_api=False)

    with (
        patch.object(ModelRouter, "build_provider", return_value=sim_provider),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        tasks = []
        for idx in range(concurrency):
            bot_id, role, prompt = workload_prompts[idx % len(workload_prompts)]
            orch = ChatOrchestrator(
                settings=settings,
                session_factory=session_factory,
                redis=redis,
                external_dbs=external_dbs,
            )
            tasks.append(
                _run_one_sse_turn(
                    orch,
                    user_id=f"loadtest-w{concurrency}-u{idx}",
                    role=role,
                    bot_id=bot_id,
                    message=prompt,
                )
            )
        export_task = asyncio.create_task(_export_worker()) if with_concurrent_exports else None
        results: list[StreamResult] = await asyncio.gather(*tasks)
        exports_ok = await export_task if export_task is not None else 0

    wall_ms = int((time.perf_counter() - t_wave) * 1000)
    stop_monitor.set()
    await mon_task

    ok_res = [r for r in results if r.ok]
    err_res = [r for r in results if not r.ok]
    ttfts = [r.ttft_ms for r in ok_res]
    totals = [r.total_ms for r in ok_res]

    return WaveMetrics(
        concurrency=concurrency,
        wall_ms=wall_ms,
        ok_count=len(ok_res),
        error_count=len(err_res),
        p50_ttft_ms=_pct(ttfts, 50),
        p95_ttft_ms=_pct(ttfts, 95),
        p99_ttft_ms=_pct(ttfts, 99),
        p95_total_ms=_pct(totals, 95),
        peak_ai_db_checked_out=peak_ai_db,
        peak_ext_db_checked_out=dict(peak_ext),
        max_event_loop_lag_ms=round(max_lag_ms, 1),
        export_tasks_ok=exports_ok,
        sample_errors=[
            r.exception_str or r.error_code or "unknown" for r in err_res[:5]
        ],
    )


async def _run_chaos_suite(
    *,
    settings: Settings,
    session_factory: Any,
    redis: Any,
    external_dbs: ExternalDbRegistry,
) -> list[dict[str, Any]]:
    report: list[dict[str, Any]] = []

    async def _fake_decide(self: Any, **_kwargs: Any) -> TurnDecisionResult:
        return TurnDecisionResult(used_decision_api=False)

    # Identify primary default route name so we fail ONLY primary and let backups recover
    async with session_factory() as db:
        routes = (
            await db.execute(
                select(AiModelRoute).where(
                    AiModelRoute.capability == "chat",
                    AiModelRoute.is_active.is_(True),
                )
            )
        ).scalars().all()
        primary_names = {r.name for r in routes if r.model_name == "gemini-3.8-flash"} or {
            routes[0].name
        }

    # Chaos A: 100% 429 Quota Storm on Primary across 30 concurrent users
    p_429 = _SimulatedLlmProvider(mode="429")
    p_ok = _SimulatedLlmProvider(ttft_s=0.1, chunk_count=4, chunk_gap_s=0.05, mode="ok")

    def _build_chaos_429(self: Any, route: AiModelRoute) -> BaseLlmProvider:
        return p_429 if route.name in primary_names else p_ok

    with (
        patch.object(ModelRouter, "build_provider", _build_chaos_429),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        res_a = await asyncio.gather(
            *(
                _run_one_sse_turn(
                    ChatOrchestrator(
                        settings=settings,
                        session_factory=session_factory,
                        redis=redis,
                        external_dbs=external_dbs,
                    ),
                    user_id=f"loadtest-chaos-429-{i}",
                    role="sales",
                    bot_id="prototype-1",
                    message="Xin chào, giới thiệu nhanh về bạn nhé",
                )
                for i in range(30)
            )
        )
    report.append(
        {
            "scenario": "Chaos A · 429 Quota Storm on Primary (30 CCU)",
            "ok": sum(1 for r in res_a if r.ok),
            "total": len(res_a),
            "visible_errors": sum(1 for r in res_a if r.had_error_event),
            "fallback_triggered": sum(1 for r in res_a if r.had_fallback_status),
        }
    )

    # Clear cooldown keys set during Chaos A before running Chaos B
    for pname in primary_names:
        await redis.delete(f"ai:llm:cooldown:{pname}")

    # Chaos B: Mid-Stream TCP Reset after partial output (20 CCU)
    p_drop = _SimulatedLlmProvider(ttft_s=0.08, mode="midstream_drop")

    def _build_chaos_drop(self: Any, route: AiModelRoute) -> BaseLlmProvider:
        return p_drop if route.name in primary_names else p_ok

    with (
        patch.object(ModelRouter, "build_provider", _build_chaos_drop),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        res_b = await asyncio.gather(
            *(
                _run_one_sse_turn(
                    ChatOrchestrator(
                        settings=settings,
                        session_factory=session_factory,
                        redis=redis,
                        external_dbs=external_dbs,
                    ),
                    user_id=f"loadtest-chaos-drop-{i}",
                    role="sales",
                    bot_id="prototype-1",
                    message="Xin chào, hôm nay thế nào",
                )
                for i in range(20)
            )
        )
    report.append(
        {
            "scenario": "Chaos B · Mid-Stream TCP Reset Auto-Continue (20 CCU)",
            "ok": sum(1 for r in res_b if r.ok),
            "total": len(res_b),
            "visible_errors": sum(1 for r in res_b if r.had_error_event),
        }
    )

    # Chaos C: Mid-Stream Chunk Idle Timeout / Stall (20 CCU)
    p_stall = _SimulatedLlmProvider(ttft_s=0.05, mode="stall")

    def _build_chaos_stall(self: Any, route: AiModelRoute) -> BaseLlmProvider:
        return p_stall if route.name in primary_names else p_ok

    with (
        patch.object(ModelRouter, "build_provider", _build_chaos_stall),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        res_c = await asyncio.gather(
            *(
                _run_one_sse_turn(
                    ChatOrchestrator(
                        settings=settings,
                        session_factory=session_factory,
                        redis=redis,
                        external_dbs=external_dbs,
                    ),
                    user_id=f"loadtest-chaos-stall-{i}",
                    role="sales",
                    bot_id="prototype-1",
                    message="Xin chào bạn nhé",
                )
                for i in range(20)
            )
        )
    report.append(
        {
            "scenario": "Chaos C · Chunk Idle Timeout Failover (20 CCU)",
            "ok": sum(1 for r in res_c if r.ok),
            "total": len(res_c),
            "visible_errors": sum(1 for r in res_c if r.had_error_event),
        }
    )

    # Chaos D: WMS DB Outage after Warm Cache (25 CCU -> Stale-While-Revalidate serves 100%)
    # Step 1: Warm the WMS SWR cache cleanly
    with (
        patch.object(ModelRouter, "build_provider", return_value=p_ok),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        await _run_one_sse_turn(
            ChatOrchestrator(
                settings=settings,
                session_factory=session_factory,
                redis=redis,
                external_dbs=external_dbs,
            ),
            user_id="loadtest-chaos-wms-warm",
            role="ceo",
            bot_id="prototype-4",
            message="Kiểm tra tồn kho WMS và lô cận date FEFO",
        )

    # Step 2: Age cached entries past fresh_ttl (45s) while within stale_ttl (600s), then break WMS+OMS DB
    swr_keys = await redis.keys("ai:tool_swr:wms_warehouse_stock:*")
    for k in swr_keys:
        raw = await redis.get(k)
        if raw:
            obj = json.loads(raw)
            obj["cached_at"] = time.time() - 120
            await redis.set(k, json.dumps(obj, ensure_ascii=False), ex=480)
    get_tool_swr_cache().clear_memory()

    orig_query_rows = external_dbs.query_rows

    async def _broken_wms_query(source: Any, sql: str, params: Any = None) -> list[dict[str, Any]]:
        if source in {"wms", "oms"}:
            raise ExternalDbUnavailableError(f"Simulated {source.upper()} outage")
        return await orig_query_rows(source, sql, params)

    with (
        patch.object(external_dbs, "query_rows", _broken_wms_query),
        patch.object(ModelRouter, "build_provider", return_value=p_ok),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        res_d = await asyncio.gather(
            *(
                _run_one_sse_turn(
                    ChatOrchestrator(
                        settings=settings,
                        session_factory=session_factory,
                        redis=redis,
                        external_dbs=external_dbs,
                    ),
                    user_id=f"loadtest-chaos-wms-{i}",
                    role="ceo",
                    bot_id="prototype-4",
                    message="Kiểm tra tồn kho WMS và lô cận date FEFO",
                    include_trace=True,
                )
                for i in range(25)
            )
        )
    report.append(
        {
            "scenario": "Chaos D · WMS+OMS Outage -> SWR Stale Fallback (25 CCU)",
            "ok": sum(1 for r in res_d if r.ok),
            "total": len(res_d),
            "visible_errors": sum(1 for r in res_d if r.had_error_event),
            "stale_cache_served": sum(r.tool_cache_hits for r in res_d),
        }
    )

    # Chaos E: Concurrency Bulkhead Queueing (limit=10, burst=25 -> all 25 queued & succeed cleanly)
    tight_settings = settings.model_copy(
        update={"SSE_MAX_CONCURRENT_STREAMS": 10, "SSE_QUEUE_WAIT_TIMEOUT_SECONDS": 20.0}
    )
    p_med = _SimulatedLlmProvider(ttft_s=0.15, chunk_count=4, chunk_gap_s=0.06, mode="ok")
    with (
        patch.object(ModelRouter, "build_provider", return_value=p_med),
        patch("app.services.llm.decision_router.GeminiDecisionService.decide_turn", _fake_decide),
    ):
        res_e = await asyncio.gather(
            *(
                _run_one_sse_turn(
                    ChatOrchestrator(
                        settings=tight_settings,
                        session_factory=session_factory,
                        redis=redis,
                        external_dbs=external_dbs,
                    ),
                    user_id=f"loadtest-chaos-bulkhead-{i}",
                    role="sales",
                    bot_id="prototype-1",
                    message="Xin chào Picare AI",
                )
                for i in range(25)
            )
        )
    report.append(
        {
            "scenario": "Chaos E · Bulkhead Backpressure (cap=10, burst=25)",
            "ok": sum(1 for r in res_e if r.ok),
            "total": len(res_e),
            "visible_errors": sum(1 for r in res_e if r.had_error_event),
            "queued_gracefully": sum(1 for r in res_e if r.had_queued_status),
        }
    )

    return report


async def _run_live_gemini_canary(
    *,
    settings: Settings,
    session_factory: Any,
    redis: Any,
    external_dbs: ExternalDbRegistry,
    concurrency: int = 15,
) -> dict[str, Any]:
    clear_provider_pool()
    prompts = [
        ("prototype-1", "sales", "Chào bạn, giới thiệu ngắn 2 câu về bạn nhé"),
        ("prototype-3", "hr", "Hôm nay mình hơi mệt vì chạy deadline, động viên mình 2 câu nhé"),
        ("prototype-4", "sales", "Tóm tắt nhanh 3 gạch đầu dòng tình hình tồn kho WMS hiện tại"),
        ("prototype-2", "finance", "Tóm tắt ngắn 2 câu tình hình ngân sách Office hiện tại"),
        ("prototype-1", "operations", "Nêu ngắn 2 lưu ý quan trọng về lô cận hạn FEFO trong kho WMS"),
    ]
    t0 = time.perf_counter()
    results = await asyncio.gather(
        *(
            _run_one_sse_turn(
                ChatOrchestrator(
                    settings=settings,
                    session_factory=session_factory,
                    redis=redis,
                    external_dbs=external_dbs,
                ),
                user_id=f"loadtest-canary-{i}",
                role=prompts[i % len(prompts)][1],
                bot_id=prompts[i % len(prompts)][0],
                message=prompts[i % len(prompts)][2],
            )
            for i in range(concurrency)
        )
    )
    wall_ms = int((time.perf_counter() - t0) * 1000)
    ok_res = [r for r in results if r.ok]
    err_res = [r for r in results if not r.ok]
    return {
        "concurrency": concurrency,
        "ok": len(ok_res),
        "errors": len(err_res),
        "wall_ms": wall_ms,
        "p50_ttft_ms": _pct([r.ttft_ms for r in ok_res], 50),
        "p95_ttft_ms": _pct([r.ttft_ms for r in ok_res], 95),
        "p50_total_ms": _pct([r.total_ms for r in ok_res], 50),
        "p95_total_ms": _pct([r.total_ms for r in ok_res], 95),
        "fallback_used": sum(1 for r in results if r.had_fallback_status),
        "sample_errors": [r.exception_str or r.error_code for r in err_res[:3]],
    }


async def _cleanup_loadtest_artifacts(session_factory: Any, redis: Any) -> int:
    """Remove all synthetic `loadtest-*` conversations, traces, audit logs, usage & Redis keys."""
    async with session_factory() as db:
        conv_ids = (
            await db.execute(
                select(ChatConversation.id).where(ChatConversation.user_id.like("loadtest-%"))
            )
        ).scalars().all()
        if conv_ids:
            msg_ids = (
                await db.execute(
                    select(ChatMessage.id).where(ChatMessage.conversation_id.in_(conv_ids))
                )
            ).scalars().all()
            if msg_ids:
                await db.execute(delete(ChatTrace).where(ChatTrace.message_id.in_(msg_ids)))
                await db.execute(delete(ChatMessage).where(ChatMessage.id.in_(msg_ids)))
            await db.execute(delete(ChatConversation).where(ChatConversation.id.in_(conv_ids)))
        await db.execute(delete(AiToolAuditLog).where(AiToolAuditLog.user_id.like("loadtest-%")))
        await db.execute(delete(AiUsageDaily).where(AiUsageDaily.user_id.like("loadtest-%")))
        await db.commit()
    for pattern in ("ai:tool_swr:*", "ai:llm:cooldown:*", "ai:wm:*"):
        keys = await redis.keys(pattern)
        if pattern == "ai:wm:*":
            # Only delete working-memory keys for loadtest conversations
            conv_strs = {str(cid) for cid in conv_ids}
            keys = [k for k in keys if any(cid in k for cid in conv_strs)]
        if keys:
            await redis.delete(*keys)
    return len(conv_ids)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-live-canary", action="store_true")
    parser.add_argument("--canary-ccu", type=int, default=15)
    args = parser.parse_args()

    settings = _build_local_settings(max_sse=350)
    engine = build_async_engine(settings)
    session_factory = build_session_factory(engine)
    redis = build_redis_client(settings)
    external_dbs = ExternalDbRegistry(settings)

    try:
        # Sanity check local connectivity
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await redis.ping()
        ext_health = await external_dbs.health_snapshot()
        print("=== LOCAL INFRA READY ===")
        for name, st in ext_health.items():
            print(f"  {name.upper():6s}: ok={st['ok']} ({st['latency_ms']}ms)")

        print("\n=== PART 1: ESCALATING CONCURRENCY LOAD WAVES (0 VND · REAL POSTGRES + REDIS + WMS/OMS/SFA) ===")
        waves: list[WaveMetrics] = []
        for ccu, run_exports in ((50, False), (100, False), (200, True), (300, True)):
            # Clear tool SWR cache before each wave to also measure cold-start stampede protection!
            swr_keys = await redis.keys("ai:tool_swr:*")
            if swr_keys:
                await redis.delete(*swr_keys)
            get_tool_swr_cache().clear_memory()

            wm = await _run_load_wave(
                concurrency=ccu,
                settings=settings,
                engine=engine,
                session_factory=session_factory,
                redis=redis,
                external_dbs=external_dbs,
                with_concurrent_exports=run_exports,
            )
            waves.append(wm)
            print(
                f"  Wave {wm.concurrency:3d} CCU | ok={wm.ok_count}/{wm.concurrency} "
                f"err={wm.error_count} | wall={wm.wall_ms}ms | "
                f"TTFT p50={wm.p50_ttft_ms}ms p95={wm.p95_ttft_ms}ms p99={wm.p99_ttft_ms}ms | "
                f"Peak AI DB pool={wm.peak_ai_db_checked_out}/{settings.DATABASE_POOL_SIZE + settings.DATABASE_MAX_OVERFLOW} | "
                f"Peak Ext DB={wm.peak_ext_db_checked_out} | "
                f"Max EventLoop Lag={wm.max_event_loop_lag_ms}ms"
                + (f" | Exports={wm.export_tasks_ok}/9" if run_exports else "")
            )
            if wm.sample_errors:
                print(f"    Sample errors: {wm.sample_errors}")

        print("\n=== PART 2: CHAOS RESILIENCE SUITE (0 VND · 5 FAILURE INJECTIONS) ===")
        chaos_results = await _run_chaos_suite(
            settings=settings,
            session_factory=session_factory,
            redis=redis,
            external_dbs=external_dbs,
        )
        for item in chaos_results:
            print(f"  {item['scenario']}: {json.dumps(item, ensure_ascii=False)}")

        if args.with_live_canary:
            print(f"\n=== PART 3: LIVE GEMINI CANARY ({args.canary_ccu} CONCURRENT REAL REQUESTS) ===")
            canary = await _run_live_gemini_canary(
                settings=settings,
                session_factory=session_factory,
                redis=redis,
                external_dbs=external_dbs,
                concurrency=args.canary_ccu,
            )
            print(f"  Canary Result: {json.dumps(canary, ensure_ascii=False)}")

        cleaned = await _cleanup_loadtest_artifacts(session_factory, redis)
        print(f"\n=== CLEANUP: Removed {cleaned} synthetic loadtest conversations ===")
    finally:
        await external_dbs.close()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
