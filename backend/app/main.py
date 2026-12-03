"""FastAPI 应用工厂、知识库生命周期和基础设施就绪检查。"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from starlette.exceptions import HTTPException

from backend.app.agent.services import AgentServices
from backend.app.api.v1.auth import router as auth_router
from backend.app.api.v1.chat import router as chat_router
from backend.app.api.v1.kb import router as kb_router
from backend.app.api.v1.observability import router as traces_router
from backend.app.api.v1.observability import admin_router as eval_router
from backend.app.api.v1.tickets import router as tickets_router
from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError, ErrorResponse
from backend.app.db.session import build_engine
from backend.app.eval.runner import EvalRunner
from backend.app.rag.services import open_rag_services

logger = logging.getLogger(__name__)


async def _mysql_ready(engine: AsyncEngine) -> bool:
    try:
        async with asyncio.timeout(3), engine.connect() as connection:
            await connection.execute(text("SELECT 1 FROM sys_users LIMIT 0"))
    except (SQLAlchemyError, TimeoutError):
        return False
    return True


async def _qdrant_ready(client: httpx.AsyncClient) -> bool:
    try:
        async with asyncio.timeout(3):
            response = await client.get("/readyz")
    except (httpx.RequestError, TimeoutError):
        return False
    return response.status_code == 200


def create_app(settings: Settings | None = None) -> FastAPI:
    """配置 HTTP 接口、CORS 与连接资源的启动和释放。"""
    config = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(config.mysql_dsn.get_secret_value())
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with (
                httpx.AsyncClient(base_url=str(config.qdrant_url), trust_env=False) as qdrant,
                open_rag_services(config, engine, sessions) as rag,
            ):
                application.state.mysql_engine = engine
                application.state.session_factory = sessions
                application.state.qdrant = qdrant
                application.state.rag = rag
                agent = AgentServices(config, engine, sessions, rag.model)
                application.state.agent = agent
                evaluation = EvalRunner(config, engine, sessions, rag)
                application.state.eval_runner = evaluation
                evaluation.start()
                agent.start()
                worker = asyncio.create_task(rag.indexer.run_worker())
                try:
                    yield
                finally:
                    await evaluation.close()
                    await agent.close()
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
        finally:
            await engine.dispose()

    app = FastAPI(title="CampusFlow", lifespan=lifespan)
    app.state.settings = config
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(auth_router)
    app.include_router(kb_router)
    app.include_router(chat_router)
    app.include_router(tickets_router)
    app.include_router(traces_router)
    app.include_router(eval_router)

    @app.exception_handler(HTTPException)
    async def handle_http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        code, message = {
            404: ("NOT_FOUND", "请求的接口不存在"),
            405: ("METHOD_NOT_ALLOWED", "接口不支持该请求方法"),
        }.get(exc.status_code, ("HTTP_ERROR", "请求失败"))
        if isinstance(exc, BusinessError):
            code, message = exc.code, exc.detail
        return JSONResponse(
            ErrorResponse(code=code, message=message).model_dump(),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request,
        _exc: RequestValidationError,
    ) -> JSONResponse:
        # FastAPI 的原始校验明细可能包含登录输入，因此只返回公开错误说明。
        return JSONResponse(
            ErrorResponse(code="INVALID_REQUEST", message="请求参数格式有误").model_dump(),
            status_code=422,
        )

    @app.exception_handler(SQLAlchemyError)
    async def handle_database_error(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("数据库操作失败 (%s)", type(exc).__name__)
        return JSONResponse(
            ErrorResponse(code="DATABASE_UNAVAILABLE", message="数据库暂时不可用").model_dump(),
            status_code=503,
        )

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        """同时探测 MySQL 认证表和 Qdrant 就绪状态。"""
        mysql_ok, qdrant_ok = await asyncio.gather(
            _mysql_ready(request.app.state.mysql_engine),
            _qdrant_ready(request.app.state.qdrant),
        )
        ready = mysql_ok and qdrant_ok
        return JSONResponse(
            {
                "status": "ok" if ready else "unavailable",
                "mysql": "ok" if mysql_ok else "unavailable",
                "qdrant": "ok" if qdrant_ok else "unavailable",
            },
            status_code=200 if ready else 503,
        )

    return app
