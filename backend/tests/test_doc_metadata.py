"""核查高校公文推断、召回前过滤、降级与旧索引的兼容性。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from backend.app.core.mcp_contract import SearchFilters, SearchInput
from backend.app.rag.metadata import candidate_ids, infer_metadata
from backend.app.rag.retriever import (
    HybridRetriever,
    _focus_table_sections,
    _SparseSnapshot,
)
from backend.app.rag.vector_index import VectorHit
from mcp_server.tools.kb_tool import search_policy_kb
from scripts.import_sample_docs import SAMPLE_VISIBILITIES


def test_eight_existing_samples() -> None:
    categories = {
        "本科生奖学金评定办法.pdf": "scholarship",
        "学科竞赛综测加分与创新学分认定细则.pdf": "competition",
        "本科生补考与缓考管理规定（旧版）.pdf": "course_exam",
        "附件二_校级优秀学生奖学金课程成绩认定细则.docx": "scholarship",
        "本科生综合测评实施办法.md": "comprehensive_eval",
        "本科生课程成绩与绩点记载细则.md": "course_exam",
        "校级优秀学生奖学金初审工作细则（内部）.docx": "scholarship",
        "创新学分复核及异常材料处置指引（内部）.md": "workflow",
    }
    assert set(categories) == set(SAMPLE_VISIBILITIES)
    for name, category in categories.items():
        meta = infer_metadata(name)
        assert meta.category == category and meta.doc_kind == "standalone"
        assert meta.is_historical == ("旧版" in name)


@pytest.mark.parametrize(
    ("title", "category", "kind", "year"),
    [
        ("某高校硕士学位授予工作细则", "degree", "standalone", None),
        ("2026—2027学年校历（结构化版）", "calendar", "notice", 2026),
        ("学籍学历管理条例〔２０２３〕", "academic_status", "standalone", 2023),
        ("研究生推免接收专业目录（2027）", "postgrad_recommend", "reference", 2027),
        ("普通本科生转专业规定（2023历史版）", "major_transfer", "standalone", 2023),
        ("家庭经济困难学生认定实施办法", "financial_aid", "standalone", None),
        ("学生手册（2025学生版）", "general", "compendium", 2025),
        ("教学管理文件汇编", "teaching_ops", "compendium", None),
        ("学生综合测评实施办法（2025手册节选）", "comprehensive_eval", "standalone", 2025),
        ("学籍异动办理流程图", "workflow", "standalone", None),
        ("关于公共课选课的通知", "teaching_ops", "notice", None),
        ("大学生创新创业活动奖励办法", "competition", "standalone", None),
        ("期初公共基础课补考安排表", "course_exam", "notice", None),
        ("校级奖学金名额分配表", "scholarship", "reference", None),
        ("境外交换生学分认定办法（含印发通知）", "course_exam", "standalone", None),
    ],
)
def test_title_variants(title, category, kind, year) -> None:
    metadata = infer_metadata(title)
    assert (metadata.category, metadata.doc_kind, metadata.effective_year) == (category, kind, year)


def test_first_section_cache_and_replacement() -> None:
    meta = infer_metadata("资料.pdf", "本科生奖学金评定办法", "学工〔2024〕1号")
    assert meta.category == "scholarship" and meta.effective_year == 2024
    assert meta.award_scope == "school_comprehensive"
    assert infer_metadata("资料.pdf", "本科生奖学金评定办法", "学工〔2024〕1号") is meta
    assert infer_metadata("资料.pdf", None, "20０1年版 学籍规定").category == "academic_status"
    assert infer_metadata("资料.pdf", "转专业管理办法").category == "major_transfer"
    assert infer_metadata("某校学生手册", "学位授予规定").category == "general"
    assert infer_metadata("国家奖学金评审办法（群文件2026-09-19）").effective_year is None
    assert not infer_metadata("学籍管理办法", None, "旧版办法同时废止").is_historical


def test_historical_versions_topic_and_award_boundaries() -> None:
    docs = {
        1: infer_metadata("校级综合奖学金评选办法（2024手册节选）"),
        2: infer_metadata("本科生国家奖学金评审办法"),
        3: infer_metadata("大学生国家励志奖学金评审办法"),
        4: infer_metadata("学生手册"),
        5: infer_metadata("学籍管理条例（2023历史版）"),
        6: infer_metadata("学籍管理规定（2025年版）"),
        7: infer_metadata("学籍管理规定（已废止）"),
        8: infer_metadata("大学生奖学金评审办法汇编"),
    }
    assert candidate_ids(docs, SearchFilters()) == [1, 2, 3, 6]
    assert candidate_ids(docs, SearchFilters(award_scope="school_comprehensive")) == [1]
    assert candidate_ids(docs, SearchFilters(award_scope="national")) == [2]
    assert candidate_ids(docs, SearchFilters(award_scope="national_inspirational")) == [3]
    assert candidate_ids(docs, SearchFilters(category="academic_status")) == [6]
    assert candidate_ids(docs, SearchFilters(year=2023)) == [5]
    versions = SearchFilters(category="academic_status", include_historical=True)
    assert candidate_ids(docs, versions) == [5, 6, 7]
    assert candidate_ids(docs, SearchFilters(category="scholarship", prefer_standalone=False)) == [
        1, 2, 3, 8,
    ]


def test_sparse_scope_is_applied_before_top_twenty() -> None:
    snapshot = _SparseSnapshot.build(
        tuple(range(1, 23)),
        ["校历"] * 22,
        (1,) * 21 + (2,),
    )
    assert 22 not in snapshot.score("校历")
    assert snapshot.score("校历", {2}) == [22]


def test_parallel_table_sections_keep_requested_groups_and_parent_clauses() -> None:
    rows = [
        (1, "实施标准 / 甲组", "table"),
        (1, "实施标准 / 乙组", "table"),
        (1, "实施标准 / 乙组", "text"),
        (1, "实施标准 / 丙组", "table"),
        (1, "实施标准", "text"),
        (2, "实施标准 / 丙组", "table"),
    ]
    candidates = {
        i: (SimpleNamespace(doc_id=doc_id, section_title=title, block_type=block), None)
        for i, (doc_id, title, block) in enumerate(rows)
    }
    ids = list(candidates)
    assert _focus_table_sections("乙 组的标准", ids, candidates) == [1, 2, 4, 5]
    assert _focus_table_sections("甲组和乙组对比", ids, candidates) == [0, 1, 2, 4, 5]
    assert _focus_table_sections("各组对比", ids, candidates) == ids


@pytest.mark.parametrize(
    "filters",
    [{"visibility": "admin_only"}, {"user_role": "teacher_admin"}, {"year": "2024"}, {"category": "sql"}],
)
def test_mcp_search_contract_is_backwards_compatible_and_strict(filters) -> None:
    assert SearchInput(query="规定", user_role="student").filters is None
    assert set(SearchInput.model_json_schema()["required"]) == {"query", "user_role"}
    with pytest.raises(ValidationError):
        SearchInput(query="规定", user_role="student", filters=filters)


@pytest.mark.parametrize("mode", ["no_docs", "no_hits", "low_score", "high_score"])
def test_scoped_fallback_reuses_vector_and_reauthorizes_both_channels(mode: str) -> None:
    """模拟旧向量只有 ID，授权集合之外的脏点不得进入精排或扩召。"""
    documents = {1: infer_metadata("教学方式规定"), 2: infer_metadata("校历")}
    vectors, sparse, model = AsyncMock(), AsyncMock(), AsyncMock()
    model.embed.return_value = [[0.1]]
    retriever = HybridRetriever(None, sparse, vectors, model)
    retriever._documents = AsyncMock(return_value=documents)

    async def vector_search(vector, ids, visibilities):
        assert visibilities == ("public",) and 3 not in ids
        available = [] if mode == "no_hits" and ids == [2] else ids
        return [VectorHit(str(i), i, i, 1.0) for i in [*available, 3]]

    async def load(ids, role):
        assert role == "student"
        return {
            i: (
                SimpleNamespace(
                    id=i,
                    vector_point_id=str(i),
                    doc_id=i,
                    section_title=None,
                    page_no=1,
                    block_type="text",
                    content=f"文档{i}",
                ),
                SimpleNamespace(id=i, title=f"题名{i}", visibility="public"),
            )
            for i in ids if i in documents
        }

    async def rerank(query, passages, top_k):
        assert all("文档3" not in p for p in passages)
        score = 0.01 if mode == "low_score" and len(passages) == 1 else 0.95
        return [SimpleNamespace(index=0, relevance_score=score)]

    retriever._load_chunks = load
    vectors.search.side_effect = vector_search
    sparse.search.return_value = [3]
    model.rerank.side_effect = rerank
    request = SearchInput(
        query="学期安排",
        user_role="student",
        filters=SearchFilters(category="workflow" if mode == "no_docs" else "calendar"),
    )
    data = asyncio.run(search_policy_kb(request, retriever))
    assert data["items"][0]["doc_id"] == (2 if mode == "high_score" else 1)
    expected = {
        "no_docs": [[1, 2]],
        "no_hits": [[2], [1, 2]],
        "low_score": [[2], [1, 2]],
        "high_score": [[2]],
    }[mode]
    assert [call.args[1] for call in vectors.search.await_args_list] == expected
    assert [call.args[2] for call in sparse.search.await_args_list] == [set(ids) for ids in expected]
    model.embed.assert_awaited_once_with([request.query])
