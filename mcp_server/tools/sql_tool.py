"""在带服务器时间预算的只读事务中执行审核过的教务查询。"""

import asyncio
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SqlInput
from mcp_server.security import prepare_query


async def query_student_academic_sql(
    args: SqlInput,
    sessions: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """只执行 AST 生成的参数化 SQL，超时、字段错误和拒绝分别处理。"""
    query = prepare_query(
        args.sql,
        args.user_role,
        args.user_student_no,
    )
    try:
        async with asyncio.timeout(3), sessions() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            result = await db.execute(text(query.statement), query.parameters)
            return {
                "columns": list(result.keys()),
                "rows": jsonable_encoder([list(r) for r in result]),
            }
    except TimeoutError:
        raise BusinessError(
            504,
            "SQL_TIMEOUT",
            "只读查询超过 3 秒预算",
        ) from None
    except DBAPIError as exc:
        errno = exc.orig.args[0] if exc.orig and exc.orig.args else None
        if errno in {3024, 1317}:
            raise BusinessError(
                504,
                "SQL_TIMEOUT",
                "只读查询超过执行预算",
            ) from None
        if errno in {1052, 1054, 1055, 1064, 1111, 1140}:
            raise BusinessError(
                422,
                "SQL_INVALID",
                "字段、聚合或语法有误，请核对教务表结构",
            ) from None
        raise BusinessError(
            503,
            "SQL_UNAVAILABLE",
            "教务只读查询暂不可用",
        ) from None
