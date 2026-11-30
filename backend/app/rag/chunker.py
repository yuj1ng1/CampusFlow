"""在章节与页码边界内切分正文，按行保留超大表格。"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from backend.app.rag.parser import Block, BlockType, DocumentParseError

_MIN_TEXT = 500
_MAX_CHARS = 700
_OVERLAP = 80
_MAX_MYSQL_TEXT_BYTES = 65535


@dataclass(frozen=True, slots=True)
class Chunk:
    """保留来源元数据和可重复生成的文档内索引标识。"""

    chunk_index: int
    vector_point_id: str
    section_title: str | None
    page_no: int | None
    block_type: BlockType
    content: str


def _text_parts(content: str) -> Iterator[str]:
    start = 0
    while len(content) - start > _MAX_CHARS:
        stop = start + _MAX_CHARS
        boundary = max(content.rfind(mark, start + _MIN_TEXT - 1, stop) for mark in "\n。！？；!?")
        if boundary != -1:
            stop = boundary + 1
        yield content[start:stop].strip()
        start = stop - _OVERLAP
    yield content[start:].strip()


def _table_parts(content: str) -> Iterator[str]:
    if len(content) <= _MAX_CHARS:
        yield content
        return

    header, separator, *rows = content.splitlines()
    prefix = f"{header}\n{separator}"
    group: list[str] = []
    length = len(prefix)
    for row in rows:
        if group and length + len(row) + 1 > _MAX_CHARS:
            yield "\n".join([prefix, *group])
            group = []
            length = len(prefix)
        # 同一行不可切碎，每组都复制表头和分隔行以保留列语义。
        group.append(row)
        length += len(row) + 1
    yield "\n".join([prefix, *group])


def chunk_document(doc_id: int, blocks: Iterable[Block]) -> list[Chunk]:
    """依原文顺序生成从 0 递增的切块序号和对应的 Qdrant UUID。"""
    chunks: list[Chunk] = []
    for block in blocks:
        split = _table_parts if block.block_type == "table" else _text_parts
        for content in split(block.content):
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
