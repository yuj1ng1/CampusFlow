"""对调用方明确判定的瞬时网络错误执行有限退避。"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


def is_transient_status(status: int) -> bool:
    """标识可在只读请求中重试的 HTTP 服务状态。"""
    return status in {408, 429, 500, 502, 503, 504}


async def retry_transient(
    operation: Callable[[], Awaitable[T]],
    is_transient: Callable[[Exception], bool],
) -> T:
    """在上层超时预算内最多重试两次，任务取消时立即停止。"""
    for delay in (0.25, 0.5):
        try:
            return await operation()
        except Exception as exc:
            if not is_transient(exc):
                raise
            await asyncio.sleep(delay)
    return await operation()
