"""编排文档状态及 MySQL、Qdrant、BM25 的一致性。"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from qdrant_client.models import PointStruct
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient
from backend.app.db.locks import database_lock
from backend.app.db.models import KbChunk, KbDocument
from backend.app.rag.chunker import Chunk, chunk_document
from backend.app.rag.metadata import DocMetadata, infer_metadata
from backend.app.rag.parser import DocumentParseError, SourceType, parse_document
from backend.app.rag.retriever import BM25Index, retrieval_text
from backend.app.rag.storage import DocumentStorage
from backend.app.rag.vector_index import VectorIndex, Visibility

logger = logging.getLogger(__name__)
_BATCH_SIZE = 32
_WAITING_STATES = ("pending", "indexing")
_DELETE_PENDING = "文档删除未完成，请重试删除"


@asynccontextmanager
async def index_lock(
    engine: AsyncEngine,
    resource: str,
    *,
    timeout: int = 0,
) -> AsyncIterator[AsyncConnection]:
    """用 MySQL 会话锁跨进程串行化同一文档或样本导入任务。"""
    async with database_lock(
        engine,
        resource,
        "kb",
        BusinessError(409, "DOCUMENT_BUSY", "知识库当前操作正在执行，请稍后重试"),
        timeout=timeout,
    ) as connection:
        yield connection


def archive_name(document: KbDocument) -> str:
    """返回已归档原件的受控文件名，包括网页的本地文本快照。"""
    return f"web-{document.id}.txt" if document.source_type == "web_url" else document.source_uri


def _index_error(exc: Exception, step: str) -> str:
    if isinstance(exc, BusinessError):
        return str(exc.detail)
    if isinstance(exc, DocumentParseError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return "找不到归档文件，请重新上传"
    if isinstance(exc, UnicodeError):
        return "文档文本编码无效，Markdown 文件需使用 UTF-8"
    return f"{step}失败（{type(exc).__name__}）"


class DocumentIndexer:
    """按文档串行化索引更新，只有向量全部确认后才发布就绪状态。"""

    def __init__(
        self,
        engine: AsyncEngine,
        sessions: async_sessionmaker[AsyncSession],
        storage: DocumentStorage,
        model: ModelClient,
        vectors: VectorIndex,
        sparse: BM25Index,
    ) -> None:
        self._engine = engine
        self._sessions = sessions
        self._storage = storage
        self._model = model
        self._vectors = vectors
        self._sparse = sparse
        self._jobs: asyncio.Queue[int] = asyncio.Queue()

    def enqueue(self, doc_id: int) -> None:
        """将已提交的待处理记录交给后台索引任务。"""
        self._jobs.put_nowait(doc_id)

    async def _pending_ids(self) -> list[int]:
        async with self._sessions() as session:
            query = select(KbDocument.id).where(KbDocument.status.in_(_WAITING_STATES))
            return list(await session.scalars(query.order_by(KbDocument.id)))

    async def run_worker(self) -> None:
        """开机回收待处理及中断的任务，再处理当前进程接收的文档。"""
        while True:
            try:
                for doc_id in await self._pending_ids():
                    self.enqueue(doc_id)
                break
            except SQLAlchemyError as exc:
                logger.warning("知识库启动时读取待处理记录失败 (%s)", type(exc).__name__)
                await asyncio.sleep(3)

        while True:
            doc_id = await self._jobs.get()
            try:
                await self.index_document(doc_id)
            except BusinessError as exc:
                if exc.code != "DOCUMENT_BUSY":
                    logger.warning("知识库索引任务异常，文档 %s，错误 %s", doc_id, exc.code)
            except SQLAlchemyError as exc:
                logger.warning("知识库数据库暂不可用，文档 %s (%s)", doc_id, type(exc).__name__)
                await asyncio.sleep(3)
                self.enqueue(doc_id)
            finally:
                self._jobs.task_done()

    async def _write_batch(
        self,
        session: AsyncSession,
        document: KbDocument,
        chunks: list[Chunk],
        metadata: DocMetadata,
    ) -> None:
        inputs = [
            retrieval_text(document.title, chunk.section_title, chunk.content) for chunk in chunks
        ]
        vectors = await self._model.embed(inputs)
        if chunks[0].chunk_index == 0:
            await self._vectors.ensure_collection(len(vectors[0]))

        await session.execute(
            insert(KbChunk),
            [
                {
                    "doc_id": document.id,
                    "chunk_index": chunk.chunk_index,
                    "section_title": chunk.section_title,
                    "page_no": chunk.page_no,
                    "block_type": chunk.block_type,
                    "content": chunk.content,
                    "vector_point_id": chunk.vector_point_id,
                }
                for chunk in chunks
            ],
        )
        rows = list(
            await session.scalars(
                select(KbChunk)
                .where(
                    KbChunk.doc_id == document.id,
                    KbChunk.chunk_index.between(chunks[0].chunk_index, chunks[-1].chunk_index),
                )
                .order_by(KbChunk.chunk_index),
            ),
        )
        await self._vectors.upsert(
            [
                PointStruct(
                    id=row.vector_point_id,
                    vector=vector,
                    payload={
                        **metadata.model_dump(),
                        "chunk_id": row.id,
                        "doc_id": document.id,
                        "doc_title": document.title,
                        "visibility": document.visibility,
                        "section_title": row.section_title,
                        "page_no": row.page_no,
                        "block_type": row.block_type,
                    },
                )
                for row, vector in zip(rows, vectors, strict=True)
            ],
        )

    async def index_document(self, doc_id: int) -> str | None:
        """清空旧索引并重建一个待处理文档，返回最终状态。"""
        try:
            async with (
                index_lock(self._engine, f"document:{doc_id}") as connection,
                self._sessions(bind=connection) as session,
            ):
                document = await session.get(KbDocument, doc_id)
                if document is None or document.status not in _WAITING_STATES:
                    return document.status if document is not None else None

                # 先提交不可检索的状态，避免部分更新、进程退出时产生可见脏索引。
                document.status = "indexing"
                document.chunk_count = 0
                document.error_message = None
                await session.execute(delete(KbChunk).where(KbChunk.doc_id == doc_id))
                await session.commit()

                step = "清理旧向量"
                try:
                    await self._vectors.remove_document(doc_id)
                    step = "解析和切分文档"
                    path = self._storage.path(archive_name(document))
                    blocks = await asyncio.to_thread(
                        parse_document,
                        path,
                        cast(SourceType, document.source_type),
                    )
                    chunks = chunk_document(doc_id, blocks, title=document.title)
                    if not chunks:
                        raise DocumentParseError("文档没有可索引的切块")

                    step = "写入知识库索引"
                    metadata = infer_metadata(
                        document.title,
                        chunks[0].section_title,
                        chunks[0].content,
                    )
                    for start in range(0, len(chunks), _BATCH_SIZE):
                        await self._write_batch(
                            session,
                            document,
                            chunks[start:start + _BATCH_SIZE],
                            metadata,
                        )
                    document.status = "ready"
                    document.chunk_count = len(chunks)
                except Exception as exc:
                    await session.rollback()
                    detail = _index_error(exc, step)
                    try:
                        await self._vectors.remove_document(doc_id)
                    except BusinessError:
                        detail += "。向量清理待重试，可重建或删除该文档"
                    logger.warning("索引文档 %s 失败 (%s)", doc_id, type(exc).__name__)
                    await session.execute(
                        update(KbDocument)
                        .where(KbDocument.id == doc_id)
                        .values(status="failed", error_message=detail, chunk_count=0),
                    )
                    await session.commit()
                    return "failed"
                # 若提交回包丢失，保留向量，由 MySQL 的实际状态决定可见性或重跑。
                await session.commit()
                return "ready"
        finally:
            await self._sparse.invalidate()

    async def prepare_reindex(self, doc_id: int, *, visibility: Visibility | None = None) -> KbDocument:
        """重新接收已有文档，成功提交后再允许调用方调度重建。"""
        try:
            async with (
                index_lock(self._engine, f"document:{doc_id}") as connection,
                self._sessions(bind=connection) as session,
            ):
                document = await session.get(KbDocument, doc_id)
                if document is None:
                    raise BusinessError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
                if document.error_message == _DELETE_PENDING:
                    raise BusinessError(409, "DELETE_PENDING", _DELETE_PENDING)
                # 可见性和 pending 同步提交，精排只从就绪文档读取，避免旧向量载荷继续生效。
                if visibility is not None:
                    document.visibility = visibility
                document.status = "pending"
                document.error_message = None
                document.chunk_count = 0
                await session.flush()
                await session.refresh(document)
                await session.commit()
                return document
        finally:
            await self._sparse.invalidate()

    async def delete_document(self, doc_id: int) -> None:
        """同步删除向量、可控文件及 MySQL 文档，FK 级联清除切块。"""
        try:
            async with (
                index_lock(self._engine, f"document:{doc_id}") as connection,
                self._sessions(bind=connection) as session,
            ):
                document = await session.get(KbDocument, doc_id)
                if document is None:
                    raise BusinessError(404, "DOCUMENT_NOT_FOUND", "文档不存在")

                # 使用既有失败状态隔离删除中断的文档，重试仍能找到原记录。
                document.status = "failed"
                document.error_message = _DELETE_PENDING
                document.chunk_count = 0
                await session.commit()
                await self._vectors.remove_document(doc_id)
                try:
                    path = self._storage.path(archive_name(document))
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                except OSError:
                    raise BusinessError(503, "SOURCE_DELETE_FAILED", _DELETE_PENDING) from None
                await session.delete(document)
                await session.commit()
        finally:
            await self._sparse.invalidate()
