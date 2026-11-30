"""提供知识库文档创建、可见范围与原文读取服务。"""

from collections.abc import Callable
from uuid import uuid4

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import UploadFile

from backend.app.core.errors import BusinessError
from backend.app.core.web_fetch import fetch_public_notice
from backend.app.db.models import KbChunk, KbDocument, UserRole
from backend.app.rag.indexer import DocumentIndexer
from backend.app.rag.retriever import allowed_visibilities
from backend.app.rag.storage import DocumentStorage, upload_format
from backend.app.rag.vector_index import Visibility


class KnowledgeBase:
    """归档已鉴权的文档并按角色查询元数据与就绪切块。"""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage: DocumentStorage,
        indexer: DocumentIndexer,
    ) -> None:
        self._sessions = sessions
        self._storage = storage
        self._indexer = indexer

    async def register(self, document: KbDocument, archive: Callable[[int], None]) -> KbDocument:
        """在发布待处理记录前保存原件，供管理接口和样本导入共用。"""
        async with self._sessions() as session:
            session.add(document)
            await session.flush()
            await session.refresh(document)
            try:
                await run_in_threadpool(archive, document.id)
            except OSError:
                raise BusinessError(503, "ARCHIVE_UNAVAILABLE", "文档归档暂不可用") from None
            await session.commit()
        return document

    async def upload(
        self,
        uploaded: UploadFile,
        visibility: Visibility,
        uploaded_by: int,
    ) -> KbDocument:
        """接受管理员上传文件，归档后异步解析并构建索引。"""
        filename = uploaded.filename or ""
        suffix, source_type = upload_format(filename)
        if uploaded.size is not None and uploaded.size > self._storage.max_upload_bytes:
            raise BusinessError(413, "UPLOAD_TOO_LARGE", "上传文件超过大小上限")

        name = f"{uuid4().hex}{suffix}"

        def archive(_doc_id: int) -> None:
            self._storage.store_file(name, uploaded.file, source_type)

        document = await self.register(
            KbDocument(
                title=filename,
                source_type=source_type,
                source_uri=name,
                visibility=visibility,
                uploaded_by=uploaded_by,
            ),
            archive,
        )
        self._indexer.enqueue(document.id)
        return document

    async def import_url(self, url: str, visibility: Visibility, uploaded_by: int) -> KbDocument:
        """安全抓取公开网页并归档正文，随后异步构建索引。"""
        notice = await fetch_public_notice(url)

        def archive(doc_id: int) -> None:
            self._storage.store_web(doc_id, notice.text)

        document = await self.register(
            KbDocument(
                title=notice.title,
                source_type="web_url",
                source_uri=notice.source_url,
                visibility=visibility,
                uploaded_by=uploaded_by,
            ),
            archive,
        )
        self._indexer.enqueue(document.id)
        return document

    async def list_documents(self, role: UserRole) -> list[KbDocument]:
        """按调用者权限返回文档状态和可见范围。"""
        async with self._sessions() as session:
            query = select(KbDocument).where(KbDocument.visibility.in_(allowed_visibilities(role)))
            return list(await session.scalars(query.order_by(KbDocument.id.desc())))

    async def read_chunks(self, doc_id: int, role: UserRole) -> list[KbChunk]:
        """只读取当前角色可见且已就绪的文档切块，隐藏不可见文档的存在。"""
        visible = (KbDocument.id == doc_id) & KbDocument.visibility.in_(allowed_visibilities(role))
        async with self._sessions() as session:
            status = await session.scalar(select(KbDocument.status).where(visible))
            if status is None:
                raise BusinessError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
            if status != "ready":
                return []
            query = (
                select(KbChunk)
                .join(KbDocument)
                .where(visible, KbDocument.status == "ready")
                .order_by(KbChunk.chunk_index)
            )
            return list(await session.scalars(query))
