"""将制度文件解析成可溯源、顺序稳定的正文与表格块。"""

import re
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, Literal
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.text.paragraph import Paragraph
from markdown_it import MarkdownIt
from markdown_it.token import Token

SourceType = Literal["pdf", "docx", "markdown", "web_url"]
BlockType = Literal["text", "table"]

_ORDINAL = r"[〇零一二两三四五六七八九十百千万\d]+"
_HEADING = re.compile(rf"^\s*(第\s*{_ORDINAL}\s*([章节条])|{_ORDINAL}[、．])")
_ARTICLE_RANGE = re.compile(rf"^\s*(?:至|到|和|及|、)\s*第\s*{_ORDINAL}\s*条")
_CAPTION = re.compile(rf"^表\s*{_ORDINAL}[\s：:、]+")
_DOCX_HEADING = re.compile(r"^(?:Heading|标题)\s*(\d+)$", re.IGNORECASE)
_DOCX_MAX_EXPANDED_BYTES = 100 * 1024 * 1024


class DocumentParseError(ValueError):
    """表示可公开的文档解析失败原因。"""


@dataclass(frozen=True, slots=True)
class Block:
    """保留原文顺序、章节、PDF 实际页码与内容类型。"""

    section_title: str | None
    page_no: int | None
    block_type: BlockType
    content: str


def _heading(value: str, level: int | None) -> tuple[int, str] | None:
    plain = re.sub(r"[*_\x60]+", "", value).strip()
    match = _HEADING.match(plain)
    if match is not None:
        marker = match[2]
        # PDF 换行可能落在条文引用的范围起点，引用范围仍属于当前条款。
        if marker == "条" and _ARTICLE_RANGE.match(plain[match.end():]):
            return None
        if marker == "章":
            return 2, plain
        if marker == "节":
            return 3, plain
        return (4 if marker == "条" else 5), "".join(match[1].split())
    return (level, plain) if level is not None and plain else None


def _table_markdown(rows: list[list[str | None]]) -> str:
    if not rows or not rows[0]:
        return ""

    def render(row: list[str | None]) -> str:
        cells = []
        for cell in row:
            text = " ".join((cell or "").splitlines()).strip()
            cells.append(re.sub(r"(?<!\\)\|", r"\\|", text))
        return "| " + " | ".join(cells) + " |"

    # 以第一行为表头，保留原行列位置和空单元格，单元格里的竖线不能成为新列。
    return "\n".join([render(rows[0]), render(["---"] * len(rows[0])), *map(render, rows[1:])])


class _Blocks:
    def __init__(self) -> None:
        self.items: list[Block] = []
        self.page: int | None = None
        self._headings: list[tuple[int, str]] = []
        self._lines: list[str] = []
        self._caption = ""

    def _section(self, caption: str = "") -> str | None:
        parts = [title for _, title in self._headings]
        if caption:
            parts.append(caption)
        return " / ".join(parts)[-255:] or None

    def flush(self) -> None:
        content = "\n".join(self._lines).strip()
        if content:
            self.items.append(Block(self._section(), self.page, "text", content))
        self._lines.clear()

    def start_page(self, number: int) -> None:
        self.flush()
        self.page = number
        self._caption = ""

    def line(
        self,
        value: str,
        *,
        level: int | None = None,
        literal: bool = False,
    ) -> None:
        value = value.strip() if not literal else value
        if not value:
            if self._lines:
                self._lines.append("")
            return
        heading = None if literal else _heading(value, level)
        if heading:
            self.flush()
            while self._headings and self._headings[-1][0] >= heading[0]:
                self._headings.pop()
            self._headings.append(heading)
        self._caption = value if not literal and _CAPTION.match(value) else ""
        self._lines.append(value)

    def table(self, rows: list[list[str | None]]) -> None:
        content = _table_markdown(rows)
        if content:
            self.flush()
            self.items.append(Block(self._section(self._caption), self.page, "table", content))
            self._caption = ""


def _parse_pdf(path: Path, output: _Blocks) -> None:
    with pdfplumber.open(path) as document:
        for page in document.pages:
            output.start_page(page.page_number)
            tables = page.find_tables()
            boxes = [table.bbox for table in tables]

            def body_character(char: dict[str, Any]) -> bool:
                if char.get("object_type") != "char":
                    return False
                x = (char["x0"] + char["x1"]) / 2
                y = (char["top"] + char["bottom"]) / 2
                return not any(
                    left <= x < right and top <= y < bottom
                    for left, top, right, bottom in boxes
                )

            # 先去掉已归入表格 bbox 的字符，再抽正文，避免列错位和双份索引。
            lines = page.filter(body_character).extract_text_lines(return_chars=False)
            events = [(line["top"], line["x0"], line["text"]) for line in lines]
            events.extend((table.bbox[1], table.bbox[0], table.extract()) for table in tables)
            for _, _, value in sorted(events, key=lambda event: event[:2]):
                if isinstance(value, str):
                    output.line(value)
                else:
                    output.table(value)
            page.close()


def _parse_docx(path: Path, output: _Blocks) -> None:
    # 文件上传上限限制压缩包大小，这里同时约束 DOCX 展开后占用。
    with ZipFile(path) as package:
        if sum(member.file_size for member in package.infolist()) > _DOCX_MAX_EXPANDED_BYTES:
            raise DocumentParseError("DOCX 展开后的内容超过大小上限")
    for item in Document(path).iter_inner_content():
        if isinstance(item, Paragraph):
            style = item.style.name if item.style is not None else ""
            heading = _DOCX_HEADING.fullmatch(style)
            level = int(heading[1]) + 1 if heading else (1 if style == "Title" else None)
            for line in item.text.splitlines():
                output.line(line, level=level)
        else:
            output.table([[cell.text for cell in row.cells] for row in item.rows])


def _markdown_rows(tokens: list[Token], start: int) -> list[list[str | None]]:
    rows: list[list[str | None]] = []
    for token in islice(tokens, start + 1, None):
        if token.type == "table_close":
            break
        if token.type == "tr_open":
            rows.append([])
        if token.type == "inline":
            rows[-1].append(token.content)
    return rows


def _parse_markdown(content: str, output: _Blocks) -> None:
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = parser.parse(content)
    lines = content.splitlines()
    position = 0
    for index, token in enumerate(tokens):
        if token.map is None or token.type not in {"heading_open", "table_open", "fence", "code_block"}:
            continue
        start, end = token.map
        for line in lines[position:start]:
            output.line(line)
        if token.type == "heading_open":
            output.line(tokens[index + 1].content, level=int(token.tag[1:]))
        elif token.type == "table_open":
            output.table(_markdown_rows(tokens, index))
        else:
            output.line("\n".join(lines[start:end]), literal=True)
        position = end
    for line in lines[position:]:
        output.line(line)


def parse_document(path: Path, source_type: SourceType) -> list[Block]:
    """按来源类型解析已归档文档，真实页码仅用于 PDF。"""
    output = _Blocks()
    if source_type == "pdf":
        _parse_pdf(path, output)
    elif source_type == "docx":
        _parse_docx(path, output)
    elif source_type == "markdown":
        _parse_markdown(path.read_text(encoding="utf-8-sig"), output)
    elif source_type == "web_url":
        for line in path.read_text(encoding="utf-8").splitlines():
            output.line(line)
    else:
        raise DocumentParseError("文档类型不受支持")
    output.flush()
    if not output.items:
        raise DocumentParseError("文档没有可索引的正文或表格")
    return output.items
