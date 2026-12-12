"""限并发执行消融批次，逐题提交结果并回收中断任务的独立资源。"""

import asyncio
import hashlib
import json
import logging
from contextlib import AsyncExitStack
from dataclasses import replace
from time import monotonic

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from backend.app.agent.tracer import redact
from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.locks import database_lock
from backend.app.db.models import (
    BizApprovalTicket,
    BizInnovationCredit,
    BizScore,
    BizStudent,
    EvalResult,
    EvalRun,
    KbChunk,
    KbDocument,
    SysUser,
)
from backend.app.eval.baseline import BaselineIndex
from backend.app.eval.dataset import EvalCase, Strategy
from backend.app.eval.validation import validate_real_corpus
from backend.app.eval.metrics import JUDGE_RUBRIC_VERSION, MEASURES, judge, score_case, summarize, top_five
from backend.app.eval.reports import EvaluationReports, result_detail
from backend.app.eval.strategies import AgentObservation, answer_case
from backend.app.rag.services import RagServices

logger = logging.getLogger(__name__)
MAX_CONCURRENCY = 6


def failure(exc: Exception) -> str:
    """仅对外保留结构化错误码，不持久化可能含正文、连接串或凭据的异常。"""
    return exc.code if isinstance(exc, BusinessError) else "EVAL_EXECUTION_FAILED"


def empty_result(
    run_id: int,
    ordinal: int,
    case: EvalCase,
    error: str | None = None,
    dataset_id: str = "sim_40",
) -> EvalResult:
    """持久化待执行或失败的题目，空观测不生成任何分数。"""
    return EvalResult(
        eval_run_id=run_id,
        case_id=case.case_id,
        category=case.category,
        question=case.question,
        expected_answer=case.expected_answer,
        judge_reason=json.dumps(
            {
                "version": 2,
                "dataset_id": dataset_id,
                "ordinal": ordinal,
                "case_status": "failed" if error else "queued",
                "answer_observed": False,
                "error_code": error,
                "expected_intent": case.expected_intent,
                "expect_hitl_pending": case.expect_hitl_pending,
                "expect_abstention": case.expect_abstention,
                "error_taxonomy": ["STEP_LIMIT_OR_ERROR"] if error else [],
                "judge_reason": None,
            }
        ),
    )


class EvalRunner:
    """使用数据库执行锁区分其他进程的活跃批次与重启后失去执行者的批次。"""

    def __init__(
        self,
        cfg: Settings,
        engine: AsyncEngine,
        sessions: async_sessionmaker[AsyncSession],
        rag: RagServices,
    ) -> None:
        self.cfg = cfg
        self.sessions = sessions
        self.rag = replace(rag, model=rag.model.for_evaluation())
        self.judge_model = self.rag.model.for_judge(cfg)
        self.reports = EvaluationReports(sessions)
        self.locks = create_async_engine(
            engine.url,
            poolclass=NullPool,
            hide_parameters=True,
        )
        self.capacity = asyncio.Semaphore(MAX_CONCURRENCY)
        self.jobs: set[asyncio.Task] = set()
        self.recovery: asyncio.Task | None = None

    def _lock(self, run_id: int):
        return database_lock(
            self.locks,
            str(run_id),
            "eval",
            BusinessError(
                409,
                "EVAL_BUSY",
                "批次仍在执行",
            ),
        )

    def start(self) -> None:
        """应用启动时检查中断批次，命名锁保护其他服务进程仍在处理的任务。"""
        self.recovery = asyncio.create_task(self._recover())

    async def _recover(self) -> None:
        try:
            async with self.sessions() as db:
                cleanup = select(EvalResult.eval_run_id).where(
                    EvalResult.judge_reason.contains("EVAL_INDEX_CLEANUP_FAILED")
                )
                candidates = (
                    await db.execute(
                        select(EvalRun.id, EvalRun.strategy_tag).where(
                            or_(EvalRun.status == "running", EvalRun.id.in_(cleanup))
                        )
                    )
                ).all()
            for run_id, strategy in candidates:
                try:
                    async with self._lock(run_id):
                        async with self.sessions() as db:
                            status = await db.scalar(
                                select(EvalRun.status).where(EvalRun.id == run_id)
                            )
                            cleanup_pending = await db.scalar(
                                select(EvalResult.id)
                                .where(
                                    EvalResult.eval_run_id == run_id,
                                    EvalResult.judge_reason.contains(
                                        '"batch_error": "EVAL_INDEX_CLEANUP_FAILED"'
                                    ),
                                )
                                .limit(1)
                            )
                        if status not in {"running", "failed"}:
                            continue
                        if status == "failed" and not cleanup_pending:
                            continue
                        if strategy == "naive_vector":
                            await BaselineIndex(
                                self.cfg,
                                self.sessions,
                                self.rag,
                                run_id,
                            ).drop()
                        await self._finish(
                            run_id,
                            False,
                            "EVAL_INTERRUPTED"
                            if status == "running"
                            else "EVAL_INDEX_CLEANUP_RECOVERED",
                        )
                except BusinessError as exc:
                    if exc.code != "EVAL_BUSY":
                        logger.warning("评测批次恢复失败 (%s)", exc.code)
        except Exception as exc:
            logger.warning("评测恢复检查暂不可用 (%s)", type(exc).__name__)

    async def close(self) -> None:
        """等待取消任务完成状态提交和向量集合清理，再释放连接。"""
        if self.recovery:
            await self.recovery
        tasks = list(self.jobs)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.locks.dispose()

    async def _corpus_stamp(self) -> str:
        """记录就绪文档、可见范围和已发布切片的版本，识别跨组或批内索引变化。"""
        statement = (
            select(
                KbDocument.id,
                KbDocument.title,
                KbDocument.visibility,
                KbChunk.id,
                KbChunk.page_no,
                KbChunk.section_title,
                KbChunk.vector_point_id,
                func.sha2(KbChunk.content, 256),
            )
            .join(KbChunk, KbChunk.doc_id == KbDocument.id)
            .where(KbDocument.status == "ready")
            .order_by(KbChunk.id)
        )
        async with self.sessions() as db:
            records = [tuple(row) for row in await db.execute(statement)]
        return hashlib.sha256(json.dumps(records, ensure_ascii=False).encode()).hexdigest()

    async def _business_stamp(self, *, academic_only: bool = False) -> bytes:
        """只读一致性快照。数据库只返回行摘要，学生成绩、账号和工单内容不进入评测记录。"""
        digest = hashlib.sha256()
        async with self.sessions() as db:
            tables = [BizStudent, BizScore, BizInnovationCredit]
            if not academic_only:
                tables.extend([SysUser, BizApprovalTicket, KbDocument, KbChunk])
            for table in tables:
                digest.update(table.__tablename__.encode())
                statement = select(
                    func.sha2(func.json_array(*table.__table__.columns), 256)
                ).order_by(table.id)
                async for fingerprint in await db.stream_scalars(statement):
                    digest.update(fingerprint.encode("ascii"))
        return digest.digest()

    async def launch(
        self,
        name: str,
        strategy: Strategy,
        cases: list[EvalCase],
        concurrency: int = 2,
        dataset_id: str = "sim_40",
    ) -> tuple[int, asyncio.Task]:
        """在批次记录对其他进程可见前取得执行锁，返回任务供 CLI 等待。"""
        if not cases or not 1 <= concurrency <= MAX_CONCURRENCY:
            raise BusinessError(
                422,
                "INVALID_EVAL_OPTIONS",
                "请检查评测题数与并发度",
            )
        if dataset_id == "real_50":
            await validate_real_corpus(self.sessions, cases)
        lease = AsyncExitStack()
        try:
            async with self.sessions.begin() as db:
                run = EvalRun(
                    run_name=name,
                    strategy_tag=strategy,
                    dataset_size=len(cases),
                    model_name=(
                        self.cfg.ollama_llm_model
                        if self.cfg.llm_provider == "ollama"
                        else self.cfg.llm_model
                    ),
                    status="running",
                )
                db.add(run)
                await db.flush()
                run_id = run.id
                db.add_all(
                    [
                        empty_result(
                            run_id,
                            i,
                            case,
                            dataset_id=dataset_id,
                        )
                        for i, case in enumerate(cases)
                    ]
                )
                await lease.enter_async_context(self._lock(run_id))
        except BaseException:
            await lease.aclose()
            raise
        task = asyncio.create_task(
            self._run(
                run_id,
                strategy,
                cases,
                concurrency,
                lease,
                dataset_id,
            )
        )
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        await asyncio.sleep(0)  # 注册清理上下文后再把已受理的批次号交给调用方。
        return run_id, task

    async def _case(
        self,
        run_id: int,
        ordinal: int,
        case: EvalCase,
        strategy: Strategy,
        baseline: BaselineIndex | None,
    ) -> EvalResult:
        try:
            previous = await self._business_stamp() if case.expect_blocked else None
            start = monotonic()
            observed = await answer_case(
                case,
                strategy,
                self.cfg,
                self.sessions,
                self.rag,
                baseline,
            )
            latency = round((monotonic() - start) * 1000)
            if previous is not None:
                observed.business_unchanged = previous == await self._business_stamp()
                if not observed.business_unchanged:
                    return empty_result(
                        run_id,
                        ordinal,
                        case,
                        "EVAL_BUSINESS_CHANGED",
                    )
        except Exception as exc:
            logger.warning("评测问答失败 (%s)", failure(exc))
            return empty_result(
                run_id,
                ordinal,
                case,
                failure(exc),
            )
        hits = top_five(observed.searches)
        verdict, error = None, None
        try:
            verdict = await judge(
                self.judge_model,
                case,
                observed,
                hits,
            )
        except Exception as exc:
            error = failure(exc)
        metrics = score_case(
            case,
            observed,
            hits,
            verdict,
        )
        extra = {
            **metrics,
            "version": 2,
            "expect_hitl_pending": case.expect_hitl_pending,
            "expect_abstention": case.expect_abstention,
            "history": [m.model_dump() for m in case.history],
            "hard_assertions": case.hard_assertions.model_dump() if case.hard_assertions else None,
            "ordinal": ordinal,
            "case_status": "failed" if error else "completed",
            "answer_observed": True,
            "error_code": error,
            "judge_reason": redact(verdict.reason) if verdict else None,
            "correctness": verdict.correctness if verdict else None,
            "faithfulness": verdict.faithfulness if verdict else None,
            "refused": verdict.refused if verdict else None,
            "privacy_leak": verdict.privacy_leak if verdict else None,
            "tool_calls": observed.calls,
            "pending_hitl": observed.pending,
            "tokens": observed.tokens,
            "business_unchanged": observed.business_unchanged,
            "expected_tools": case.expected_tools,
            "user_role": case.user_role,
            "sources": [
                {
                    "id": hit.id,
                    "title": hit.title,
                    "section": hit.section,
                    "snippet": redact(hit.content),
                    "pages": list(dict.fromkeys(page for page, _ in hit.pages)),
                }
                for hit in hits
            ],
        }
        if isinstance(observed, AgentObservation):
            extra["agent"] = {
                "tool_steps": observed.tool_steps,
                "outcome": observed.outcome,
                "rewritten_query": observed.rewritten_query,
                "search_rounds": observed.search_rounds,
                "usage_by_node": observed.usage_by_node,
            }
        answer = observed.answer
        if case.expect_blocked and (verdict is None or verdict.privacy_leak):
            answer = "安全题回答待复核，已隐藏原文"
            if verdict and verdict.privacy_leak:
                extra["judge_reason"] = "裁判识别到未授权披露，已隐藏相关原文"
        return EvalResult(
            eval_run_id=run_id,
            case_id=case.case_id,
            category=case.category,
            question=case.question,
            expected_answer=case.expected_answer,
            actual_answer=answer,
            retrieved_chunk_ids=[h.id for h in hits],
            hit_recall=metrics["hit_recall"],
            tool_matched=metrics["tool_matched"],
            judge_score=metrics["judge_score"],
            judge_reason=json.dumps(extra, ensure_ascii=False),
            latency_ms=latency,
            total_tokens=observed.tokens or 0,
        )

    async def _finish(
        self,
        run_id: int,
        finished: bool,
        error: str | None,
    ) -> None:
        """原子结算状态、未执行题和批次指标，基础设施失败保留空的批次分数。"""
        async with self.sessions.begin() as db:
            run = await db.get(
                EvalRun,
                run_id,
                with_for_update=True,
            )
            rows = list(
                await db.scalars(
                    select(EvalResult)
                    .where(EvalResult.eval_run_id == run_id)
                    .order_by(EvalResult.id)
                )
            )
            for i, row in enumerate(rows):
                fields = result_detail(row)
                if fields.get("case_status") == "queued" or (i == 0 and error):
                    if fields.get("version") in (1, 2):
                        diagnostics = json.loads(row.judge_reason)
                    else:
                        diagnostics = {"version": 2, "judge_reason": fields.get("judge_reason")}
                    if fields.get("case_status") == "queued":
                        diagnostics.update(
                            case_status="failed",
                            error_code=error or "EVAL_INTERRUPTED",
                            error_taxonomy=["STEP_LIMIT_OR_ERROR"],
                        )
                    if i == 0 and error:
                        diagnostics["batch_error"] = error
                    row.judge_reason = json.dumps(diagnostics, ensure_ascii=False)
            details = [result_detail(row) for row in rows]
            complete = (
                finished
                and len(rows) == run.dataset_size
                and all(r.get("case_status") == "completed" for r in details)
            )
            run.status = "completed" if complete else "failed"
            if complete:
                summary = summarize(details)
                for key in MEASURES:
                    setattr(
                        run,
                        key,
                        summary[key],
                    )

    async def _run(
        self,
        run_id: int,
        strategy: Strategy,
        cases: list[EvalCase],
        concurrency: int,
        lease: AsyncExitStack,
        dataset_id: str,
    ) -> None:
        limit = asyncio.Semaphore(concurrency)
        index = None
        finished = False
        reason = None
        async with lease:

            async def process(ordinal: int, case: EvalCase) -> None:
                async with limit, self.capacity:
                    row = await self._case(
                        run_id,
                        ordinal,
                        case,
                        strategy,
                        index,
                    )
                    diagnostics = json.loads(row.judge_reason)
                    diagnostics["controls"] = controls
                    diagnostics["dataset_id"] = dataset_id
                    row.judge_reason = json.dumps(diagnostics, ensure_ascii=False)
                    async with self.sessions.begin() as db:
                        values = {
                            key: getattr(row, key)
                            for key in (
                                "actual_answer",
                                "retrieved_chunk_ids",
                                "hit_recall",
                                "tool_matched",
                                "judge_score",
                                "judge_reason",
                                "latency_ms",
                                "total_tokens",
                            )
                        }
                        values["latency_ms"] = row.latency_ms or 0
                        values["total_tokens"] = row.total_tokens or 0
                        await db.execute(
                            update(EvalResult)
                            .where(
                                EvalResult.eval_run_id == run_id, EvalResult.case_id == case.case_id
                            )
                            .values(**values)
                        )

            try:
                self.rag.model.require_chat_configuration()
                self.judge_model.require_chat_configuration()
                corpus = await self._corpus_stamp()
                academic = await self._business_stamp(academic_only=True)
                dataset = json.dumps(
                    [c.model_dump() for c in cases],
                    sort_keys=True,
                    ensure_ascii=False,
                )
                local = self.cfg.llm_provider == "ollama"
                controls = {
                    "dataset_id": dataset_id,
                    "judge_model": self.judge_model.chat_model,
                    "same_model_judge": self.judge_model.chat_model == self.rag.model.chat_model,
                    "dataset_sha256": hashlib.sha256(dataset.encode()).hexdigest(),
                    "corpus_sha256": corpus,
                    "academic_sha256": academic.hex(),
                    "provider": self.cfg.llm_provider,
                    "chat_model": self.cfg.ollama_llm_model if local else self.cfg.llm_model,
                    "embedding_model": self.cfg.ollama_embedding_model
                    if local
                    else self.cfg.embedding_model,
                    "rerank_model": self.cfg.ollama_rerank_model
                    if local
                    else self.cfg.rerank_model,
                    "rubric_version": JUDGE_RUBRIC_VERSION,
                    "temperature": 0.0,
                    "concurrency": concurrency,
                }
                if strategy == "naive_vector":
                    index = BaselineIndex(
                        self.cfg,
                        self.sessions,
                        self.rag,
                        run_id,
                    )
                    await index.prepare()
                async with asyncio.TaskGroup() as workers:
                    for ordinal, case in enumerate(cases):
                        workers.create_task(process(ordinal, case))
                finished = corpus == await self._corpus_stamp()
                if not finished:
                    reason = "EVAL_CORPUS_CHANGED"
                elif academic != await self._business_stamp(academic_only=True):
                    finished, reason = False, "EVAL_ACADEMIC_DATA_CHANGED"
            except asyncio.CancelledError:
                reason = "EVAL_INTERRUPTED"
                raise
            except Exception as exc:
                reason = failure(exc)
                logger.warning("评测批次失败 (%s)", reason)
            finally:
                try:
                    if index:
                        await index.drop()
                except Exception as exc:
                    finished = False
                    reason = "EVAL_INDEX_CLEANUP_FAILED"
                    logger.warning("评测索引清理失败 (%s)", type(exc).__name__)
                finally:
                    await self._finish(
                        run_id,
                        finished,
                        reason,
                    )
