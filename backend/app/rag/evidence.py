"""为精排补足被分页或表格切开的上下文，原始切块与引用保持不变。"""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePath

from backend.app.db.models import KbChunk


@dataclass(frozen=True, slots=True)
class RerankPassage:
    """精排使用的临时文本和行匹配信号，不能替换数据库原文。"""

    doc_id: int
    text: str
    matched_row: bool


def prefer_matching_row(
    ordered: list[tuple[int, float]],
    passages: dict[int, RerankPassage],
) -> list[tuple[int, float]]:
    """只在高置信近同分时前置同一文件中命中行名的表格，其他名次和原始分值不变。"""
    if not ordered:
        return ordered
    first, score = ordered[0]
    if passages[first].matched_row or not 0.9 <= score <= 1:
        return ordered
    for index, (key, value) in enumerate(ordered[1:], start=1):
        if score - value > 0.01:
            break
        if passages[key].doc_id == passages[first].doc_id and passages[key].matched_row:
            return [ordered[index], *ordered[:index], *ordered[index + 1:]]
    return ordered


def _pairs(text: str) -> set[str]:
    """用连续字对比对行名及编号，忽略 PDF 换行，避免跨单元格拼出新词。"""
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())
    return set(re.findall(r"(?=(\w\w))", compact))


def is_heading(chunk: KbChunk) -> bool:
    """只扩展短标题或引导语，完整的短句仍作为独立条款。"""
    text = chunk.content.strip()
    return (
        chunk.block_type == "text"
        and 0 < len(text) <= 64
        and not re.search(r"[，。！？；,;!?]", text)
        and bool(chunk.section_title or re.search(r"[:：]", text))
    )


def continues_heading(
    query: str,
    heading: KbChunk,
    body: KbChunk,
) -> bool:
    """同文档紧邻正文须补充题名外的查询信息，不能借相似标题跨条、跨版本引证。"""
    if (
        heading.doc_id != body.doc_id
        or heading.chunk_index + 1 != body.chunk_index
        or heading.section_title != body.section_title
        or (not heading.section_title and body.block_type != "table")
    ):
        return False
    terms = _pairs(query)
    title_terms = _pairs(heading.content)
    return bool(terms & title_terms and (terms - title_terms) & _pairs(body.content))


def clause_query(query: str, title: str) -> str:
    """文号前有明确题名且唯一命中文档时，用题名和所问事项精排，避免封面挤掉正文。"""
    parts = re.split(r"[〔【\[]\s*(?:19|20)\d{2}\s*[〕】\]]\s*\d+\s*号", query)
    if len(parts) == 2:
        name = re.split(r"[（(]", PurePath(title).stem)[0].strip()
        subject = parts[1].strip(" \t\n）)》:：、，,")
        if len(name) >= 4 and name in parts[0] and len(_pairs(subject)) >= 2:
            return f"{name} {subject}"
    return query


def focus_rows(query: str, content: str) -> tuple[str, bool]:
    """仅在精排视图前置目标行，避免长表尾行被截断，同时标记有明确行名匹配的表。"""
    lines = content.splitlines()
    if len(lines) < 3 or not lines[1].lstrip().startswith("|"):
        return content, False
    terms = _pairs(query)
    # 排除表头及跨页重复表头，正文只移动最佳一行，其余保持原顺序。
    terms -= _pairs(lines[0])
    matches = [len(terms & _pairs(line)) for line in lines[2:]]
    best = max(matches)
    target = 2 + matches.index(best)
    # 仅同年或同一纯数字编号不能把另一行的数值当作所求指标。
    if best < 3 or all(pair.isdecimal() for pair in terms & _pairs(lines[target])):
        return content, False
    lines.insert(2, lines.pop(target))
    return "\n".join(lines), True
