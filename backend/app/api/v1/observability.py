"""按会话归属提供节点步骤与 Token 统计。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.agent_schemas import TraceResponse
from backend.app.api.v1.chat import Agent, User
from backend.app.api.v1.eval_schemas import (
    AcceptedRun,
    Comparison,
    RunDetail,
    RunSummary,
    WeeklyMetrics,
)
from backend.app.core.errors import BusinessError
from backend.app.core.security import require_admin
from backend.app.eval.dataset import DATASETS, DatasetId, Strategy, load_cases
from backend.app.eval.observability import weekly_metrics
from backend.app.eval.runner import MAX_CONCURRENCY, EvalRunner

router = APIRouter(prefix="/api/v1/traces", tags=["执行轨迹"])
admin_router = APIRouter(
    prefix="/api/v1",
    tags=["评测与全局观测"],
    dependencies=[Depends(require_admin)],
)


def get_runner(request: Request) -> EvalRunner:
    """从应用生命周期取得评测器及其共享资源。"""
    return request.app.state.eval_runner


Runner = Annotated[EvalRunner, Depends(get_runner)]


class RunRequest(BaseModel):
    """允许管理员选择策略、样本数量和并发度，HTTP 仅使用内置题集。"""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
    )
    strategy_tag: Strategy
    dataset_id: DatasetId = "sim_40"
    run_name: str = Field(min_length=1, max_length=128)
    limit: int | None = Field(
        default=None,
        ge=1,
        le=50,
    )
    concurrency: int = Field(
        default=2,
        ge=1,
        le=MAX_CONCURRENCY,
    )


@admin_router.post(
    "/eval/runs",
    status_code=202,
    response_model=AcceptedRun,
)
async def launch(payload: RunRequest, runner: Runner) -> dict:
    """受理任务后返回批次号，评测和逐题提交在后台进行。"""
    cases = load_cases(DATASETS[payload.dataset_id])
    if payload.limit and payload.limit > len(cases):
        raise BusinessError(422, "INVALID_EVAL_OPTIONS", "题数超出所选题集大小")
    run_id, _ = await runner.launch(
        payload.run_name,
        payload.strategy_tag,
        cases[: payload.limit],
        payload.concurrency,
        dataset_id=payload.dataset_id,
    )
    return {"run_id": run_id, "status": "running"}


@admin_router.get("/eval/runs", response_model=list[RunSummary])
async def runs(runner: Runner, dataset_id: DatasetId | None = None) -> list[dict]:
    """按创建时间倒序列出评测任务。"""
    return await runner.reports.runs(dataset_id)


@admin_router.get("/eval/runs/compare", response_model=Comparison)
async def compare(
    runner: Runner,
    run_ids: Annotated[list[str] | None, Query()] = None,
    dataset_id: DatasetId | None = None,
) -> dict:
    """支持重复参数或逗号分隔的 ID，省略时选每种策略最近完成批次。"""
    ids = None
    if run_ids is not None:
        try:
            ids = list(dict.fromkeys(int(token) for group in run_ids for token in group.split(",")))
            if not ids or any(not 1 <= value <= 2**63 - 1 for value in ids):
                raise ValueError
        except ValueError:
            raise BusinessError(
                422,
                "INVALID_RUN_IDS",
                "批次号必须为正整数",
            ) from None
    return await runner.reports.compare(ids, dataset_id)


@admin_router.get("/eval/runs/{id}", response_model=RunDetail)
async def detail(
    id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    runner: Runner,
    dataset_id: DatasetId | None = None,
) -> dict:
    """返回逐题证据、错误和可按题型展示的指标。"""
    return await runner.reports.detail(id, dataset_id=dataset_id)


@admin_router.get("/observability/metrics", response_model=WeeklyMetrics)
async def metrics(runner: Runner) -> dict:
    """返回北京时间最近七个自然日的调用量、耗时、Token 和工具成功率。"""
    return await weekly_metrics(runner.sessions)


@router.get("/{session_id}", response_model=TraceResponse, response_model_exclude_unset=True)
async def traces(
    session_id: Annotated[str, Path(min_length=1, max_length=64)],
    user: User,
    agent: Agent,
    include_messages: bool = False,
) -> dict:
    """步骤按既有权限返回，对话正文须为本人或管理员正在审阅的关联会话。"""
    return await agent.traces(
        user,
        session_id,
        include_messages=include_messages,
    )
