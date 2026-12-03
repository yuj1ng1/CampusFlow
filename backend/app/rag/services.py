"""统一组装知识库 API、样本脚本和后续工具使用的 RAG 服务。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.core.config import Settings
from backend.app.core.llm_client import ModelClient
from backend.app.rag.documents import KnowledgeBase
from backend.app.rag.indexer import DocumentIndexer
from backend.app.rag.retriever import BM25Index, HybridRetriever
from backend.app.rag.storage import DocumentStorage
from backend.app.rag.vector_index import VectorIndex


@dataclass(frozen=True, slots=True)
class RagServices:
    """共享同一套归档目录、索引缓存、模型和检索连接。"""

    storage: DocumentStorage
    qdrant: AsyncQdrantClient
    model: ModelClient
    documents: KnowledgeBase
    indexer: DocumentIndexer
    sparse: BM25Index
    retriever: HybridRetriever


@asynccontextmanager
async def open_rag_services(
    settings: Settings,
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[RagServices]:
    """按应用生命周期管理模型与 Qdrant 客户端，不在初始化时发送模型请求。"""
    qdrant = AsyncQdrantClient(
        url=str(settings.qdrant_url),
        timeout=8,
        trust_env=False,
        check_compatibility=False,
    )
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
            model = ModelClient(settings, http)
            active_model = (
                settings.ollama_embedding_model
                if settings.llm_provider == "ollama"
                else settings.embedding_model
            )
            vectors = VectorIndex(
                qdrant,
                settings.kb_qdrant_collection,
                f"{settings.llm_provider}/{active_model}",
            )
            storage = DocumentStorage(settings.kb_upload_dir, settings.kb_max_upload_bytes)
            sparse = BM25Index(sessions)
            indexer = DocumentIndexer(
                engine,
                sessions,
                storage,
                model,
                vectors,
                sparse,
            )
            yield RagServices(
                storage=storage,
                qdrant=qdrant,
                model=model,
                documents=KnowledgeBase(sessions, storage, indexer),
                indexer=indexer,
                sparse=sparse,
                retriever=HybridRetriever(
                    sessions,
                    sparse,
                    vectors,
                    model,
                ),
            )
    finally:
        await qdrant.close()
