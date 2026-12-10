"""以八份正式样本核对解析、溯源和切块边界。"""

from itertools import pairwise
from pathlib import Path
from uuid import UUID

import pytest

from backend.app.rag.chunker import chunk_document, estimate_tokens
from backend.app.rag.parser import Block, parse_document
from backend.app.rag.retriever import retrieval_text
from backend.app.rag.storage import upload_format
from scripts.import_sample_docs import SAMPLE_DIR, SAMPLE_VISIBILITIES

_TABLE_ROWS = (
    (
        "本科生奖学金评定办法.pdf",
        2,
        "第五条",
        "|奖学金等级|参评人数占比|20人组名额上限|",
        "|一等奖|5%|1人|",
        3,
    ),
    (
        "本科生奖学金评定办法.pdf",
        3,
        "第八条",
        "|专业|累计GPA|综测排名百分比|已核验创新学分|",
        "|计算机科学与技术|≥3.60|≤10.00%|≥2.0|",
        3,
    ),
    (
        "学科竞赛综测加分与创新学分认定细则.pdf",
        1,
        "第四条",
        "|竞赛层级|奖项|综测加分（分）|创新学分|",
        "|省级|一等奖|6.0|2.0|",
        9,
    ),
    (
        "本科生补考与缓考管理规定（旧版）.pdf",
        1,
        "第三条",
        "|事项|办理节点|办理要求|",
        "|补考考试|次学期开学第2周|教务处统一排考，查验学生证|",
        6,
    ),
)


@pytest.mark.parametrize("filename", SAMPLE_VISIBILITIES)
def test_all_samples_keep_structure_and_stable_chunk_ids(filename: str) -> None:
    _, source_type = upload_format(filename)
    blocks = parse_document(SAMPLE_DIR / filename, source_type)
    chunks = chunk_document(123, blocks)
    tables = [block for block in blocks if block.block_type == "table"]
    expected_tables = sum(filename == row[0] for row in _TABLE_ROWS) if source_type == "pdf" else 1
    assert len(tables) == expected_tables
    assert all(block.section_title and "章" in block.section_title for block in tables)
    assert any(block.block_type == "text" for block in blocks)
    assert all((block.page_no is not None) == (source_type == "pdf") for block in blocks)
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    assert len({UUID(chunk.vector_point_id) for chunk in chunks}) == len(chunks)
    assert [chunk.content for chunk in chunks if chunk.block_type == "table"] == [
        table.content for table in tables
    ]
    assert chunks == chunk_document(123, blocks)
    assert chunks[0].vector_point_id != chunk_document(124, blocks)[0].vector_point_id


@pytest.mark.parametrize(("filename", "page", "clause", "header", "row", "row_count"), _TABLE_ROWS)
def test_pdf_tables_keep_rows_and_exclude_cells_from_body(
    filename: str,
    page: int,
    clause: str,
    header: str,
    row: str,
    row_count: int,
) -> None:
    blocks = parse_document(SAMPLE_DIR / filename, "pdf")
    page_blocks = [block for block in blocks if block.page_no == page]
    (table,) = [block for block in page_blocks if block.block_type == "table"]
    assert table.section_title is not None and clause in table.section_title
    table_lines = ["".join(line.split()) for line in table.content.splitlines()]
    assert table_lines[0] == header
    assert table_lines[1] == "|" + "---|" * (header.count("|") - 1)
    assert row in table_lines[2:]
    assert len(table_lines[2:]) == row_count
    assert all(line.count("|") == header.count("|") for line in table_lines)
    body = "".join("".join(block.content.split()) for block in page_blocks if block.block_type == "text")
    assert clause in body
    for line in [table_lines[0], *table_lines[2:]]:
        assert line.replace("|", "") not in body


def test_markdown_preserves_escaped_pipes_and_skips_tables_in_code(tmp_path: Path) -> None:
    path = tmp_path / "制度.md"
    path.write_text(
        "# 制度\n## 第一章 规则\n**第一条** 正文\n\n"
        "| 项目 | 内容 |\n| --- | --- |\n| 项目A | 文本\\|原文 |\n\n"
        "~~~text\n| 假表 | 内容 |\n| --- | --- |\n~~~\n",
        encoding="utf-8",
    )
    blocks = parse_document(path, "markdown")
    (table,) = [block for block in blocks if block.block_type == "table"]
    assert table.section_title == "制度 / 第一章 规则 / 第一条"
    assert table.content.endswith("| 项目A | 文本\\|原文 |")
    assert any("| 假表 | 内容 |" in block.content for block in blocks if block.block_type == "text")


def test_pdf_reference_range_at_start_of_wrapped_line_stays_in_the_current_clause() -> None:
    blocks = parse_document(SAMPLE_DIR / "本科生奖学金评定办法.pdf", "pdf")
    (clause,) = [
        block for block in blocks if block.page_no == 2 and block.content.startswith("第六条")
    ]
    assert "《附件二" in clause.content
    assert "第四条至第六条执行" in clause.content
    assert clause.section_title == "第二章 名额与共同条件 / 第六条"


def test_text_splitting_matches_size_overlap_and_page_boundaries() -> None:
    content = "".join(chr(0x4E00 + index) for index in range(1580))
    blocks = [
        Block("第二章 / 第三条", 2, "text", content),
        Block("第二章 / 第三条", 3, "text", "第三页仍属于第三条"),
    ]
    title = "真实制度标题"
    chunks = chunk_document(1, blocks, title=title)
    first_page = chunks[:-1]
    assert len(first_page) > 3
    for left, right in pairwise(first_page):
        assert left.content[-80:] == right.content[:80]
        assert left.page_no == right.page_no == 2
    assert first_page[0].content + "".join(chunk.content[80:] for chunk in first_page[1:]) == content
    assert all(estimate_tokens(retrieval_text(title, c.section_title, c.content)) + 99 <= 512 for c in chunks)
    assert chunks[-1].page_no == 3 and chunks[-1].content == "第三页仍属于第三条"


def test_large_tables_repeat_header_and_split_long_values() -> None:
    header = ["| 项目 | 说明 |", "| --- | --- |"]
    rows = [f"| {index} | {'说明' * 90} |" for index in range(10)]
    rows.append(f"| 大行 | {'单元格' * 280} |")
    (block,) = [Block("第二章", 3, "table", "\n".join(header + rows))]
    chunks = chunk_document(7, [block])
    assert len(chunks) > 1
    read_rows = []
    for chunk in chunks:
        assert chunk.section_title == "第二章" and chunk.page_no == 3
        lines = chunk.content.splitlines()
        assert lines[:2] == header
        assert estimate_tokens(retrieval_text("", chunk.section_title, chunk.content)) + 99 <= 512
        read_rows.extend(lines[2:])
    assert read_rows[:10] == rows[:10]
    assert all(row.startswith("| 大行 |") for row in read_rows[10:])
    assert "".join(row.split("|")[2].strip() for row in read_rows[10:]) == "单元格" * 280


def test_formerly_unstorable_table_keeps_all_cell_text() -> None:
    block = Block("第一章", 1, "table", f"| 列 |\n| --- |\n| {'中' * 22000} |")
    chunks = chunk_document(7, [block])
    assert all(chunk.content.startswith("| 表内行号 | 列 |") for chunk in chunks)
    assert "".join(chunk.content.splitlines()[2].split("|")[2].strip() for chunk in chunks) == "中" * 22000
