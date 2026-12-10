from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, require_playground_admin
from app.core.config import Settings
from app.core.database import get_db
from app.core.external_dbs import ExternalDbRegistry
from app.core.response import ApiError, success_response
from app.models.bot import AiBot
from app.models.eval import EvalCase, EvalDataset, EvalResult, EvalRun
from app.services.evals import (
    ensure_all_eval_datasets,
    ensure_default_eval_dataset,
    execute_eval_run,
    get_active_eval_progress,
    get_active_eval_run_id_for_dataset,
    get_cost_and_usage_analytics,
    get_latest_results_for_dataset,
    request_cancel_eval_run,
    start_eval_run_background,
)

router = APIRouter(tags=["Golden Eval & Cost Analytics"])


def _serialize_dataset(ds: EvalDataset) -> dict[str, Any]:
    return {
        "id": str(ds.id),
        "name": ds.name,
        "description": ds.description,
        "created_by": ds.created_by,
        "created_at": ds.created_at.isoformat(),
        "updated_at": ds.updated_at.isoformat(),
    }


def _serialize_case(case: EvalCase) -> dict[str, Any]:
    return {
        "id": str(case.id),
        "dataset_id": str(case.dataset_id),
        "bot_id": case.bot_id,
        "test_role": case.test_role,
        "question": case.question,
        "expected_answer": case.expected_answer,
        "must_include_terms": list(case.must_include_terms or []),
        "must_not_include_terms": list(case.must_not_include_terms or []),
        "expect_refusal": bool(case.expect_refusal),
        "tags": list(case.tags or []),
        "is_active": bool(case.is_active),
        "created_at": case.created_at.isoformat(),
    }


def _serialize_run(run: EvalRun) -> dict[str, Any]:
    return {
        "id": str(run.id),
        "dataset_id": str(run.dataset_id),
        "label": run.label,
        "config_snapshot": dict(run.config_snapshot or {}),
        "status": run.status,
        "total_cases": int(run.total_cases or 0),
        "completed_cases": int(run.completed_cases or 0),
        "avg_recall_at_5": run.avg_recall_at_5,
        "avg_mrr": run.avg_mrr,
        "avg_faithfulness": run.avg_faithfulness,
        "avg_relevance": run.avg_relevance,
        "pass_rate": run.pass_rate,
        "avg_ttft_ms": run.avg_ttft_ms,
        "total_cost_usd": float(run.total_cost_usd or 0),
        "triggered_by": run.triggered_by,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat(),
    }


def _serialize_result(res: EvalResult) -> dict[str, Any]:
    return {
        "id": str(res.id),
        "run_id": str(res.run_id),
        "case_id": str(res.case_id),
        "actual_answer": res.actual_answer,
        "retrieved_doc_ids": [str(x) for x in (res.retrieved_doc_ids or [])],
        "recall_at_5": res.recall_at_5,
        "mrr": res.mrr,
        "faithfulness_score": res.faithfulness_score,
        "relevance_score": res.relevance_score,
        "term_check_passed": bool(res.term_check_passed),
        "rbac_check_passed": bool(res.rbac_check_passed),
        "overall_passed": bool(res.overall_passed),
        "judge_reasoning": res.judge_reasoning,
        "ttft_ms": res.ttft_ms,
        "total_ms": res.total_ms,
        "cost_usd": float(res.cost_usd or 0),
        "trace_snapshot": dict(res.trace_snapshot or {}),
        "created_at": res.created_at.isoformat(),
    }


class EvalCaseCreateRequest(BaseModel):
    dataset_id: uuid.UUID | None = None
    bot_id: str = Field(min_length=2, max_length=50)
    test_role: str = Field(min_length=2, max_length=50)
    question: str = Field(min_length=4, max_length=2000)
    expected_answer: str = Field(min_length=4, max_length=2000)
    must_include_terms: list[str] = Field(default_factory=list)
    must_not_include_terms: list[str] = Field(default_factory=list)
    expect_refusal: bool = False
    tags: list[str] = Field(default_factory=list)


class EvalCasePatchRequest(BaseModel):
    bot_id: str | None = Field(default=None, min_length=2, max_length=50)
    test_role: str | None = Field(default=None, min_length=2, max_length=50)
    question: str | None = Field(default=None, min_length=4, max_length=2000)
    expected_answer: str | None = Field(default=None, min_length=4, max_length=2000)
    must_include_terms: list[str] | None = None
    must_not_include_terms: list[str] | None = None
    expect_refusal: bool | None = None
    tags: list[str] | None = None
    is_active: bool | None = None


class EvalRunTriggerRequest(BaseModel):
    dataset_id: uuid.UUID | None = None
    label: str = Field(default="", max_length=200)
    case_ids: list[uuid.UUID] | None = None
    async_mode: bool = False
    cost_mode: Literal["economy", "production"] = "economy"


@router.get("/evals/overview", summary="Tổng quan Golden Eval & Phân tích chi phí (Admin)")
async def get_evals_overview(
    days: int = Query(default=30, ge=1, le=365),
    dataset_id: uuid.UUID | None = Query(default=None),
    run_id: uuid.UUID | None = Query(default=None),
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    suites = await ensure_all_eval_datasets(db, created_by=admin.user_id)
    default_ds = suites[0]
    datasets = list(
        (await db.execute(select(EvalDataset).order_by(EvalDataset.created_at.asc())))
        .scalars()
        .all()
    )
    active_ds = (
        next((d for d in datasets if d.id == dataset_id), None)
        if dataset_id
        else default_ds
    )
    if active_ds is None:
        active_ds = default_ds

    cases = list(
        (
            await db.execute(
                select(EvalCase)
                .where(EvalCase.dataset_id == active_ds.id)
                .order_by(EvalCase.is_active.desc(), EvalCase.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    runs = list(
        (
            await db.execute(
                select(EvalRun)
                .where(EvalRun.dataset_id == active_ds.id)
                .order_by(desc(EvalRun.created_at))
                .limit(20)
            )
        )
        .scalars()
        .all()
    )

    selected_run = (
        next((r for r in runs if r.id == run_id), None)
        if run_id
        else (runs[0] if runs else None)
    )

    results: list[EvalResult] = []
    if selected_run is not None:
        results = list(
            (
                await db.execute(
                    select(EvalResult)
                    .where(EvalResult.run_id == selected_run.id)
                    .order_by(EvalResult.created_at.asc())
                )
            )
            .scalars()
            .all()
        )

    latest_results = await get_latest_results_for_dataset(db, dataset_id=active_ds.id)

    active_run_id = get_active_eval_run_id_for_dataset(active_ds.id)
    # Heal any orphaned 'running' DB rows left behind by a container restart
    stale_healed = False
    for r in runs:
        if r.status == "running" and r.id != active_run_id:
            r.status = "completed"
            snap = dict(r.config_snapshot or {})
            snap["cancelled"] = True
            r.config_snapshot = snap
            stale_healed = True
    if stale_healed:
        await db.commit()

    active_run = await db.get(EvalRun, active_run_id) if active_run_id is not None else None
    active_progress = (
        get_active_eval_progress(active_run.id)
        if active_run is not None
        else {
            "is_active": False,
            "cancel_requested": False,
            "running_case_ids": [],
            "queued_case_ids": [],
        }
    )

    analytics = await get_cost_and_usage_analytics(db, days=days)
    return success_response(
        data={
            "datasets": [_serialize_dataset(d) for d in datasets],
            "active_dataset": _serialize_dataset(active_ds),
            "cases": [_serialize_case(c) for c in cases],
            "runs": [_serialize_run(r) for r in runs],
            "selected_run": _serialize_run(selected_run) if selected_run else None,
            "selected_results": [_serialize_result(r) for r in results],
            "latest_results": [_serialize_result(r) for r in latest_results],
            "active_run": _serialize_run(active_run) if active_run else None,
            "active_progress": active_progress,
            "analytics": analytics,
        }
    )


@router.get("/evals/analytics", summary="Thống kê chi phí, token & RBAC tool audit")
async def get_evals_analytics(
    days: int = Query(default=30, ge=1, le=365),
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    data = await get_cost_and_usage_analytics(db, days=days)
    return success_response(data=data)


@router.post("/evals/runs", summary="Chạy bộ đánh giá Golden Eval thật trên hệ thống")
async def trigger_eval_run(
    payload: EvalRunTriggerRequest,
    request: Request,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    dataset = (
        await db.get(EvalDataset, payload.dataset_id)
        if payload.dataset_id
        else await ensure_default_eval_dataset(db, created_by=admin.user_id)
    )
    if dataset is None:
        raise ApiError("Không tìm thấy bộ dữ liệu đánh giá.", status_code=404)

    stmt = select(EvalCase).where(
        EvalCase.dataset_id == dataset.id,
        EvalCase.is_active.is_(True),
    )
    if payload.case_ids:
        stmt = stmt.where(EvalCase.id.in_(payload.case_ids))
    stmt = stmt.order_by(EvalCase.created_at.asc())
    cases = list((await db.execute(stmt)).scalars().all())

    settings: Settings = request.app.state.settings
    redis: Redis | None = getattr(request.app.state, "redis", None)
    external_dbs: ExternalDbRegistry | None = getattr(request.app.state, "external_dbs", None)

    if payload.async_mode:
        run = await start_eval_run_background(
            db,
            dataset=dataset,
            cases=cases,
            label=payload.label,
            triggered_by=admin.user_id,
            cost_mode=payload.cost_mode,
            settings=settings,
            redis=redis,
            external_dbs=external_dbs,
            session_factory=request.app.state.db_session_factory,
            max_concurrency=4,
        )
        return success_response(
            data={
                "run": _serialize_run(run),
                "results": [],
                "progress": get_active_eval_progress(run.id),
            }
        )

    run = await execute_eval_run(
        db,
        dataset=dataset,
        cases=cases,
        label=payload.label,
        triggered_by=admin.user_id,
        cost_mode=payload.cost_mode,
        settings=settings,
        redis=redis,
        external_dbs=external_dbs,
        session_factory=request.app.state.db_session_factory,
        max_concurrency=4,
    )
    results = list(
        (
            await db.execute(
                select(EvalResult)
                .where(EvalResult.run_id == run.id)
                .order_by(EvalResult.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    progress = get_active_eval_progress(run.id)
    if run.status == "running" and not progress["is_active"]:
        run.status = "completed"
        snap = dict(run.config_snapshot or {})
        snap["cancelled"] = True
        run.config_snapshot = snap
        await db.commit()
    return success_response(
        data={
            "run": _serialize_run(run),
            "results": [_serialize_result(r) for r in results],
            "progress": progress,
        }
    )


@router.get("/evals/runs/{run_id}", summary="Theo dõi tiến độ & kết quả từng bài của 1 lượt Eval")
async def get_eval_run_detail(
    run_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise ApiError("Không tìm thấy lượt đánh giá.", status_code=404)
    results = list(
        (
            await db.execute(
                select(EvalResult)
                .where(EvalResult.run_id == run.id)
                .order_by(EvalResult.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    progress = get_active_eval_progress(run.id)
    if run.status == "running" and not progress["is_active"]:
        run.status = "completed"
        snap = dict(run.config_snapshot or {})
        snap["cancelled"] = True
        run.config_snapshot = snap
        await db.commit()
    return success_response(
        data={
            "run": _serialize_run(run),
            "results": [_serialize_result(r) for r in results],
            "progress": progress,
        }
    )


@router.post("/evals/runs/{run_id}/cancel", summary="Dừng lượt đánh giá đang chạy")
async def cancel_eval_run(
    run_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise ApiError("Không tìm thấy lượt đánh giá.", status_code=404)
    signalled = request_cancel_eval_run(run.id)
    if not signalled and run.status == "running":
        # Clean up stale running record (e.g. after server restart)
        run.status = "completed"
        snap = dict(run.config_snapshot or {})
        snap["cancelled"] = True
        run.config_snapshot = snap
        await db.commit()
    return success_response(
        data={
            "run_id": str(run.id),
            "cancel_requested": True,
            "was_active": signalled,
        }
    )


@router.post("/evals/cases", summary="Thêm kịch bản kiểm thử Golden Eval mới")
async def create_eval_case(
    payload: EvalCaseCreateRequest,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    dataset = (
        await db.get(EvalDataset, payload.dataset_id)
        if payload.dataset_id
        else await ensure_default_eval_dataset(db, created_by=admin.user_id)
    )
    if dataset is None:
        raise ApiError("Không tìm thấy bộ dữ liệu đánh giá.", status_code=404)
    bot = await db.get(AiBot, payload.bot_id)
    if bot is None:
        raise ApiError("Không tìm thấy trợ lý AI được chọn.", status_code=404)

    case = EvalCase(
        dataset_id=dataset.id,
        bot_id=payload.bot_id,
        test_role=payload.test_role.strip().lower(),
        question=payload.question.strip(),
        expected_answer=payload.expected_answer.strip(),
        must_include_terms=[t.strip() for t in payload.must_include_terms if t.strip()],
        must_not_include_terms=[t.strip() for t in payload.must_not_include_terms if t.strip()],
        expect_refusal=payload.expect_refusal,
        tags=[t.strip() for t in payload.tags if t.strip()],
        is_active=True,
    )
    db.add(case)
    await db.commit()
    await db.refresh(case)
    return success_response(data=_serialize_case(case))


@router.patch("/evals/cases/{case_id}", summary="Cập nhật kịch bản Golden Eval")
async def patch_eval_case(
    case_id: uuid.UUID,
    payload: EvalCasePatchRequest,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    case = await db.get(EvalCase, case_id)
    if case is None:
        raise ApiError("Không tìm thấy kịch bản đánh giá.", status_code=404)
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        if field_name in {"must_include_terms", "must_not_include_terms", "tags"} and isinstance(
            value, list
        ):
            setattr(case, field_name, [str(t).strip() for t in value if str(t).strip()])
        else:
            setattr(case, field_name, value)
    await db.commit()
    await db.refresh(case)
    return success_response(data=_serialize_case(case))


@router.delete("/evals/cases/{case_id}", summary="Xóa kịch bản Golden Eval")
async def delete_eval_case(
    case_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    case = await db.get(EvalCase, case_id)
    if case is None:
        raise ApiError("Không tìm thấy kịch bản đánh giá.", status_code=404)
    await db.delete(case)
    await db.commit()
    return success_response(data={"deleted": True, "id": str(case_id)})
