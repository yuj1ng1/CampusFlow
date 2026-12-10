"""按章节、物理页和模型输入预算切分正文与表格。"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from backend.app.rag.parser import Block, BlockType, DocumentParseError, _table_markdown

_MIN_TEXT = 500
_MAX_CHARS = 700
_OVERLAP = 80
_MAX_MYSQL_TEXT_BYTES = 65535
# 精排模型的 512 token 窗口共享查询和文档，保留 96 个查询 token 及 3 个特殊 token。
_DOCUMENT_TOKENS = 512 - 96 - 3
_PREFIX_TOKENS = 192
_MARKDOWN_CELL = re.compile(r"(?<!\\)\|")
_IDENTITY_COLUMN = re.compile(
    r"序号|编号|(?:院系|院校|学院|[系院]所|专业)(?:名称|代码)?|类别|代码|名称|(?:接收|申请)?年级|学年",
)


@dataclass(frozen=True, slots=True)
class Chunk:
    """保留来源元数据和可重复生成的文档内索引标识。"""

    chunk_index: int
    vector_point_id: str
    section_title: str | None
    page_no: int | None
    block_type: BlockType
    content: str


def estimate_tokens(text: str) -> int:
    """按每个非空白汉字、字母、数字和标点最多一个 WordPiece 保守计数。"""
    return sum(not char.isspace() for char in text)


def _budget_stop(text: str, start: int, stop: int, budget: int, *, escape_pipes: bool = False) -> int:
    for index in range(start, stop):
        char = text[index]
        budget -= int(not char.isspace()) + int(escape_pipes and char == "|")
        if budget < 0:
            return index
    return stop


def retrieval_prefix(title: str, section: str | None) -> tuple[str, ...]:
    """与实际检索拼接共用前缀预算，保留文档名开头和靠近正文的条款名。"""
    parts = tuple(value for value in (title, section) if value)
    if sum(map(estimate_tokens, parts)) <= _PREFIX_TOKENS:
        return parts
    title_budget = max(_PREFIX_TOKENS // 2, _PREFIX_TOKENS - estimate_tokens(section or ""))
    short_title = title[:_budget_stop(title, 0, len(title), title_budget)].rstrip()
    reverse = (section or "")[::-1]
    stop = _budget_stop(reverse, 0, len(reverse), _PREFIX_TOKENS - estimate_tokens(short_title))
    return tuple(value for value in (short_title, reverse[:stop][::-1].lstrip()) if value)


def _text_parts(content: str, budget: int) -> Iterator[str]:
    start = 0
    while start < len(content):
        stop = _budget_stop(content, start, min(start + _MAX_CHARS, len(content)), budget)
        if stop == len(content):
            yield content[start:].strip()
            return
        minimum = _MIN_TEXT if stop - start == _MAX_CHARS else (stop - start) * 3 // 4
        boundary = max(content.rfind(mark, start + minimum - 1, stop) for mark in "\n。！？；!?")
        if boundary != -1:
            stop = boundary + 1
        yield content[start:stop].strip()
        start = stop - min(_OVERLAP, (stop - start) // 2)


def _cells(line: str) -> list[str]:
    return [cell.strip().replace(r"\|", "|") for cell in _MARKDOWN_CELL.split(line)[1:-1]]


def _split_cell(
    key_headers: list[str],
    keys: list[str],
    header: str,
    value: str,
    column: int,
    budget: int,
) -> Iterator[str]:
    headers = [*key_headers, header]
    remaining = budget - estimate_tokens(_table_markdown([headers, [*keys, ""]]))
    if remaining < 32:
        # 极长列名先按原顺序保存，再以同一列序号关联后续值，避免为迁就前缀丢弃原文。
        yield from _split_cell(key_headers, keys, f"第{column}列列名", header, column, budget)
        headers = [*key_headers, f"第{column}列"]
        remaining = budget - estimate_tokens(_table_markdown([headers, [*keys, ""]]))

    start = 0
    while start < len(value):
        stop = _budget_stop(value, start, min(len(value), start + _MAX_CHARS), remaining, escape_pipes=True)
        yield _table_markdown([headers, [*keys, value[start:stop]]])
        start = stop
    if not value:
        yield _table_markdown([headers, [*keys, ""]])


def _wide_row(
    headers: list[str],
    row: list[str],
    row_number: int,
    budget: int,
) -> Iterator[str]:
    key_count = 1
    while key_count < len(headers) - 1 and _IDENTITY_COLUMN.fullmatch(headers[key_count]):
        key_count += 1
    key_headers, keys = headers[:key_count], row[:key_count]
    identity = _table_markdown([key_headers, keys])
    if len(headers) == 1 or not any(keys) or estimate_tokens(identity) > budget // 2:
        # 序号空缺或定位列自身过长时，用原行号串联各列，同时把原定位值作为数据保留下来。
        key_count = 0
        key_headers, keys = ["表内行号"], [str(row_number)]

    start = key_count
    while start < len(headers):
        stop = start + 1
        group = ""
        while stop <= len(headers):
            candidate = _table_markdown([[*key_headers, *headers[start:stop]], [*keys, *row[start:stop]]])
            if estimate_tokens(candidate) > budget or len(candidate) > _MAX_CHARS:
                break
            group = candidate
            stop += 1
        if group:
            yield group
            start = stop - 1
        else:
            yield from _split_cell(key_headers, keys, headers[start], row[start], start + 1, budget)
            start += 1


def _table_parts(content: str, budget: int) -> Iterator[str]:
    if len(content) <= _MAX_CHARS and estimate_tokens(content) <= budget:
        yield content
        return

    header, separator, *rows = content.splitlines()
    prefix = f"{header}\n{separator}"
    prefix_cost = estimate_tokens(prefix)
    headers = _cells(header)
    group: list[str] = []
    length = len(prefix)
    cost = prefix_cost
    if not rows:
        yield from _wide_row(headers, [""] * len(headers), 1, budget)
        return

    for index, row in enumerate(rows, 1):
        row_cost = estimate_tokens(row)
        if group and (length + len(row) + 1 > _MAX_CHARS or cost + row_cost > budget):
            yield "\n".join([prefix, *group])
            group = []
            length = len(prefix)
            cost = prefix_cost
        if prefix_cost + row_cost > budget or len(prefix) + len(row) + 1 > _MAX_MYSQL_TEXT_BYTES // 4:
            values = _cells(row)
            row_headers = [*headers, *(f"第{i + 1}列" for i in range(len(headers), len(values)))]
            values.extend([""] * (len(row_headers) - len(values)))
            yield from _wide_row(row_headers, values, index, budget)
            continue
        group.append(row)
        length += len(row) + 1
        cost += row_cost
    if group:
        yield "\n".join([prefix, *group])


def chunk_document(doc_id: int, blocks: Iterable[Block], *, title: str = "") -> list[Chunk]:
    """计入实际入库标题，保留原文位置并生成稳定的切块序号和 Qdrant UUID。"""
    chunks: list[Chunk] = []
    for block in blocks:
        split = _table_parts if block.block_type == "table" else _text_parts
        prefix = retrieval_prefix(title, block.section_title)
        budget = _DOCUMENT_TOKENS - sum(map(estimate_tokens, prefix))
        for content in split(block.content, budget):
            if not content:
                continue
            if len(content.encode("utf-8")) > _MAX_MYSQL_TEXT_BYTES:
                raise DocumentParseError("表头与单行内容超过数据库上限，无法保留完整表格")
            index = len(chunks)
            chunks.append(
                Chunk(
                    chunk_index=index,
                    vector_point_id=str(uuid5(NAMESPACE_URL, f"campusflow/kb/{doc_id}/{index}")),
                    section_title=block.section_title,
                    page_no=block.page_no,
                    block_type=block.block_type,
                    content=content,
                ),
            )
    return chunks
