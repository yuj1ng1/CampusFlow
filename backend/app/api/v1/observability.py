"""按会话归属提供节点步骤与 Token 统计。"""

from typing import Annotated

from fastapi import APIRouter, Path

from backend.app.api.v1.agent_schemas import TraceResponse
from backend.app.api.v1.chat import Agent, User

router = APIRouter(prefix="/api/v1/traces", tags=["执行轨迹"])


@router.get("/{session_id}", response_model=TraceResponse)
async def traces(
    session_id: Annotated[str, Path(min_length=1, max_length=64)],
    user: User,
    agent: Agent,
) -> dict:
    """管理员可审阅全部会话，学生仅可审阅本人步骤。"""
    return await agent.traces(user, session_id)
