"""通过官方 MCP 客户端发起有期限、按工具签名的独立 HTTP 调用。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from backend.app.agent.state import AgentState
from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL, CallGrant, sign_grant
from backend.app.core.network import is_transient_status, retry_transient


def _transient(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return all(_transient(child) for child in exc.exceptions)
    if isinstance(exc, httpx.HTTPStatusError):
        return is_transient_status(exc.response.status_code)
    return isinstance(exc, (httpx.TransportError, TimeoutError))


class MCPClient:
    """隔离各调用的身份头与 SDK 会话，取消或超时时关闭传输。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @asynccontextmanager
    async def connect(self, grant: CallGrant) -> AsyncIterator[ClientSession]:
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer " + sign_grant(grant, self.settings)},
            trust_env=False,
            follow_redirects=False,
            timeout=self.settings.mcp_tool_timeout_seconds,
        ) as http:
            async with streamable_http_client(
                str(self.settings.mcp_server_url), http_client=http
            ) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    yield session

    async def call(
        self,
        state: AgentState,
        name: str,
        arguments: dict[str, Any],
        *,
        phase: str = "read",
    ) -> dict:
        """丢弃模型的身份字段；工具级权限和审批凭据只从后端状态取得。"""
        args = {k: v for k, v in arguments.items() if k not in {"user_role", "user_student_no"}}
        if name in {SEARCH, SQL}:
            args["user_role"] = state["user_role"]
        if name == SQL:
            args["user_student_no"] = state["user_student_no"]
        decision = state.get("hitl_decision") or {}
        grant = CallGrant(
            user_id=state["user_id"],
            session_id=state["session_id"],
            turn_id=state["turn_id"],
            tool=name,
            phase=phase,
            ticket_id=state.get("hitl_ticket_id"),
            reviewer_id=decision.get("reviewer_id") if phase == "resolve" else None,
        )

        async def invoke() -> CallToolResult:
            async with self.connect(grant) as session:
                return await session.call_tool(name, args)

        try:
            async with asyncio.timeout(self.settings.mcp_tool_timeout_seconds):
                result = await retry_transient(invoke, _transient)
        except TimeoutError:
            raise BusinessError(
                504,
                "MCP_TIMEOUT",
                "教务工具调用超时",
            ) from None
        except Exception:
            # SDK 关闭任务组时可能包装 HTTP 异常，内部请求头不能进入公开错误。
            raise BusinessError(
                503,
                "MCP_UNAVAILABLE",
                "无法连接教务工具服务",
            ) from None
        data = result.structuredContent or {}
        if result.isError:
            raise BusinessError(
                422,
                data.get("code", "TOOL_FAILED"),
                data.get("message", "工具调用失败"),
            )
        return data
