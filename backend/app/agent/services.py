"""管理对话执行权、SSE 生命周期、真实断点恢复与审批事务。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from time import monotonic
from uuid import uuid4

from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from backend.app.agent.checkpoint import (
    MySQLCheckpointSaver,
    read_record,
    thread_config,
    write_record,
)
from backend.app.agent.graph import Workflow
from backend.app.agent.mcp_client import MCPClient
from backend.app.agent.planning import citation_items
from backend.app.agent.state import new_turn
from backend.app.agent.tracer import Tracer
from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient
from backend.app.db.locks import database_lock
from backend.app.db.models import AgentSession, AgentTrace, BizApprovalTicket, SysUser

logger = logging.getLogger(__name__)
Event = tuple[str, dict]
Emit = Callable[[str, dict], None]


def _conflict() -> BusinessError:
    return BusinessError(
        409,
        "SESSION_BUSY",
        "会话正在执行或等待审批",
    )


def _ticket_conflict() -> BusinessError:
    return BusinessError(
        409,
        "TICKET_CONFLICT",
        "工单已处理或决议正在执行",
    )


class AgentServices:
    """一轮会话只有一个执行者；浏览器断开后继续完成本轮并释放资源。"""

    def __init__(
        self,
        settings: Settings,
        engine: AsyncEngine,
        sessions: async_sessionmaker[AsyncSession],
        model: ModelClient,
    ) -> None:
        self.sessions = sessions
        # 长时间持有的会话锁使用独立连接，不占用执行 Checkpoint/Trace 的业务连接池。
        self.locks = create_async_engine(
            engine.url,
            poolclass=NullPool,
            hide_parameters=True,
        )
        self.mcp = MCPClient(settings)
        self.graph = Workflow(
            model,
            self.mcp,
            Tracer(sessions),
        ).build(MySQLCheckpointSaver(sessions))
        self.jobs: set[asyncio.Task] = set()

    def _lock(self, session_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return database_lock(
            self.locks,
            session_id,
            "agent",
            _conflict(),
        )

    def _track(self, task: asyncio.Task) -> None:
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    def start(self) -> None:
        """新进程回收上次服务退出时正在执行的轮次，等待审批者保持挂起。"""
        self._track(asyncio.create_task(self._recover_running()))

    async def close(self) -> None:
        """关闭服务时取消执行任务；同步 Checkpoint 供下次启动恢复。"""
        jobs = list(self.jobs)
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.locks.dispose()

    async def _recover_running(self) -> None:
        try:
            async with self.sessions() as db:
                ids = list(
                    await db.scalars(
                        select(AgentSession.id).where(AgentSession.status == "running")
                    )
                )
            for sid in ids:
                try:
                    async with self._lock(sid):
                        await self._recover_one(sid)
                except BusinessError as exc:
                    if exc.code != "SESSION_BUSY":
                        logger.warning("待恢复轮次未完成 (%s)", exc.code)
        except Exception as exc:
            logger.warning("会话恢复检查暂不可用 (%s)", type(exc).__name__)

    async def _recover_one(
        self,
        sid: str,
        owner: int | None = None,
    ) -> None:
        """持有跨进程锁时，恢复失去执行者的轮次，覆盖网络回执丢失的情况。"""
        async with self.sessions() as db:
            row = await db.get(AgentSession, sid)
            if (
                row is None
                or row.status != "running"
                or (owner is not None and owner != row.user_id)
            ):
                return
            record = read_record(row)
        await self._drive(
            sid,
            record,
            lambda *_: None,
        )

    async def open_turn(
        self,
        user: SysUser,
        query: str,
        session_id: str | None,
    ) -> AsyncIterator[Event]:
        """在返回 HTTP 200 前完成会话归属与占用检查，并原子登记新轮次。"""
        if session_id is None:
            sid = uuid4().hex
        else:
            async with self.sessions() as db:
                # MySQL 主键使用忽略大小写的排序规则，锁和 thread_id 必须使用库内原值。
                sid = await db.scalar(
                    select(AgentSession.id).where(
                        AgentSession.id == session_id,
                        AgentSession.user_id == user.id,
                    )
                )
                if sid is None:
                    raise BusinessError(
                        404,
                        "SESSION_NOT_FOUND",
                        "会话不存在",
                    )
        turn = uuid4().hex
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(self._lock(sid))
            if session_id is not None:
                await self._recover_one(sid, user.id)
            async with self.sessions.begin() as db:
                row = await db.get(
                    AgentSession,
                    sid,
                    with_for_update=True,
                )
                if session_id is not None and (row is None or row.user_id != user.id):
                    raise BusinessError(
                        404,
                        "SESSION_NOT_FOUND",
                        "会话不存在",
                    )
                if row is None:
                    row = AgentSession(
                        id=sid,
                        user_id=user.id,
                        title=query[:255],
                        status="idle",
                    )
                    db.add(row)
                if row.status in {"running", "waiting_hitl"}:
                    raise _conflict()
                record = read_record(row)
                record.update(
                    turn_id=turn,
                    start=new_turn(
                        sid,
                        turn,
                        user,
                        query,
                    ),
                    review=None,
                )
                record.setdefault("history", []).append(
                    {"role": "user", "content": query, "turn_id": turn}
                )
                row.status = "running"
                write_record(row, record)
        except BaseException:
            await stack.aclose()
            raise

        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        detached = False

        final_events: list[Event] = []

        def publish(event: str, data: dict) -> None:
            if not detached:
                if event in {"hitl_required", "citations", "done"}:
                    final_events.append((event, data))
                else:
                    queue.put_nowait((event, data))

        async def drive() -> None:
            try:
                async with stack:
                    publish("session_init", {"session_id": sid, "turn_id": turn})
                    await self._drive(
                        sid,
                        record,
                        publish,
                    )
                # 管理员可能在收到审批卡的同一时刻提交决议，推送前须先释放轮次锁。
                for event in final_events:
                    queue.put_nowait(event)
            except Exception as exc:
                logger.warning("会话运行结束时发生异常 (%s)", type(exc).__name__)
            finally:
                queue.put_nowait(None)

        self._track(asyncio.create_task(drive()))

        async def stream() -> AsyncIterator[Event]:
            nonlocal detached
            try:
                while (event := await queue.get()) is not None:
                    yield event
            finally:
                # SSE 断连只解除订阅，后台任务继续保存断点与审批卡，不重复产生业务副作用。
                detached = True

        return stream()

    async def _drive(
        self,
        sid: str,
        record: dict,
        publish: Emit,
    ) -> dict:
        started = monotonic()
        config = thread_config(sid)
        turn = record["turn_id"]
        review = record.get("review")
        reply, status, items = "", "failed", []
        failure = None
        try:
            snapshot = await self.graph.aget_state(config)
            if snapshot.values.get("turn_id") != turn:
                graph_input = record["start"]
            elif snapshot.interrupts and review:
                graph_input = Command(resume=review)
            else:
                graph_input = None
            if graph_input is not None or (snapshot.next and not snapshot.interrupts):
                async for ev, data in self.graph.astream(
                    graph_input,
                    config,
                    stream_mode="custom",
                    durability="sync",
                    version="v1",
                ):
                    publish(ev, data)
            snapshot = await self.graph.aget_state(config)
            items = citation_items(snapshot.values.get("retrieved_chunks", []))
            status = "waiting_hitl" if snapshot.interrupts else "completed"
            reply = snapshot.values.get("answer", "")
        except Exception as exc:
            failure = (
                exc
                if isinstance(exc, BusinessError)
                else BusinessError(
                    503,
                    "AGENT_FAILED",
                    "教务助手暂时无法完成本轮",
                )
            )
            reply = failure.detail
            publish("token", {"delta": reply})
            logger.warning("会话执行失败 (%s)", type(exc).__name__)

        async with self.sessions.begin() as db:
            row = await db.get(
                AgentSession,
                sid,
                with_for_update=True,
            )
            saved = read_record(row)
            needs_recovery = failure and (review or failure.code == "TICKET_UNCONFIRMED")
            row.status = "running" if needs_recovery else status
            if not needs_recovery:
                saved.pop("start", None)
            if status != "waiting_hitl" and not needs_recovery:
                history = saved.setdefault("history", [])
                if not history or (history[-1]["turn_id"], history[-1]["role"]) != (
                    turn,
                    "assistant",
                ):
                    history.append({"role": "assistant", "content": reply, "turn_id": turn})
            write_record(row, saved)
            totals = (
                await db.execute(
                    select(
                        func.sum(AgentTrace.prompt_tokens),
                        func.sum(AgentTrace.completion_tokens),
                    ).where(AgentTrace.session_id == sid, AgentTrace.turn_id == turn)
                )
            ).one()
        # 先提交 waiting_hitl 与 graph interrupt，再通知可审批，避免浏览器抢先提交决议。
        if status == "waiting_hitl":
            publish("hitl_required", snapshot.interrupts[0].value)
        publish("citations", {"items": items})
        publish(
            "done",
            {
                "total_latency_ms": round((monotonic() - started) * 1000),
                "prompt_tokens": int(totals[0] or 0),
                "completion_tokens": int(totals[1] or 0),
            },
        )
        if failure and review:
            raise failure
        return {"answer": reply, "citations": items}

    async def decide(
        self,
        admin: SysUser,
        ticket_id: int,
        action: str,
        comment: str,
    ) -> dict:
        """在事务中申领当前待审断点；只有 MCP 工具能按该决议写工单终态。"""
        if admin.role != "teacher_admin":
            raise BusinessError(
                403,
                "FORBIDDEN",
                "需要教务管理员权限",
            )
        async with self.sessions() as db:
            sid = await db.scalar(
                select(BizApprovalTicket.session_id).where(BizApprovalTicket.id == ticket_id)
            )
        if sid is None:
            raise BusinessError(
                404,
                "TICKET_NOT_FOUND",
                "工单不存在",
            )
        async with self._lock(sid):
            await self._recover_one(sid)
            review = {
                "action": action,
                "comment": comment,
                "ticket_id": ticket_id,
                "reviewer_id": admin.id,
            }
            async with self.sessions.begin() as db:
                row = await db.get(
                    AgentSession,
                    sid,
                    with_for_update=True,
                )
                ticket = await db.get(
                    BizApprovalTicket,
                    ticket_id,
                    with_for_update=True,
                )
                if row is None or ticket.status != "pending_hitl":
                    raise _ticket_conflict()
                record = read_record(row)
                if ticket.ticket_no != "TK" + record.get("turn_id", ""):
                    raise _ticket_conflict()
                if record.get("review") != review and (
                    row.status != "waiting_hitl" or record.get("review")
                ):
                    raise _ticket_conflict()
                record["review"] = review
                row.status = "running"
                write_record(row, record)
            result = await self._drive(
                sid,
                record,
                lambda *_: None,
            )
            async with self.sessions() as db:
                ticket = await db.get(BizApprovalTicket, ticket_id)
                return {
                    "id": ticket.id,
                    "ticket_no": ticket.ticket_no,
                    "status": ticket.status,
                    **result,
                }

    async def history(self, user: SysUser) -> list[dict]:
        """列出本人会话的消息记录，隐藏工具原始输入和内部断点。"""
        async with self.sessions() as db:
            rows = await db.scalars(
                select(AgentSession)
                .where(AgentSession.user_id == user.id)
                .order_by(AgentSession.updated_at.desc(), AgentSession.id)
            )
            return [
                {
                    "session_id": row.id,
                    "title": row.title,
                    "status": row.status,
                    "messages": read_record(row).get("history", []),
                    "updated_at": row.updated_at,
                }
                for row in rows
            ]

    async def tickets(
        self,
        user: SysUser,
        status: str | None,
    ) -> list[dict]:
        """学生按绑定学号查看进度，管理员可查看所有预审详情。"""
        query = select(BizApprovalTicket)
        if user.role == "student":
            if not user.student_no:
                return []
            query = query.where(BizApprovalTicket.student_no == user.student_no)
        if status:
            query = query.where(BizApprovalTicket.status == status)
        async with self.sessions() as db:
            rows = await db.scalars(query.order_by(BizApprovalTicket.id.desc()))
            return [
                {
                    "id": t.id,
                    "ticket_no": t.ticket_no,
                    "session_id": t.session_id,
                    "student_no": t.student_no,
                    "ticket_type": t.ticket_type,
                    "status": t.status,
                    "agent_conclusion": t.agent_conclusion,
                    "review_comment": t.review_comment,
                    "created_at": t.created_at,
                    **(
                        {"evidence_json": t.evidence_json, "reviewer_id": t.reviewer_id}
                        if user.role == "teacher_admin"
                        else {}
                    ),
                }
                for t in rows
            ]

    async def traces(
        self,
        user: SysUser,
        sid: str,
        *,
        include_messages: bool = False,
    ) -> dict:
        """按真实先后顺序返回逐轮步骤，普通用户仅可审阅本人会话。"""
        async with self.sessions() as db:
            row = await db.get(AgentSession, sid)
            if row is None or (user.role != "teacher_admin" and row.user_id != user.id):
                raise BusinessError(
                    404,
                    "SESSION_NOT_FOUND",
                    "会话不存在",
                )
            if include_messages and row.user_id != user.id:
                # 全局 Trace 可供审计。其他用户的正文只在有实际工单关联时开放给管理员。
                ticket_id = await db.scalar(
                    select(BizApprovalTicket.id).where(BizApprovalTicket.session_id == row.id).limit(1)
                )
                if ticket_id is None:
                    raise BusinessError(
                        403,
                        "SESSION_REVIEW_FORBIDDEN",
                        "只能审阅关联工单的其他用户对话",
                    )
            traces = await db.scalars(
                select(AgentTrace).where(AgentTrace.session_id == sid).order_by(AgentTrace.id)
            )
            fields = (
                "turn_id",
                "step_index",
                "node_name",
                "tool_name",
                "input_summary",
                "output_summary",
                "latency_ms",
                "prompt_tokens",
                "completion_tokens",
                "status",
                "error_detail",
                "created_at",
            )
            response = {
                "session_id": sid,
                "status": row.status,
                "total_prompt_tokens": row.total_prompt_tokens,
                "total_completion_tokens": row.total_completion_tokens,
                "steps": [{k: getattr(t, k) for k in fields} for t in traces],
            }
            if include_messages:
                response["messages"] = read_record(row).get("history", [])
            return response
