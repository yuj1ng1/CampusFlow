"""面向当前用户的 SSE 对话和历史会话入口。"""

import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.app.agent.services import AgentServices
from backend.app.api.v1.agent_schemas import ChatHistory
from backend.app.core.security import get_current_user
from backend.app.db.models import SysUser

router = APIRouter(prefix="/api/v1/chat", tags=["对话"])


class ChatRequest(BaseModel):
    """首次发送 query，续聊携带原 session_id。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )


def get_agent(request: Request) -> AgentServices:
    """取得本应用生命周期内的状态机与连接资源。"""
    return request.app.state.agent


Agent = Annotated[AgentServices, Depends(get_agent)]
User = Annotated[SysUser, Depends(get_current_user)]


@router.post(
    "/stream",
    responses={200: {"content": {"text/event-stream": {}}}},
    response_class=StreamingResponse,
)
async def chat_stream(
    payload: ChatRequest,
    user: User,
    agent: Agent,
) -> StreamingResponse:
    """确认归属与并发状态后建立 UTF-8 事件流。"""
    stream = await agent.open_turn(
        user,
        payload.query,
        payload.session_id,
    )

    async def frames() -> AsyncIterator[str]:
        async for event, data in stream:
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions", response_model=list[ChatHistory])
async def sessions(user: User, agent: Agent) -> list[dict]:
    """返回当前登录用户的会话。"""
    return await agent.history(user)
