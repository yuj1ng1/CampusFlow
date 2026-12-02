"""复用逐跳校验与地址固定的公开网页抓取。"""

from dataclasses import asdict

from backend.app.core.mcp_contract import WebInput
from mcp_server.security import fetch_public_notice


async def fetch_university_notice(args: WebInput) -> dict[str, str]:
    """在统一的 8 秒预算内返回至多 4000 字公开正文。"""
    return asdict(await fetch_public_notice(args.url))
