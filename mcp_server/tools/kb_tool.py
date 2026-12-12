"""复用知识库的授权预过滤、混合精排和切片溯源。"""

from typing import Any

from backend.app.core.mcp_contract import SearchInput
from backend.app.rag.retriever import HybridRetriever


async def search_policy_kb(args: SearchInput, retriever: HybridRetriever) -> dict[str, Any]:
    """返回数据库当前角色可见的政策切片及页码。"""
    hits = await retriever.search(
        args.query,
        args.user_role,
        top_k=args.top_k,
        filters=args.filters,
    )
    return {"items": [hit.model_dump() for hit in hits]}
