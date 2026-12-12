"""读取评测批次、逐题执行证据、按题型的统计及策略对照。"""

import json
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.db.models import EvalResult, EvalRun
from backend.app.eval.dataset import DISTRIBUTION, REAL_DISTRIBUTION, STRATEGIES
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
    if not isinstance(extra, dict) or extra.get("version") not in (1, 2):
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

    async def runs(self, dataset_id: str | None = None) -> list[dict]:
        async with self.sessions() as db:
            # 数据集标识在逐题 JSON 内，列表只取每批第一条，兼容历史纯文本理由。
            first = (
                select(EvalResult.judge_reason)
                .where(EvalResult.eval_run_id == EvalRun.id)
                .order_by(EvalResult.id)
                .limit(1)
                .scalar_subquery()
            )
            rows = await db.execute(
                select(EvalRun, first).order_by(EvalRun.created_at.desc(), EvalRun.id.desc())
            )
            summaries = []
            for run, reason in rows:
                try:
                    record = json.loads(reason or "{}")
                except ValueError:
                    record = {}
                label = record.get("dataset_id", "sim_40") if isinstance(record, dict) else "sim_40"
                if dataset_id is None or label == dataset_id:
                    summaries.append({**run_summary(run), "dataset_id": label})
            return summaries

    async def detail(
        self,
        run_id: int,
        *,
        include_results: bool = True,
        dataset_id: str | None = None,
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
        label = details[0].get("dataset_id", "sim_40") if details else "sim_40"
        if dataset_id is not None and label != dataset_id:
            raise BusinessError(409, "EVAL_DATASET_MISMATCH", "批次与指定题集不一致")
        summary["dataset_id"] = label
        for key, value in summarize(details).items():
            if key not in MEASURES and key != "count":
                # 批次未完整完成时只显示诊断计数和分母，不发布部分题目的均值。
                if run.status != "completed" and key not in ("denominators", "error_taxonomy"):
                    value = {} if isinstance(value, dict) else None
                summary[key] = value
        summary["controls"] = next((r["controls"] for r in details if r.get("controls")), None)
        summary["batch_error"] = next(
            (r["batch_error"] for r in details if r.get("batch_error")), None
        )
        categories = REAL_DISTRIBUTION if label == "real_50" else DISTRIBUTION
        summary["by_category"] = {cat: summarize(groups[cat]) for cat in dict.fromkeys([*categories, *groups])}
        summary["finished_cases"] = sum(row.get("case_status") != "queued" for row in details)
        summary["failed_cases"] = sum(row.get("case_status") == "failed" for row in details)
        if include_results:
            summary["results"] = details
        return summary

    async def compare(
        self,
        ids: list[int] | None,
        dataset_id: str | None = None,
    ) -> dict:
        """默认展示同一题集，指定批次保持请求顺序，跨题集只允许查看。"""
        if ids is None:
            latest = {}
            for run in await self.runs(dataset_id):
                if run["status"] == "completed":
                    label = run["dataset_id"]
                    dataset_id = dataset_id or label
                    if label == dataset_id:
                        latest.setdefault(run["strategy_tag"], run["run_id"])
            ids = [latest[name] for name in STRATEGIES if name in latest]
        batches = [
            await self.detail(
                i,
                include_results=False,
                dataset_id=dataset_id,
            )
            for i in ids
        ]
        comparable = len(set(ids)) > 1 and all(
            row["status"] == "completed"
            and row["dataset_id"] == batches[0]["dataset_id"]
            and row["controls"] and row["controls"].get("dataset_sha256")
            and row["controls"] == batches[0]["controls"]
            for row in batches
        )
        categories = dict.fromkeys(cat for row in batches for cat in row["by_category"])
        return {
            "categories": list(categories or DISTRIBUTION),
            "comparable": comparable,
            "runs": batches,
        }
