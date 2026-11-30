"""创建异步 MySQL 引擎并为每个请求隔离数据库会话。"""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine


def build_engine(mysql_dsn: str) -> AsyncEngine:
    """建立异步连接池，回收失效连接并隐藏 SQL 参数。"""
    return create_async_engine(
        mysql_dsn,
        pool_pre_ping=True,
        pool_timeout=5,
        connect_args={"connect_timeout": 3, "charset": "utf8mb4"},
        hide_parameters=True,
    )


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """提供单次请求的会话，关闭时回滚未提交事务并释放连接。"""
    async with request.app.state.session_factory() as session:
        yield session
