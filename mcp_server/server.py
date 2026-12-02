"""以官方 MCP SDK 的无状态 Streamable HTTP 传输发布四个教务工具。"""

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL, WEB, TOOL_INPUTS, read_grant
from backend.app.db.models import SysUser
from backend.app.db.session import build_engine
from backend.app.rag.services import open_rag_services
from mcp_server.tools.kb_tool import search_policy_kb
from mcp_server.tools.sql_tool import query_student_academic_sql
from mcp_server.tools.ticket_tool import submit_approval_ticket
from mcp_server.tools.web_tool import fetch_university_notice

logger = logging.getLogger(__name__)


def create_server(settings: Settings | None = None) -> Starlette:
    """初始化共享连接和 MCP 注册表，逐次验证后端签名与数据库当前身份。"""
    config = settings or Settings()
    server = Server("CampusFlow")
    manager = StreamableHTTPSessionManager(
        server,
        stateless=True,
        json_response=True,
        max_request_body_size=128 * 1024,
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=name,
                description=schema.__doc__,
                inputSchema=schema.model_json_schema(),
            )
            for name, schema in TOOL_INPUTS.items()
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        try:
            grant = server.request_context.request.state.grant
            if grant.tool != name or name not in TOOL_INPUTS:
                raise BusinessError(
                    403,
                    "MCP_FORBIDDEN",
                    "工具与调用授权不匹配",
                )
            args = TOOL_INPUTS[name].model_validate(arguments)
            async with app.state.sessions() as db:
                user = await db.get(SysUser, grant.user_id)
                if user is None:
                    raise BusinessError(
                        403,
                        "MCP_FORBIDDEN",
                        "当前用户已失效",
                    )
                if name in {SEARCH, SQL} and args.user_role != user.role:
                    raise BusinessError(
                        403,
                        "MCP_FORBIDDEN",
                        "角色与已鉴权身份不匹配",
                    )
                if name == SQL and args.user_student_no != user.student_no:
                    raise BusinessError(
                        403,
                        "MCP_FORBIDDEN",
                        "绑定学号与已鉴权身份不匹配",
                    )
            if name == SEARCH:
                result = await search_policy_kb(args, app.state.rag.retriever)
            elif name == SQL:
                result = await query_student_academic_sql(args, app.state.sessions)
            elif name == WEB:
                result = await fetch_university_notice(args)
            else:
                result = await submit_approval_ticket(
                    args,
                    grant,
                    app.state.sessions,
                )
            return _result(result, False)
        except ValidationError:
            return _result({"code": "INVALID_TOOL_INPUT", "message": "工具参数格式有误"}, True)
        except BusinessError as exc:
            return _result({"code": exc.code, "message": exc.detail}, True)
        except Exception as exc:
            logger.error("工具执行失败 (%s)", type(exc).__name__)
            return _result({"code": "TOOL_UNAVAILABLE", "message": "教务工具暂不可用"}, True)

    class Endpoint:
        async def __call__(
            self,
            scope: Scope,
            receive: Receive,
            send: Send,
        ) -> None:
            request = Request(scope)
            try:
                request.state.grant = read_grant(request.headers.get("authorization", ""), config)
            except BusinessError as exc:
                response = JSONResponse({"code": exc.code, "message": exc.detail}, status_code=401)
                await response(
                    scope,
                    receive,
                    send,
                )
                return
            await manager.handle_request(
                scope,
                receive,
                send,
            )

    @asynccontextmanager
    async def lifespan(application: Starlette) -> AsyncIterator[None]:
        engine = build_engine(config.mysql_dsn.get_secret_value())
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with (
                open_rag_services(
                    config,
                    engine,
                    sessions,
                ) as rag,
                manager.run(),
            ):
                application.state.sessions = sessions
                application.state.rag = rag
                yield
        finally:
            await engine.dispose()

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app = Starlette(
        routes=[
            Route(
                "/mcp",
                Endpoint(),
                methods=["POST", "GET", "DELETE"],
            ),
            Route("/health", health),
        ],
        lifespan=lifespan,
    )
    return app


def _result(data: dict[str, Any], error: bool) -> types.CallToolResult:
    return types.CallToolResult(
        structuredContent=data,
        content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        isError=error,
    )


if __name__ == "__main__":
    uvicorn.run(
        "mcp_server.server:create_server",
        factory=True,
        host="0.0.0.0",
        port=8001,
    )
