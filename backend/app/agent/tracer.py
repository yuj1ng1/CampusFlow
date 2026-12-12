"""按节点写入结构化审计摘要并原子累加真实模型用量。"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from langgraph.errors import GraphInterrupt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.agent.state import AgentState
from backend.app.core.errors import BusinessError
from backend.app.db.models import AgentSession, AgentTrace

_SECRET = re.compile(
    r"(?i)\bBearer\s+\S+|\beyJ[\w-]+\.[\w-]+\.[\w-]+|\bsk-[\w-]+|"
    r"""(?:authorization|[\w-]*(?:api[_-]?key|token|password|secret))["']?\s*[:=]\s*["']?[^\s,"'}]+"""
)


def redact(value: str) -> str:
    """掩码常见凭据；审计字段仅保留有限的业务摘要。"""
    value = re.sub(
        r"(?i)\bBearer\s+[^\s,\"'}]+",
        "[已脱敏]",
        value,
    )
    return _SECRET.sub("[已脱敏]", value)[:512]


def redact_question(value: str) -> str:
    """审计与进度摘要不保留网址中的私有参数、学号和长数字标识。"""
    value = re.sub(r"https?://[^\s，。！？、]+", "[链接]", value, flags=re.IGNORECASE)
    return redact(re.sub(r"(?<!\d)\d{6,}(?!\d)", "[已脱敏]", value))


@dataclass
class Span:
    """记录公开步骤类型、摘要和厂商实际报告的用量。"""

    tool: str | None = None
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    status: str = "success"
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model_called: bool = False

    def use(self, usage: Any) -> None:
        """兼容 SDK usage 和流式汇总结构。"""
        self.model_called = True
        if usage:
            values = usage if isinstance(usage, dict) else usage.model_dump()
            self.prompt_tokens += int(values.get("prompt_tokens") or 0)
            self.completion_tokens += int(values.get("completion_tokens") or 0)


class Tracer:
    """会话行锁串行化步序与累计 Token 更新，避免会话统计丢失。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @asynccontextmanager
    async def step(
        self,
        state: AgentState,
        node: str,
    ) -> AsyncIterator[Span]:
        span = Span()
        started = monotonic()
        try:
            yield span
        except GraphInterrupt:
            span.status = "interrupted"
            raise
        except Exception as exc:
            span.status = "error"
            span.error = exc.detail if isinstance(exc, BusinessError) else "节点执行暂时失败"
            raise
        finally:
            latency = round((monotonic() - started) * 1000)
            async with self.sessions.begin() as db:
                session = await db.get(
                    AgentSession,
                    state["session_id"],
                    with_for_update=True,
                )
                last = await db.scalar(
                    select(func.max(AgentTrace.step_index)).where(
                        AgentTrace.session_id == session.id,
                        AgentTrace.turn_id == state["turn_id"],
                    )
                )
                db.add(
                    AgentTrace(
                        session_id=session.id,
                        turn_id=state["turn_id"],
                        step_index=(last or 0) + 1,
                        node_name=node,
                        tool_name=span.tool,
                        input_summary=span.inputs,
                        output_summary=span.outputs,
                        latency_ms=latency,
                        prompt_tokens=span.prompt_tokens,
                        completion_tokens=span.completion_tokens,
                        status=span.status,
                        error_detail=redact(span.error) if span.error else None,
                    )
                )
                session.total_prompt_tokens += span.prompt_tokens
                session.total_completion_tokens += span.completion_tokens
