"""验证制度标题续块、文号消歧及表格精排的适用边界。"""

import pytest

from backend.app.db.models import KbChunk
from backend.app.rag.evidence import (
    RerankPassage,
    clause_query,
    continues_heading,
    focus_rows,
    is_heading,
    prefer_matching_row,
)


def test_only_adjacent_complementary_evidence_continues_same_section() -> None:
    heading = KbChunk(
        doc_id=4,
        chunk_index=7,
        section_title="国际交流 / 第三条",
        block_type="text",
        content="第三条 交流项目基本要求",
    )
    body = KbChunk(
        doc_id=4,
        chunk_index=8,
        section_title=heading.section_title,
        block_type="text",
        content="须持有效语言证书。",
    )
    query = "交流项目 语言证书"
    assert is_heading(heading) and not is_heading(body)
    assert continues_heading(query, heading, body)
    assert not continues_heading("交流项目基本要求", heading, body)
    body.chunk_index = 9
    assert not continues_heading(query, heading, body)
    body.chunk_index = 8
    body.doc_id = 5
    assert not continues_heading(query, heading, body)
    body.doc_id = 4
    body.section_title = "国际交流 / 第四条"
    assert not continues_heading(query, heading, body)


def test_continuation_does_not_treat_a_split_sentence_as_a_heading() -> None:
    chunk = KbChunk(
        section_title="第九条",
        block_type="text",
        content="本规则自公告之日起实施，原流程中未处理的申请",
    )
    assert not is_heading(chunk)


def test_document_number_does_not_replace_the_question() -> None:
    title = "实验室准入办法（2018修订）.pdf"
    query = "某大学实验室准入办法 实管〔2018〕12号 参观人员手续"
    assert clause_query(query, title) == "实验室准入办法 参观人员手续"
    assert clause_query(query, "实验室安全规定.pdf") == query
    for text in ("实验室准入办法〔2018〕12号", "对比〔2018〕12号和〔2021〕1号的条款"):
        assert clause_query(text, title) == text


def test_table_view_preserves_header_and_all_rows_without_year_only_match() -> None:
    lines = [
        "| 年份 | 活动名称 | 地点 |",
        "| --- | --- | --- |",
        "| 2015 | 艺术展 | 一楼 |",
        "| 2015 | 星空摄影实践 | 三楼 |",
    ]
    content = "\n".join(lines)
    view, matched = focus_rows("星空摄影实践 地点", content)
    assert matched and view.splitlines() == [*lines[:2], lines[3], lines[2]]
    assert focus_rows("活动名称 地点", content) == (content, False)
    assert focus_rows("2015", content) == (content, False)


@pytest.mark.parametrize(
    ("doc", "top", "next_score", "expected"),
    [
        (5, 0.999, 0.996, [7, 2, 3]),
        (6, 0.999, 0.996, [2, 7, 3]),
        (5, 0.999, 0.81, [2, 7, 3]),
        (5, 0.32, 0.319, [2, 7, 3]),
    ],
)
def test_matching_table_only_breaks_same_document_confident_ties(doc, top, next_score, expected) -> None:
    passages = {
        2: RerankPassage(5, "活动细则", False),
        7: RerankPassage(doc, "活动地点表", True),
        3: RerankPassage(5, "活动简介", False),
    }
    scores = [(2, top), (7, next_score), (3, 0.2)]
    result = prefer_matching_row(scores, passages)
    assert [key for key, _ in result] == expected and dict(result) == dict(scores)
