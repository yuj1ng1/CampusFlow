"""读取评测批次、逐题执行证据、按题型的统计及策略对照。"""

import json
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.db.models import EvalResult, EvalRun
from backend.app.eval.dataset import DISTRIBUTION, STRATEGIES
from backend.app.eval.metrics import MEASURES, summarize


def run_summary(run: EvalRun) -> dict:
    """缺失指标直接保留 null，避免前端把未测值画成零分。"""
    output = {
        "run_id": run.id,
        "run_name": run.run_name,
        "strategy_tag": run.strategy_tag,
        "model_name": run.model_name,
        "dataset_size": run.dataset_size,
        "status": run.status,
        "created_at": run.created_at,
    }
    for key in MEASURES:
        value = getattr(run, key)
        output[key] = float(value) if isinstance(value, Decimal) else value
    return output


def result_detail(row: EvalResult) -> dict:
    """冻结的 TEXT 列同时保存裁判理由和版本化诊断，兼容旧的纯文本理由。"""
    try:
        extra = json.loads(row.judge_reason or "null")
    except ValueError:
        extra = None
    if not isinstance(extra, dict) or extra.get("version") != 1:
        extra = {"judge_reason": row.judge_reason, "tokens": row.total_tokens}
    return {
        **extra,
        "case_id": row.case_id,
        "category": row.category,
        "question": row.question,
        "expected_answer": row.expected_answer,
        "actual_answer": row.actual_answer,
        "retrieved_chunk_ids": row.retrieved_chunk_ids or [],
        "hit_recall": bool(row.hit_recall) if row.hit_recall is not None else None,
        "tool_matched": bool(row.tool_matched) if row.tool_matched is not None else None,
        "judge_score": float(row.judge_score) if row.judge_score is not None else None,
        "latency_ms": row.latency_ms if extra.get("answer_observed", True) else None,
        "total_tokens": extra.get("tokens"),
    }


class EvaluationReports:
    """为 CLI 与管理员 API 提供一致的批次读视图。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def runs(self) -> list[dict]:
        async with self.sessions() as db:
            runs = await db.scalars(
                select(EvalRun).order_by(EvalRun.created_at.desc(), EvalRun.id.desc())
            )
            return [run_summary(row) for row in runs]

    async def detail(
        self,
        run_id: int,
        *,
        include_results: bool = True,
    ) -> dict:
        async with self.sessions() as db:
            run = await db.get(EvalRun, run_id)
            if run is None:
                raise BusinessError(
                    404,
                    "EVAL_RUN_NOT_FOUND",
                    "未找到该批次",
                )
            rows = await db.scalars(
                select(EvalResult).where(EvalResult.eval_run_id == run_id).order_by(EvalResult.id)
            )
            details = sorted(
                (result_detail(row) for row in rows), key=lambda entry: entry.get("ordinal", 0)
            )
            groups = defaultdict(list)
            for entry in details:
                groups[entry["category"]].append(entry)
            summary = run_summary(run)
        summary["denominators"] = summarize(details)["denominators"]
        summary["controls"] = next((r["controls"] for r in details if r.get("controls")), None)
        summary["batch_error"] = next(
            (r["batch_error"] for r in details if r.get("batch_error")), None
        )
        summary["by_category"] = {cat: summarize(groups[cat]) for cat in DISTRIBUTION}
        summary["finished_cases"] = sum(row.get("case_status") != "queued" for row in details)
        summary["failed_cases"] = sum(row.get("case_status") == "failed" for row in details)
        if include_results:
            summary["results"] = details
        return summary

    async def compare(self, ids: list[int] | None) -> dict:
        """默认按策略选择最近完成的批次，显式批次保持请求顺序和状态。"""
        if ids is None:
            async with self.sessions() as db:
                ranking = (
                    select(
                        EvalRun.id,
                        EvalRun.strategy_tag,
                        func.row_number()
                        .over(
                            partition_by=EvalRun.strategy_tag,
                            order_by=(EvalRun.created_at.desc(), EvalRun.id.desc()),
                        )
                        .label("position"),
                    )
                    .where(EvalRun.status == "completed")
                    .subquery()
                )
                pairs = (
                    await db.execute(
                        select(ranking.c.strategy_tag, ranking.c.id).where(ranking.c.position == 1)
                    )
                ).all()
                latest = dict(pairs)
                ids = [latest[name] for name in STRATEGIES if name in latest]
        batches = [await self.detail(i, include_results=False) for i in ids]
        comparable = len(batches) > 1 and all(
            row["status"] == "completed"
            and row["controls"] is not None
            and row["controls"] == batches[0]["controls"]
            for row in batches
        )
        return {
            "categories": list(DISTRIBUTION),
            "comparable": comparable,
            "runs": batches,
        }
