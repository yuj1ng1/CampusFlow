"""用小型矢量 PDF 校验坐标治理和物理页溯源。"""

from pathlib import Path

import pytest

from backend.app.agent.citations import CitationStream
from backend.app.rag.chunker import chunk_document, estimate_tokens
from backend.app.rag.parser import Block, DocumentParseError, parse_document
from backend.app.rag.retriever import retrieval_text


def _pdf(tmp_path: Path, pages: list[str]) -> Path:
    page_ids = " ".join(f"{5 + i * 2} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{page_ids}] >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8 "
            b"/Length 1 >>\nstream\n\x00\nendstream"
        ),
    ]
    for i, program in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents {6 + i * 2} 0 R "
            "/Resources << /Font << /F1 3 0 R >> /XObject << /Im 4 0 R >> >> >>".encode(),
        )
        objects.append(f"<< /Length {len(program)} >>\nstream\n{program}\nendstream".encode("cp1252"))

    content = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(content))
        content.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    path = tmp_path / "layout.pdf"
    path.write_bytes(content)
    return path


def _text(x: int, y: int, value: str) -> str:
    return f"BT /F1 10 Tf {x} {y} Td ({value}) Tj ET\n"


def _cell(x: int, y: int, width: int, height: int, value: str = "") -> str:
    return f"{x} {y} {width} {height} re S\n" + _text(x + 4, y + 7, value)


@pytest.mark.parametrize("page_mark", ["7", "- 7 -", "— 7 —", "7 / 20"])
def test_page_edge_ignores_page_numbers_and_repeated_header(tmp_path: Path, page_mark: str) -> None:
    header = _text(250, 770, "Recurring header")
    middle = _text(84, 520, "7") + _text(84, 499, "Article 7 / 2025 / 085401")
    path = _pdf(tmp_path, [header + middle + _text(281, 34, page_mark), header + _text(281, 34, "8"), middle])
    blocks = parse_document(path, "pdf")
    assert [b.page_no for b in blocks] == [1, 3]
    assert all(b.content == "7\nArticle 7 / 2025 / 085401" for b in blocks)


def test_watermark_removed_from_body_and_cells(tmp_path: Path) -> None:
    watermark = "BT /F1 64 Tf 0.707 0.707 -0.707 0.707 90 430 Tm (COPY) Tj ET\n"
    body = _text(100, 550, "Article body")
    table = _cell(80, 440, 100, 24, "Rule") + _cell(180, 440, 120, 24, "Score")
    table += _cell(80, 416, 100, 24, "Merit") + _cell(180, 416, 120, 24, "30")
    blocks = parse_document(_pdf(tmp_path, [body + body + watermark + table]), "pdf")
    assert [b.content for b in blocks] == ["Article body", "| Rule | Score |\n| --- | --- |\n| Merit | 30 |"]


def test_merged_header_ghost_columns_and_row_labels(tmp_path: Path) -> None:
    table = _cell(80, 490, 90, 40, "Level") + _cell(172, 510, 158, 20, "Awards")
    table += _cell(172, 490, 80, 20, "First") + _cell(252, 490, 78, 20, "Second")
    table += _cell(170, 430, 2, 100)
    table += _cell(80, 450, 90, 40, "Region") + _cell(80, 430, 90, 20)
    for y, first, second in [(470, "40", "15"), (450, "30", "10"), (430, "5", "2")]:
        table += _cell(172, y, 80, 20, first) + _cell(252, y, 78, 20, second)
    (block,) = parse_document(_pdf(tmp_path, [table]), "pdf")
    assert block.content.splitlines() == [
        "| Level | Awards-First | Awards-Second |", "| --- | --- | --- |",
        "| Region | 40 | 15 |", "| Region | 30 | 10 |", "|  | 5 | 2 |",
    ]


def test_continuation_reuses_header_only_without_caption(tmp_path: Path) -> None:
    first = _cell(80, 78, 100, 24, "Code") + _cell(180, 78, 100, 24, "Quota")
    first += _cell(80, 54, 100, 24, "085801") + _cell(180, 54, 100, 24, "4")
    second = _cell(80, 675, 100, 24, "085401") + _cell(180, 675, 100, 24, "3")
    path = _pdf(tmp_path, [first, second, first, _text(80, 736, "Independent table") + second])
    tables = [b for b in parse_document(path, "pdf") if b.block_type == "table"]
    assert [b.page_no for b in tables] == [1, 2, 3, 4]
    assert tables[1].content == "| Code | Quota |\n| --- | --- |\n| 085401 | 3 |"
    assert tables[3].content.startswith("| 085401 | 3 |")


@pytest.mark.parametrize("blank_rows", [1, 2])
def test_single_column_prose_and_blank_form(tmp_path: Path, blank_rows: int) -> None:
    prose = _cell(80, 610, 420, 22, "This paragraph is the actual policy")
    prose += _cell(80, 588, 420, 22, "and the next line has more details.")
    form = _cell(80, 480, 120, 24, "Name") + _cell(200, 480, 120, 24, "Credits")
    for y in range(456, 456 - 24 * blank_rows, -24):
        form += _cell(80, y, 120, 24) + _cell(200, y, 120, 24)
    (block,) = parse_document(_pdf(tmp_path, [prose + form]), "pdf")
    assert block.block_type == "text"
    assert block.content.endswith("and the next line has more details.")


def test_image_only_pdf_gets_explicit_error(tmp_path: Path) -> None:
    image = "q 600 0 0 800 0 0 cm /Im Do Q\n"
    with pytest.raises(DocumentParseError, match="纯图片扫描件，缺少可提取文本层"):
        parse_document(_pdf(tmp_path, [image, image]), "pdf")


def test_wide_row_keeps_column_semantics_and_identity() -> None:
    title = "通知" * 130
    section = "第一章 / 第五条 " + "细则" * 80
    columns = ["序号", "学院", "专业名称", "转入条件", "考核办法", "补充说明"]
    values = ["7", "计算机学院", "软件工程", "甲" * 191, "乙" * 188, "备注A\\|备注B" * 24]
    table = " | ".join(columns), " | ".join(["---"] * len(columns)), " | ".join(values)
    block = Block(section, 9, "table", "\n".join(f"| {row} |" for row in table))
    chunks = chunk_document(9, [block], title=title)
    assert len(chunks) > 3
    for chunk in chunks:
        assert chunk.page_no == 9 and chunk.section_title == section
        assert "| 7 | 计算机学院 | 软件工程 |" in chunk.content
        assert estimate_tokens(retrieval_text(title, section, chunk.content)) + 99 <= 512
    assert sum(c.content.count("甲") for c in chunks) == 191
    assert sum(c.content.count("乙") for c in chunks) == 188
    assert sum(c.content.count(r"\|") for c in chunks) == 24
    assert all(any(f"| {header} |" in c.content for c in chunks) for header in columns[3:])


def test_actual_model_citation_alias_uses_same_allowlist() -> None:
    fragments: list[str] = []
    stream = CitationStream([{"chunk_id": 42}], fragments.append)
    for delta in ("表格[chu", "nk_id", ": 4", "2]", "与[chunk_id", "=42]", "[chunk_id=1]"):
        stream.feed(delta)
    stream.finish()
    assert "".join(fragments) == "表格[chunk_42]与[chunk_42]〔引用未核实〕"
