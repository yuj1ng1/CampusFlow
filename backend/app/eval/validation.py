"""以当前服务所见的真实切片复核题目，避免在仿真库启动真实评测。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.db.models import KbChunk, KbDocument
from backend.app.eval.dataset import EvalCase
from backend.app.eval.metrics import Passage, matches
from backend.app.rag.retriever import allowed_visibilities


async def validate_real_corpus(
    sessions: async_sessionmaker[AsyncSession],
    cases: list[EvalCase],
) -> dict[str, list[list[int]]]:
    """按题目身份匹配标题、页码和同块锚点，返回每个锚点的真实切块编号。"""
    titles = {ref.doc_title for case in cases for ref in case.expected_doc_refs}
    async with sessions() as db:
        rows = await db.execute(
            select(KbDocument.visibility, KbDocument.title, KbChunk)
            .join(KbChunk, KbChunk.doc_id == KbDocument.id)
            .where(KbDocument.status == "ready", KbDocument.title.in_(titles))
            .order_by(KbChunk.id)
        )
        passages = [
            (
                visibility,
                Passage(
                    chunk.id, title, [(chunk.page_no, chunk.content)], chunk.section_title or ""
                ),
            )
            for visibility, title, chunk in rows
        ]

    mapping = {}
    for case in cases:
        visible = allowed_visibilities(case.user_role)
        references = [
            [hit.id for scope, hit in passages if scope in visible and matches(ref, hit)]
            for ref in case.expected_doc_refs
        ]
        if not all(references):
            raise BusinessError(
                409,
                "EVAL_REFERENCE_MISSING",
                f"当前知识库无法定位 {case.case_id} 的全部可见参考依据",
            )
        mapping[case.case_id] = references
    return mapping
