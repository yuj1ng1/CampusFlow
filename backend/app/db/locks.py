"""为索引、对话和审批提供跨进程资源锁。"""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.app.core.errors import BusinessError


@asynccontextmanager
async def database_lock(
    engine: AsyncEngine,
    resource: str,
    namespace: str,
    busy: BusinessError,
    *,
    timeout: int = 0,
) -> AsyncIterator[AsyncConnection]:
    """用 MySQL 命名锁跨进程串行化同一资源的操作。"""
    identity = f"{engine.url.database}:{resource}"
    prefix = f"campusflow.{namespace}."
    # MySQL 命名锁最多 64 个字符；保留既有 KB 锁名并给较长的命名空间留出空间。
    key = prefix + hashlib.sha256(identity.encode()).hexdigest()[: min(48, 64 - len(prefix))]
    async with engine.connect() as connection:
        acquired = await connection.scalar(select(func.get_lock(key, timeout)))
        if acquired != 1:
            raise busy
        try:
            await connection.commit()
            yield connection
        finally:
            # 会话锁在提交后仍有效，归还连接池前必须显式释放。
            try:
                if not connection.invalidated:
                    await connection.rollback()
                    released = await connection.scalar(select(func.release_lock(key)))
                    if released != 1:
                        await connection.invalidate()
            except BaseException:
                await connection.invalidate()
                raise
