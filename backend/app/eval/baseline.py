"""从归档原件提取普通文本，按固定字符数创建每批独立的 V0 向量集合。"""

import asyncio
import hashlib
import hmac
import re
from collections.abc import Iterator
from pathlib import Path
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.text.paragraph import Paragraph
from qdrant_client import models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.models import KbDocument, UserRole
from backend.app.eval.metrics import Passage
from backend.app.rag.indexer import archive_name
from backend.app.rag.retriever import allowed_visibilities
from backend.app.rag.services import RagServices

WINDOW = 600


def plain_pages(path: Path, kind: str) -> list[tuple[int | None, str]]:
    """从 PDF 直接读字、从 Word 按流读取，表格行列无特殊切分待遇。"""
    if kind == "pdf":
        with pdfplumber.open(path) as doc:
            return [(page.page_number, page.extract_text() or "") for page in doc.pages]
    if kind == "docx":
        with ZipFile(path) as archive:
            if sum(f.file_size for f in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError("DOCX 展开后超过归档限制")
        lines = []
        for item in Document(path).iter_inner_content():
            if isinstance(item, Paragraph):
                lines.append(item.text)
            else:
                lines.extend(" ".join(cell.text for cell in row.cells) for row in item.rows)
        return [(None, "\n".join(lines))]
    text = path.read_text(encoding="utf-8-sig")
    if kind == "markdown":
        text = re.sub(
            r"(?m)^\s*\|[\s|:-]+\|\s*$",
            "",
            text,
        )
        text = text.replace("|", " ").replace("**", "")
    return [(None, text)]


def windows(pages: list[tuple[int | None, str]]) -> Iterator[list[tuple[int | None, str]]]:
    """连续切满 600 字再开新窗，跨页只记录来源，页、标题与表格均不触发分段。"""
    parts: list[tuple[int | None, str]] = []
    used = 0
    for index, (page, text) in enumerate(pages):
        remaining = text + ("\n" if index + 1 < len(pages) else "")
        while remaining:
            size = min(WINDOW - used, len(remaining))
            parts.append((page, remaining[:size]))
            remaining = remaining[size:]
            used += size
            if used == WINDOW:
                yield parts
                parts, used = [], 0
    if parts:
        yield parts


class BaselineIndex:
    """集合名从部署密钥及批次号派生，任何写入与清理均检查正式集合名。"""

    def __init__(
        self,
        cfg: Settings,
        sessions: async_sessionmaker[AsyncSession],
        rag: RagServices,
        run_id: int,
    ) -> None:
        tag = hmac.new(
            cfg.jwt_secret_key.get_secret_value().encode(),
            f"eval-v0:{cfg.kb_qdrant_collection}:{run_id}".encode(),
            hashlib.sha256,
        )
        self.name = f"campusflow_eval_v0_naive_{run_id}_{tag.hexdigest()[:16]}"
        if self.name == cfg.kb_qdrant_collection:
            raise ValueError("评测集合必须独立")
        self.sessions = sessions
        self.rag = rag
        self.passages: dict[int, tuple[int, Passage]] = {}

    async def drop(self) -> None:
        """只回收本批的评测集合，重复调用可安全结束。"""
        if await self.rag.qdrant.collection_exists(self.name):
            await self.rag.qdrant.delete_collection(self.name)

    async def prepare(self) -> None:
        """从就绪归档构建独立索引；写入异常由批次清理流程回收。"""
        async with self.sessions() as db:
            docs = (
                await db.scalars(
                    select(KbDocument).where(KbDocument.status == "ready").order_by(KbDocument.id)
                )
            ).all()
        for doc in docs:
            path = self.rag.storage.path(archive_name(doc))
            pages = await asyncio.to_thread(
                plain_pages,
                path,
                doc.source_type,
            )
            for pieces in windows(pages):
                index = len(self.passages) + 1
                self.passages[index] = (
                    doc.id,
                    Passage(
                        -index,
                        doc.title,
                        pieces,
                    ),
                )
        if not self.passages:
            raise BusinessError(
                409,
                "EMPTY_EVAL_CORPUS",
                "没有可供评测的就绪原件",
            )
        indexed = list(self.passages.items())
        for start in range(
            0,
            len(indexed),
            16,
        ):
            batch = indexed[start : start + 16]
            vectors = await self.rag.model.embed([p.content for _, (_, p) in batch])
            if start == 0:
                await self.rag.qdrant.create_collection(
                    collection_name=self.name,
                    vectors_config=models.VectorParams(
                        size=len(vectors[0]), distance=models.Distance.COSINE
                    ),
                )
            points = [
                models.PointStruct(
                    id=key,
                    vector=vector,
                    payload={"doc_id": doc_id},
                )
                for (key, (doc_id, _)), vector in zip(
                    batch,
                    vectors,
                    strict=True,
                )
            ]
            await self.rag.qdrant.upsert(
                collection_name=self.name,
                points=points,
                wait=True,
            )

    async def _visible(self, role: UserRole) -> set[int]:
        async with self.sessions() as db:
            rows = await db.scalars(
                select(KbDocument.id).where(
                    KbDocument.status == "ready",
                    KbDocument.visibility.in_(allowed_visibilities(role)),
                )
            )
            return set(rows)

    async def search(
        self,
        question: str,
        role: UserRole,
    ) -> list[Passage]:
        """对就绪和角色可见的文档预过滤，直接取余弦 Top-5。"""
        allowed = await self._visible(role)
        if not allowed:
            return []
        (vector,) = await self.rag.model.embed([question])
        results = await self.rag.qdrant.query_points(
            collection_name=self.name,
            query=vector,
            query_filter=models.Filter(
                must=[
                    models.FieldCondition(key="doc_id", match=models.MatchAny(any=sorted(allowed)))
                ]
            ),
            limit=5,
            with_payload=False,
        )
        live = await self._visible(role)
        return [self.passages[p.id][1] for p in results.points if self.passages[p.id][0] in live]
