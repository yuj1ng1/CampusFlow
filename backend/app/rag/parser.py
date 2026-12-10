"""将制度文件解析成可溯源、顺序稳定的正文与表格块。"""

import re
from collections import Counter
from dataclasses import dataclass, replace
from itertools import islice
from math import hypot
from pathlib import Path
from typing import Any, Literal
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.text.paragraph import Paragraph
from markdown_it import MarkdownIt
from markdown_it.token import Token
from pdfplumber.page import Page

from backend.app.rag.pdf_layout import Box, PdfTable, read_pdf_tables

SourceType = Literal["pdf", "docx", "markdown", "web_url"]
BlockType = Literal["text", "table"]

_ORDINAL = r"[〇零一二两三四五六七八九十百千万\d]+"
_HEADING = re.compile(rf"^\s*(第\s*{_ORDINAL}\s*([章节条])|{_ORDINAL}[、．])")
_ARTICLE_RANGE = re.compile(rf"^\s*(?:至|到|和|及|、)\s*第\s*{_ORDINAL}\s*条")
_CAPTION = re.compile(rf"^表\s*{_ORDINAL}[\s：:、]+")
_LETTERED_HEADING = re.compile(r"^\s*([A-Z])\s*类\s*[：:]")
_ACCESS_MARK = re.compile(r"(?:^|[\s/·|])(?:公开|内部|受控|限阅|秘密|机密|绝密)\s*$")
_PRINTED_PAGE = re.compile(
    r"(?:\d{1,3}|[—–−-]+\s*\d{1,4}\s*[—–−-]+|第\s*\d{1,4}\s*页(?:\s*共\s*\d{1,4}\s*页)?"
    r"|\d{1,4}\s*[/／]\s*\d{1,4}|Page\s+\d{1,4}(?:\s+of\s+\d{1,4})?)",
    re.IGNORECASE,
)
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
    group = _LETTERED_HEADING.match(plain)
    if group is not None:
        return 6, f"{group[1]}类"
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

    def table(self, rows: list[list[str | None]], *, caption: str = "") -> None:
        content = _table_markdown(rows)
        if content:
            self.flush()
            self.items.append(Block(self._section(caption or self._caption), self.page, "table", content))
            self._caption = ""


@dataclass(frozen=True, slots=True)
class _PdfLine:
    top: float
    left: float
    text: str
    margin_key: tuple[str, int, int, str] | None


@dataclass(frozen=True, slots=True)
class _PdfPage:
    number: int
    height: float
    lines: list[_PdfLine]
    tables: list[PdfTable]
    has_images: bool


def _page_object(obj: dict[str, Any]) -> bool:
    if obj.get("object_type") != "char":
        return True
    a, b, *_ = obj["matrix"]
    size = hypot(a, b)
    # upright 会放行斜排水印。按字的基线方向识别斜排，同时保留正交的表内竖排文字。
    return not (abs(a) > 0.26 * size and abs(b) > 0.26 * size)


def _inside_box(char: dict[str, Any], box: Box) -> bool:
    left, top, right, bottom = box
    x = (char["x0"] + char["x1"]) / 2
    y = (char["top"] + char["bottom"]) / 2
    return left <= x < right and top <= y < bottom


def _visible_in_margin(char: dict[str, Any]) -> bool:
    color = char.get("non_stroking_color")
    if not color or len(color) == 4:
        return True
    return not all(channel >= 0.99 for channel in color)


def _pdf_lines(page: Page, boxes: list[Box]) -> list[_PdfLine]:
    def body_character(char: dict[str, Any]) -> bool:
        return char.get("object_type") == "char" and not any(_inside_box(char, box) for box in boxes)

    # 表格范围先从正文抽取中排除，抑制串列和同一数据的双份索引。
    lines = page.filter(body_character).extract_text_lines()
    result = []
    for index, line in enumerate(lines):
        top, bottom = line["top"], line["bottom"]
        left, right = line["x0"], line["x1"]
        margin_key = None
        center_y = (top + bottom) / 2 - page.bbox[1]
        if center_y <= page.height * 0.10 or center_y >= page.height * 0.90:
            visible = "".join(char["text"] for char in line["chars"] if _visible_in_margin(char)).strip()
            center_x = ((left + right) / 2 - page.bbox[0]) / page.width
            anchored = center_x <= 0.28 or center_x >= 0.72 or abs(center_x - 0.5) <= 0.12
            prior_gap = top - lines[index - 1]["bottom"] if index else page.height
            following_gap = lines[index + 1]["top"] - bottom if index + 1 < len(lines) else page.height
            # 孤立的页码须同时满足边缘位置和间距。正文中间的数字、年份和专业代码保持原样。
            if (
                anchored
                and min(prior_gap, following_gap) >= 0.5 * (bottom - top)
                and _PRINTED_PAGE.fullmatch(visible)
            ):
                continue
            # 公开、内部等分发级别是文件内容，重复出现时仍须保留其页边标记。
            if len(visible) <= 80 and visible and not _ACCESS_MARK.search(line["text"]):
                edge = "top" if center_y < page.height / 2 else "bottom"
                margin_key = (edge, round(center_x * 50), round(center_y / 4), "".join(visible.split()))
        result.append(_PdfLine(top, left, line["text"], margin_key))
    return result


def _read_pdf_page(page: Page) -> _PdfPage:
    # 在表格和正文抽取前统一清掉倾斜字和同位复印字，避免水印落入表格单元格。
    clean = page.filter(_page_object).dedupe_chars()
    boxes = []
    tables = []
    for raw in clean.find_tables():
        parts = read_pdf_tables(raw)
        if parts is not None:
            boxes.append(raw.bbox)
            tables.extend(parts)
    return _PdfPage(page.page_number, page.height, _pdf_lines(clean, boxes), tables, bool(page.images))


def _parse_pdf(path: Path, output: _Blocks) -> None:
    pages = []
    repetitions: Counter[tuple[str, int, int, str]] = Counter()
    with pdfplumber.open(path) as document:
        for page in document.pages:
            layout = _read_pdf_page(page)
            pages.append(layout)
            repetitions.update({line.margin_key for line in layout.lines if line.margin_key is not None})
            page.close()

    previous: PdfTable | None = None
    for page in pages:
        output.start_page(page.number)
        events: list[tuple[float, float, str | PdfTable]] = [
            (line.top, line.left, line.text)
            for line in page.lines if line.margin_key is None or repetitions[line.margin_key] < 2
        ]
        events.extend((table.box[1], table.box[0], table) for table in page.tables)
        events.sort(key=lambda event: event[:2])
        for index, (top, _, value) in enumerate(events):
            if isinstance(value, str):
                output.line(value)
            else:
                table = value
                header, rows = table.headings, table.rows
                # 续表必须是本页第一个有效区域，并与上一页最后一个表的列界和数据形态吻合。
                if index == 0 and top <= page.height * 0.15 and previous and table.continues(previous):
                    header, rows = previous.headings, table.continuation_rows
                output.table([header, *rows], caption=table.caption)
                for note in table.notes:
                    output.line(note)
                if index == len(events) - 1 and table.box[3] >= page.height * 0.82 and not table.notes:
                    previous = replace(table, headings=header, rows=rows)
                    continue
            previous = None
        if not events:
            previous = None

    output.flush()
    if not output.items and any(page.has_images for page in pages):
        raise DocumentParseError("该 PDF 为纯图片扫描件，缺少可提取文本层，暂不支持直接索引")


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
