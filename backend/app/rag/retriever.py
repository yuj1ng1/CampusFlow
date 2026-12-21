"""在 MySQL 授权范围内融合中文关键词召回、向量召回与精排。"""

import asyncio
import unicodedata
from dataclasses import dataclass
from typing import Literal

import jieba
from pydantic import BaseModel
from rank_bm25 import BM25Okapi
from sqlalchemy import ColumnElement, and_, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient
from backend.app.core.mcp_contract import SearchFilters
from backend.app.db.models import KbChunk, KbDocument, UserRole
from backend.app.rag.chunker import retrieval_prefix
from backend.app.rag.evidence import (
    RerankPassage,
    clause_query,
    continues_heading,
    focus_rows,
    is_heading,
    prefer_matching_row,
)
from backend.app.rag.metadata import DocMetadata, candidate_ids, infer_metadata
from backend.app.rag.parser import BlockType
from backend.app.rag.vector_index import RECALL_LIMIT, VectorIndex, Visibility

SearchStrategy = Literal["hybrid_rerank", "hybrid_no_rerank", "naive_vector"]
_RRF_LIMIT = 15
_RRF_K = 60
_RERANK_LIMIT = 5
_SNIPPET_LENGTH = 240
# 低分只触发一次扩召，不把精排分数当成拒答依据。
_MIN_SCOPED_SCORE = 0.15


def allowed_visibilities(user_role: UserRole) -> tuple[Visibility, ...]:
    """从已验证身份的角色推导可见范围，未知角色按无权限处理。"""
    if user_role == "student":
        return ("public",)
    if user_role == "teacher_admin":
        return ("public", "admin_only")
    raise BusinessError(403, "FORBIDDEN", "当前角色无权访问知识库")


def _ready_documents(user_role: UserRole) -> ColumnElement[bool]:
    return (KbDocument.status == "ready") & KbDocument.visibility.in_(allowed_visibilities(user_role))


def retrieval_text(title: str, section: str | None, content: str) -> str:
    """让正文与表格均携带标题和章节上下文参与召回。"""
    return "\n".join((*retrieval_prefix(title, section), content))


def _tokenize(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return [word for word in jieba.cut_for_search(normalized) if any(map(str.isalnum, word))]


@dataclass(frozen=True, slots=True)
class _SparseSnapshot:
    chunk_ids: tuple[int, ...]
    ranker: BM25Okapi | None
    doc_ids: tuple[int, ...]

    @classmethod
    def build(
        cls,
        chunk_ids: tuple[int, ...],
        texts: list[str],
        doc_ids: tuple[int, ...] = (),
    ) -> "_SparseSnapshot":
        tokens = [_tokenize(text) for text in texts]
        return cls(
            chunk_ids,
            BM25Okapi(tokens) if any(tokens) else None,
            doc_ids,
        )

    def score(
        self,
        query: str,
        allowed_docs: set[int] | None = None,
    ) -> list[int]:
        if self.ranker is None:
            return []
        tokens = _tokenize(query)
        scores = self.ranker.get_scores(tokens)
        terms = set(tokens)
        # 小语料的常见词可能得到非正分，是否命中由词项交集决定。
        hits = [
            (chunk_id, score)
            for idx, (chunk_id, score, frequencies) in enumerate(
                zip(self.chunk_ids, scores, self.ranker.doc_freqs, strict=True)
            )
            if (allowed_docs is None or self.doc_ids[idx] in allowed_docs)
            and terms.intersection(frequencies)
        ]
        hits.sort(key=lambda hit: (-hit[1], hit[0]))
        return [chunk_id for chunk_id, _ in hits[:RECALL_LIMIT]]


class BM25Index:
    """为每种可见范围按需更新进程内稀疏索引，避免隐私文本影响公开排名。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._lock = asyncio.Lock()
        self._snapshots: dict[UserRole, _SparseSnapshot] = {}

    async def invalidate(self) -> None:
        """索引变更提交后丢弃旧快照，下一次读取按就绪文档重建。"""
        async with self._lock:
            self._snapshots.clear()

    async def _get_snapshot(self, user_role: UserRole) -> _SparseSnapshot:
        async with self._lock:
            async with self._sessions() as session:
                # 在 tokenize 和 BM25 建索引前过滤，内部文档不参与学生的词频计算。
                ids_query = select(KbChunk.id).join(KbDocument).where(_ready_documents(user_role))
                ids = tuple(await session.scalars(ids_query.order_by(KbChunk.id)))
                snapshot = self._snapshots.get(user_role)
                if snapshot is not None and snapshot.chunk_ids == ids:
                    return snapshot
                rows_query = (
                    select(
                        KbChunk.id,
                        KbChunk.doc_id,
                        KbDocument.title,
                        KbChunk.section_title,
                        KbChunk.content,
                    )
                    .join(KbDocument)
                    .where(_ready_documents(user_role))
                    .order_by(KbChunk.id)
                )
                rows = (await session.execute(rows_query)).all() if ids else []

            # 对照 MySQL 的切块 ID，其他进程的导入或删除也会触发重建。
            ids = tuple(row.id for row in rows)
            texts = [retrieval_text(row.title, row.section_title, row.content) for row in rows]
            snapshot = await asyncio.to_thread(
                _SparseSnapshot.build,
                ids,
                texts,
                tuple(row.doc_id for row in rows),
            )
            self._snapshots[user_role] = snapshot
            return snapshot

    async def search(
        self,
        query: str,
        user_role: UserRole,
        allowed_docs: set[int] | None = None,
    ) -> list[int]:
        """返回角色可见语料中匹配关键词的 Top-20 切块 ID。"""
        snapshot = await self._get_snapshot(user_role)
        # 必须在截取 Top-20 前筛选，否则汇编的重复条款会挤掉目标文档。
        return await asyncio.to_thread(
            snapshot.score,
            query,
            allowed_docs,
        )


def reciprocal_rank_fusion(*rankings: list[int]) -> list[tuple[int, float]]:
    """按从 1 开始的各路名次计算 RRF，跨路累加并保留 Top-15。"""
    scores: dict[int, float] = {}
    for ranking in rankings:
        # 同一路重复记录只能贡献一次，两个召回路径的贡献相加。
        for rank, chunk_id in enumerate(dict.fromkeys(ranking), start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (_RRF_K + rank)
    return sorted(scores.items(), key=lambda hit: (-hit[1], hit[0]))[:_RRF_LIMIT]


def _focus_table_sections(
    query: str,
    selected: list[int],
    candidates: dict[int, tuple[KbChunk, KbDocument]],
) -> list[int]:
    """用户点名并列表格的小节时，同级其他表格不能替代该小节的数值。"""
    def compact(text: str) -> str:
        return "".join(unicodedata.normalize("NFKC", text).casefold().split())

    question = compact(query)
    paths = {}
    matched = set()
    for key in selected:
        chunk, _ = candidates[key]
        parent, separator, leaf = (chunk.section_title or "").rpartition(" / ")
        label = compact(leaf)
        if not separator or len(label) < 2:
            continue
        group = (chunk.doc_id, parent)
        paths[key] = group, label
        if chunk.block_type == "table" and label in question:
            matched.add(group)

    # 仅排除同一文档、同一上级章节下未点名的平行小节，保留多项对照和上位条款。
    return [
        key for key in selected
        if key not in paths or paths[key][0] not in matched or paths[key][1] in question
    ]


class SearchHit(BaseModel):
    """用于后续工具和评测的结构化切块与引用。"""

    chunk_id: int
    doc_id: int
    doc_title: str
    section_title: str | None
    page_no: int | None
    block_type: BlockType
    content: str
    snippet: str
    score: float
    visibility: Visibility


class HybridRetriever:
    """提供带溯源的混合精排与纯向量策略。"""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        sparse: BM25Index,
        vectors: VectorIndex,
        model: ModelClient,
    ) -> None:
        self._sessions = sessions
        self._sparse = sparse
        self._vectors = vectors
        self._model = model

    async def _load_chunks(
        self,
        ids: list[int],
        user_role: UserRole,
    ) -> dict[int, tuple[KbChunk, KbDocument]]:
        if not ids:
            return {}
        async with self._sessions() as session:
            rows = await session.execute(
                select(KbChunk, KbDocument)
                .join(KbDocument)
                .where(KbChunk.id.in_(ids), _ready_documents(user_role)),
            )
            return {chunk.id: (chunk, doc) for chunk, doc in rows}

    async def _documents(self, user_role: UserRole) -> dict[int, DocMetadata]:
        # 先按角色过滤，再用索引中的首块做摘要。旧向量没有元数据也能按 doc_id 路由。
        query = (
            select(
                KbDocument.id,
                KbDocument.title,
                KbChunk.section_title,
                func.left(KbChunk.content, 160),
            )
            .outerjoin(
                KbChunk,
                and_(KbChunk.doc_id == KbDocument.id, KbChunk.chunk_index == 0),
            )
            .where(_ready_documents(user_role))
        )
        async with self._sessions() as session:
            rows = await session.execute(query)
            return {
                doc_id: infer_metadata(title, section, excerpt or "")
                for doc_id, title, section, excerpt in rows
            }

    async def _rerank_candidates(
        self,
        query: str,
        user_role: UserRole,
        selected: list[int],
        candidates: dict[int, tuple[KbChunk, KbDocument]],
    ) -> dict[int, RerankPassage]:
        """命中独立标题时让对应正文参与精排，保留真实正文 ID 和原有候选预算。"""
        headings = {
            (chunk.doc_id, chunk.chunk_index + 1): chunk
            for key in selected
            if is_heading(chunk := candidates[key][0])
        }
        children = {}
        if headings:
            # 切块 ID 不保证连续。只在已选文档内按索引取下一块，并在读取时重新校验权限。
            statement = (
                select(KbChunk)
                .join(KbDocument)
                .where(
                    _ready_documents(user_role),
                    tuple_(KbChunk.doc_id, KbChunk.chunk_index).in_(list(headings)),
                )
            )
            async with self._sessions() as session:
                for body in await session.scalars(statement):
                    heading = headings[(body.doc_id, body.chunk_index)]
                    if continues_heading(query, heading, body):
                        children[heading.id] = body

        context = {child.id: candidates[key][0].content for key, child in children.items()}
        passages: dict[int, RerankPassage] = {}
        for key in selected:
            chunk, doc = candidates[key]
            # 原块也可能包含独立事实。补充正文不能把对应的引导块替换掉。
            for body in (chunk, children.get(key)):
                if body is None or body.id in passages or len(passages) >= _RRF_LIMIT:
                    continue
                content = body.content
                matched = False
                if body.block_type == "table":
                    content, matched = focus_rows(query, content)
                if body.id in context:
                    content = f"{context[body.id]}\n{content}"
                passages[body.id] = RerankPassage(
                    doc_id=doc.id,
                    text=retrieval_text(doc.title, body.section_title, content),
                    matched_row=matched,
                )
        return passages

    async def search(
        self,
        query: str,
        user_role: UserRole,
        top_k: int = 5,
        strategy: SearchStrategy = "hybrid_rerank",
        filters: SearchFilters | dict | None = None,
    ) -> list[SearchHit]:
        """按可信角色检索，默认返回至多五个可回查的候选。"""
        query = query.strip()
        if not query or len(query) > 4000 or not 1 <= top_k <= _RERANK_LIMIT:
            raise BusinessError(
                422,
                "INVALID_SEARCH",
                "检索问题需为 1 至 4000 字符，返回数量需为 1 至 5",
            )
        if strategy not in {"hybrid_rerank", "hybrid_no_rerank", "naive_vector"}:
            raise BusinessError(422, "INVALID_SEARCH_STRATEGY", "不支持该检索策略")

        documents = await self._documents(user_role)
        if not documents:
            return []
        all_ids = list(documents)
        doc_ids = all_ids
        if strategy != "naive_vector":
            preferences = SearchFilters.model_validate(filters if filters is not None else {})
            doc_ids = candidate_ids(documents, preferences) or all_ids

        (vector,) = await self._model.embed([query])
        if len(doc_ids) < len(all_ids):
            scoped = await self._retrieve(
                query,
                vector,
                user_role,
                top_k,
                strategy,
                doc_ids,
                focus_sections=True,
            )
            # RRF 分值与精排概率量纲不同，不能用精排阈值过滤 RRF。
            if scoped and (strategy == "hybrid_no_rerank" or scoped[0].score >= _MIN_SCOPED_SCORE):
                return scoped
        # 未匹配、无命中或低置信时复用查询向量，最多回退一次，仍受原角色和就绪状态限制。
        return await self._retrieve(
            query,
            vector,
            user_role,
            top_k,
            strategy,
            all_ids,
        )

    async def _retrieve(
        self,
        query: str,
        vector: list[float],
        user_role: UserRole,
        top_k: int,
        strategy: SearchStrategy,
        doc_ids: list[int],
        *,
        focus_sections: bool = False,
    ) -> list[SearchHit]:
        allowed = set(doc_ids)
        vector_hits = await self._vectors.search(
            vector,
            doc_ids,
            allowed_visibilities(user_role),
        )
        sparse_ids = []
        if strategy != "naive_vector":
            sparse_ids = await self._sparse.search(
                query,
                user_role,
                allowed,
            )
        candidate_ids = [hit.chunk_id for hit in vector_hits] + sparse_ids
        candidates = await self._load_chunks(candidate_ids, user_role)
        candidates = {key: pair for key, pair in candidates.items() if pair[0].doc_id in allowed}
        dense = []
        for hit in vector_hits:
            pair = candidates.get(hit.chunk_id)
            if (
                pair is not None
                and pair[0].vector_point_id == hit.point_id
                and pair[0].doc_id == hit.doc_id
            ):
                dense.append((hit.chunk_id, hit.score))

        if strategy == "naive_vector":
            ordered = dense[:top_k]
        else:
            fused = reciprocal_rank_fusion(
                [chunk_id for chunk_id in sparse_ids if chunk_id in candidates],
                [chunk_id for chunk_id, _ in dense],
            )
            selected = [chunk_id for chunk_id, _ in fused]
            if not selected:
                return []
            if focus_sections:
                selected = _focus_table_sections(
                    query,
                    selected,
                    candidates,
                )
            if strategy == "hybrid_no_rerank":
                # 同一份已授权融合候选按原始 RRF 顺序截断，不请求精排服务。
                scores = dict(fused)
                ordered = [(key, scores[key]) for key in selected[:top_k]]
            else:
                # 只有授权候选已经指向同一份文件时才可剥离公文定位信息。
                single_doc = len({candidates[key][0].doc_id for key in selected}) == 1
                subject = clause_query(query, candidates[selected[0]][1].title) if single_doc else query
                passages = await self._rerank_candidates(
                    query,
                    user_role,
                    selected,
                    candidates,
                )
                selected = list(passages)
                hits = await self._model.rerank(
                    subject,
                    [item.text for item in passages.values()],
                    min(top_k, len(passages)),
                )
                ordered = [(selected[hit.index], hit.relevance_score) for hit in hits[:top_k]]
                ordered = prefer_matching_row(ordered, passages)

        # 网络精排期间文档可能失效，再次检查以免返回已删除或已重建的旧引用。
        live = await self._load_chunks([chunk_id for chunk_id, _ in ordered], user_role)
        results = []
        for chunk_id, score in ordered:
            if chunk_id not in live:
                continue
            chunk, doc = live[chunk_id]
            results.append(
                SearchHit(
                    chunk_id=chunk.id,
                    doc_id=doc.id,
                    doc_title=doc.title,
                    section_title=chunk.section_title,
                    page_no=chunk.page_no,
                    block_type=chunk.block_type,
                    content=chunk.content,
                    snippet=chunk.content[:_SNIPPET_LENGTH],
                    score=score,
                    visibility=doc.visibility,
                ),
            )
        return results
