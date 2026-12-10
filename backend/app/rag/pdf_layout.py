"""以 PDF 网格坐标恢复横向合并表头和纵向合并数据。"""

import re
from dataclasses import dataclass
from itertools import pairwise

from pdfplumber.table import Table

Box = tuple[float, float, float, float]
Column = tuple[float, float]
_GRID_TOLERANCE = 3.0
_NUMBER = re.compile(r"[<>≤≥＜＞≈±+\-]?\s*\d+(?:[.,:/－–-]\d+)*(?:\s*[%％分人元名])?")
_SUMMARY = re.compile(r"[合总小]计[：:]?")
_CJK_WRAP = re.compile(r"(?<=[\u3400-\u9fff])\s*\n\s*(?=[\u3400-\u9fff])")


@dataclass(frozen=True, slots=True)
class _Cell:
    box: Box
    text: str


@dataclass(frozen=True, slots=True)
class PdfTable:
    """携带列界、候选表头和数据，供相邻物理页核对续表。"""

    box: Box
    columns: tuple[Column, ...]
    headings: list[str]
    rows: list[list[str]]
    continuation_rows: list[list[str]]
    caption: str
    notes: tuple[str, ...]

    def continues(self, previous: "PdfTable") -> bool:
        """在列界吻合且首行具有数据特征时继承已有表头。"""
        if self.caption or not self.continuation_rows or len(self.columns) != len(previous.columns):
            return False
        first_row = self.continuation_rows[0]
        return (
            all(
                abs(edge - prior) <= _GRID_TOLERANCE
                for column, previous_column in zip(self.columns, previous.columns, strict=True)
                for edge, prior in zip(column, previous_column, strict=True)
            )
            and first_row != previous.headings
            and any(
                _NUMBER.fullmatch(value) and any(_NUMBER.fullmatch(row[index]) for row in previous.rows)
                for index, value in enumerate(first_row)
            )
        )


def _column_overlap(span: Column, column: Column) -> bool:
    overlap = min(span[1], column[1]) - max(span[0], column[0])
    return overlap >= min(span[1] - span[0], column[1] - column[0]) / 2


def _columns(cells: list[_Cell]) -> tuple[Column, ...]:
    spans = {(cell.box[0], cell.box[2]) for cell in cells if cell.text}
    leaves: list[Column] = []
    # 窄的有字单元格优先提供列界。覆盖已有列的宽单元格是合并格，空边框不建列。
    for span in sorted(spans, key=lambda span: (span[1] - span[0], span[0])):
        if not any(_column_overlap(span, column) for column in leaves):
            leaves.append(span)
    return tuple(sorted(leaves))


def _column_indices(cell: _Cell, columns: tuple[Column, ...]) -> list[int]:
    left, _, right, _ = cell.box
    return [index for index, span in enumerate(columns) if _column_overlap((left, right), span)]


def _full_width(cell: _Cell, box: Box) -> bool:
    return abs(cell.box[0] - box[0]) <= _GRID_TOLERANCE and abs(cell.box[2] - box[2]) <= _GRID_TOLERANCE


def _empty_form(raw_rows: list[list[_Cell]]) -> bool:
    """识别仅由字段名、同宽空白数据行和空合计组成的表单。"""
    empty_rows = [index for index, row in enumerate(raw_rows) if not any(cell.text for cell in row)]
    if not empty_rows or empty_rows[0] == 0:
        return False
    first_empty = empty_rows[0]
    signature = tuple((cell.box[0], cell.box[2]) for cell in raw_rows[first_empty])
    if len(signature) < 2:
        return False

    same_grid = [
        row for row in raw_rows[:first_empty]
        if tuple((cell.box[0], cell.box[2]) for cell in row) == signature
    ]
    return (
        len(same_grid) == 1
        and same_grid[0] is raw_rows[first_empty - 1]
        and not any(_NUMBER.fullmatch(cell.text) for cell in same_grid[0])
        and all(
            not cell.text or _SUMMARY.fullmatch(cell.text)
            for row in raw_rows[first_empty:] for cell in row
        )
    )


def _header_bottom(
    rows: list[list[_Cell]],
    columns: tuple[Column, ...],
) -> float:
    bottom = max(cell.box[3] for cell in rows[0] if cell.text)
    parents = [cell for cell in rows[0] if cell.text and len(_column_indices(cell, columns)) > 1]
    for row in rows[1:]:
        row_top = row[0].box[1]
        if row_top < bottom:
            parents.extend(cell for cell in row if cell.text and len(_column_indices(cell, columns)) > 1)
            continue
        # 垂直合并格已经给出边界。只有整层等高且下层确实细分父列时才延长表头。
        if row_top > bottom or not parents:
            break
        children = [cell for cell in row if cell.text and not _NUMBER.fullmatch(cell.text)]
        if not any(
            sum(
                child.box[0] >= parent.box[0] - _GRID_TOLERANCE
                and child.box[2] <= parent.box[2] + _GRID_TOLERANCE
                for child in children
            ) >= 2
            for parent in parents if parent.box[3] == row_top
        ):
            break
        bottom = max(cell.box[3] for cell in children)
        parents = [cell for cell in children if len(_column_indices(cell, columns)) > 1]
    return bottom


def _headings(cells: list[_Cell], columns: tuple[Column, ...]) -> list[str]:
    names: list[list[str]] = [[] for _ in columns]
    for cell in cells:
        label = " ".join(cell.text.splitlines()).strip()
        for index in _column_indices(cell, columns):
            if label and label not in names[index]:
                names[index].append(label)
    return ["-".join(labels) for labels in names]


def _expand_group_cell(cell: _Cell, blanks: set[Box], boundaries: set[float]) -> _Cell:
    left, top, right, bottom = cell.box
    if not cell.text or top in boundaries or bottom in boundaries:
        return cell
    # 居中的首列标签有时被画成三段矩形。两侧必须是同列紧邻空格，外沿还须对齐数据行线。
    before = next((box for box in blanks if box[0] == left and box[2:] == (right, top)), None)
    after = next((box for box in blanks if box[:3] == (left, bottom, right)), None)
    if before and after and before[1] in boundaries and after[3] in boundaries:
        return _Cell((left, before[1], right, after[3]), cell.text)
    return cell


def _body_rows(rows: list[list[_Cell]], columns: tuple[Column, ...]) -> list[list[str]]:
    if not rows:
        return []
    boundaries = {row[0].box[1] for row in rows if len(row) > 1}
    boundaries.add(max(cell.box[3] for row in rows for cell in row))
    blanks = {cell.box for row in rows for cell in row if not cell.text}
    by_column: list[list[_Cell]] = [[] for _ in columns]
    for row in rows:
        for cell in row:
            if not cell.text:
                continue
            indices = _column_indices(cell, columns)
            if not indices:
                continue
            index = indices[0]
            if index == 0 and len(indices) == 1 and len(row) == 1:
                cell = _expand_group_cell(cell, blanks, boundaries)
            by_column[index].append(cell)

    result = []
    for row in rows:
        top = row[0].box[1]
        if not any(cell.text for cell in row):
            continue
        if len(row) == 1 and not any(cell.box[1] == top for cells in by_column for cell in cells):
            continue
        # 按几何跨度补齐纵向合并格。空格没有覆盖当前行的合并格时保持为空。
        values = [
            " ".join(cell.text for cell in cells if cell.box[1] <= top < cell.box[3])
            for cells in by_column
        ]
        if any(values):
            result.append(values)
    return result


def _rectangular_grid(row: list[_Cell], box: Box) -> tuple[Column, ...]:
    if (
        len(row) < 2
        or row[0].box[0] != box[0]
        or row[-1].box[2] != box[2]
        or len({cell.box[3] for cell in row}) != 1
        or any(left.box[2] != right.box[0] for left, right in pairwise(row))
    ):
        return ()
    return tuple((cell.box[0], cell.box[2]) for cell in row)


def _subgrids(rows: list[list[_Cell]], box: Box) -> list[list[list[_Cell]]]:
    parts = []
    start = 0
    grids = [_rectangular_grid(row, box) for row in rows]
    for index in range(1, len(rows) - 1):
        previous, current, following = grids[index - 1:index + 2]
        if not previous or not current or current != following:
            continue
        if any(_NUMBER.fullmatch(cell.text) for cell in rows[index]):
            continue
        if not any(_NUMBER.fullmatch(cell.text) for cell in rows[index + 1]):
            continue
        # 边线相接的独立子表可能被识别为一张表，完整换列或子表中的再次换表头提供分界。
        narrower = len(current) < len(previous) and {edge for span in current for edge in span} <= {
            edge for span in previous for edge in span
        }
        new_header = start > 0 and current == previous and any(
            _NUMBER.fullmatch(cell.text) for cell in rows[index - 1]
        )
        if narrower or new_header:
            parts.append(rows[start:index])
            start = index
    parts.append(rows[start:])
    return parts


def read_pdf_tables(table: Table) -> list[PdfTable] | None:
    """还原候选网格，空列表抑制空白表单，None 将单列表区域交还正文。"""
    raw_rows = [
        [_Cell(box, _CJK_WRAP.sub("", value.strip())) for box, value in zip(row.cells, values, strict=True)
         if box is not None and value is not None]
        for row, values in zip(table.rows, table.extract(), strict=True)
    ]
    if not raw_rows or _empty_form(raw_rows):
        return []
    filled = [row for row in raw_rows if any(cell.text for cell in row)]
    if not filled:
        return []

    caption = ""
    if len(filled[0]) == 1 and _full_width(filled[0][0], table.bbox) and any(
        len(row) > 1 for row in filled[1:]
    ):
        caption = filled.pop(0)[0].text
    notes: list[str] = []
    while len(filled) > 1 and len(filled[-1]) == 1 and _full_width(filled[-1][0], table.bbox):
        if not any(len(row) > 1 for row in filled[:-1]):
            break
        notes.append(filled.pop()[0].text)

    cells = [cell for row in filled for cell in row]
    columns = _columns(cells)
    if len(columns) == 1 and any(len(cell.text) >= 18 or "。" in cell.text for cell in cells):
        # 单列表边框可能包住了整段正文，交还页面文本抽取以保留段落顺序。
        return None
    candidates = _subgrids(filled, table.bbox)
    results = []
    for index, rows in enumerate(candidates):
        cells = [cell for row in rows for cell in row]
        columns = _columns(cells)
        top, last = rows[0][0].box[1], rows[-1][0].box[1]
        bottom = _header_bottom(rows, columns)
        header = _headings([cell for cell in cells if cell.box[1] < bottom], columns)
        body = _body_rows([row for row in raw_rows if bottom <= row[0].box[1] <= last], columns)
        continuation = []
        if any(_NUMBER.fullmatch(cell.text) for cell in rows[0]):
            # 续表的首批数据行也可能共享纵向合并格，恢复时按数据行重跑几何映射。
            continuation = _body_rows([row for row in raw_rows if top <= row[0].box[1] <= last], columns)
        # 首尾使用物理外框判断跨页，子表使用各自行起始坐标排序。
        first = table.bbox[1] if index == 0 else top
        final = index == len(candidates) - 1
        end = table.bbox[3] if final else candidates[index + 1][0][0].box[1]
        box = (table.bbox[0], first, table.bbox[2], end)
        tail = tuple(reversed(notes)) if final else ()
        results.append(PdfTable(box, columns, header, body, continuation, caption if index == 0 else "", tail))
    return results
