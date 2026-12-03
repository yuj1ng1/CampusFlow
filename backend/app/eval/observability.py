"""按北京时间聚合七个自然日的真实会话调用、节点用量与工具执行。"""

from datetime import datetime, time, timedelta

from sqlalchemy import and_, case, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import AgentSession, AgentTrace


async def weekly_metrics(sessions: async_sessionmaker[AsyncSession]) -> dict:
    """调用按轮次起始日归属，Token 和工具按节点发生日归属；空日补齐。"""
    async with sessions() as db:
        db_now, utc_now = (await db.execute(select(func.now(), func.utc_timestamp()))).one()
        shift = timedelta(hours=8) - (db_now - utc_now)
        last = (db_now + shift).date()
        first = last - timedelta(days=6)
        start = datetime.combine(first, time.min) - shift
        end = start + timedelta(days=7)

        def day(column):
            return func.date(
                func.timestampadd(
                    literal_column("SECOND"),
                    int(shift.total_seconds()),
                    column,
                )
            )

        # 冻结表没有 SSE 墙钟总时长。累计轮内节点实际执行时间，人工挂起等待不计入。
        starts = (
            select(
                AgentTrace.session_id,
                AgentTrace.turn_id,
                day(AgentTrace.created_at).label("day"),
            )
            .join(AgentSession, AgentSession.id == AgentTrace.session_id)
            .where(
                AgentTrace.step_index == 1,
                AgentTrace.created_at >= start,
                AgentTrace.created_at < end,
            )
            .subquery()
        )
        turns = (
            select(starts.c.day, func.sum(AgentTrace.latency_ms).label("elapsed"))
            .join(
                starts,
                and_(
                    AgentTrace.session_id == starts.c.session_id,
                    AgentTrace.turn_id == starts.c.turn_id,
                ),
            )
            .group_by(
                starts.c.day,
                starts.c.session_id,
                starts.c.turn_id,
            )
            .subquery()
        )
        times = (
            await db.execute(
                select(
                    turns.c.day,
                    func.count(),
                    func.sum(turns.c.elapsed),
                ).group_by(turns.c.day)
            )
        ).all()
        tool = and_(
            AgentTrace.node_name == "tool_executor",
            AgentTrace.tool_name.is_not(None),
            AgentTrace.status.in_(["success", "error"]),
        )
        trace_day = day(AgentTrace.created_at)
        usage = (
            await db.execute(
                select(
                    trace_day,
                    func.sum(AgentTrace.prompt_tokens),
                    func.sum(AgentTrace.completion_tokens),
                    func.sum(case((tool, 1), else_=0)),
                    func.sum(case((and_(tool, AgentTrace.status == "success"), 1), else_=0)),
                )
                .join(AgentSession, AgentSession.id == AgentTrace.session_id)
                .where(AgentTrace.created_at >= start, AgentTrace.created_at < end)
                .group_by(trace_day)
            )
        ).all()
        session_day = day(AgentSession.created_at)
        sessions_by_day = dict(
            (
                await db.execute(
                    select(session_day, func.count())
                    .where(AgentSession.created_at >= start, AgentSession.created_at < end)
                    .group_by(session_day)
                )
            ).all()
        )

    dates = {
        (first + timedelta(days=i)).isoformat(): {
            "session_count": 0,
            "call_count": 0,
            "latency_sum_ms": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "tool_calls": 0,
            "tool_successes": 0,
        }
        for i in range(7)
    }
    for date, count in sessions_by_day.items():
        dates[str(date)]["session_count"] = int(count)
    for date, count, elapsed in times:
        dates[str(date)].update(call_count=int(count), latency_sum_ms=int(elapsed))
    for date, prompt, completion, count, success in usage:
        dates[str(date)].update(
            prompt_tokens=int(prompt),
            completion_tokens=int(completion),
            tool_calls=int(count),
            tool_successes=int(success),
        )
    total = {k: sum(row[k] for row in dates.values()) for k in next(iter(dates.values()))}
    for row in [*dates.values(), total]:
        elapsed = row.pop("latency_sum_ms")
        row["avg_latency_ms"] = round(elapsed / row["call_count"], 2) if row["call_count"] else None
        row["tool_success_rate"] = (
            round(row["tool_successes"] / row["tool_calls"], 4) if row["tool_calls"] else None
        )
    return {
        "timezone": "Asia/Shanghai",
        "from": first,
        "to": last,
        "latency_basis": "sum_node_latency_per_turn",
        "totals": total,
        "days": [{"date": date, **row} for date, row in dates.items()],
    }
