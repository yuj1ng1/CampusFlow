"""验证检索的分词召回、融合上限及权限边界。"""

import pytest

from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SearchFilters
from backend.app.rag.metadata import candidate_ids, infer_metadata
from backend.app.rag.retriever import (
    _SparseSnapshot,
    allowed_visibilities,
    reciprocal_rank_fusion,
)


def test_rrf_adds_one_based_reciprocal_ranks_and_caps_candidates() -> None:
    inputs = ([12, 21, 21, 17], [21, 12, 19])
    fused = reciprocal_rank_fusion(*inputs)
    assert [key for key, _ in fused] == [12, 21, 17, 19]
    scores = dict(fused)
    assert scores[12] == pytest.approx(1 / 61 + 1 / 62)
    assert scores[21] == pytest.approx(1 / 62 + 1 / 61)
    assert scores[17] == pytest.approx(1 / 63)
    assert len(reciprocal_rank_fusion(list(range(20)), list(range(20, 40)))) == 15


def test_bm25_chinese_words_and_casefolded_course_codes() -> None:
    snapshot = _SparseSnapshot.build(
        (1, 2, 3),
        ["补考办法 课程编号 CS301 补考时间", "奖学金政策 综测与创新学分", "实验室安全管理"],
    )
    assert snapshot.score("CS301 补考")[0] == 1
    assert snapshot.score("创新学分") == [2]
    assert snapshot.score("dataprocessing") == []
    assert len(_SparseSnapshot.build(tuple(range(25)), ["公告"] * 25).score("公告")) == 20


def test_unknown_role_is_rejected_before_retrieval() -> None:
    with pytest.raises(BusinessError) as failure:
        allowed_visibilities("staff")
    assert failure.value.status_code == 403


def test_school_award_uses_authorized_excerpt_with_scope_preserving_fallback() -> None:
    full_handbook = {11: infer_metadata("某高校学生手册（2024学生版）.pdf")}
    documents = {
        **full_handbook,
        12: infer_metadata("本科生奖学金评定办法（2024手册节选）.pdf"),
        13: infer_metadata("本科生国家奖学金评审办法.pdf"),
    }

    filters = SearchFilters(category="scholarship", award_scope="school_comprehensive")
    assert candidate_ids(documents, filters) == [12]
    assert candidate_ids(documents, SearchFilters(category="scholarship")) == [12, 13]
    assert candidate_ids(documents, SearchFilters(prefer_standalone=False)) == [11, 12, 13]
    assert not candidate_ids(documents, filters.model_copy(update={"year": 2026}))
    assert not candidate_ids(full_handbook, filters)
