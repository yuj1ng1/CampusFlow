"""跨流式分片校验内联引用，只把本轮召回的切块作为原文锚点。"""

import re
from collections.abc import Callable

_ANCHOR_PREFIXES = ("chunk_", "chunk_id:", "chunk_id=")
_ANCHOR_PREFIX = r"chunk_|chunk_id[:=][ \t]*"
_ANCHOR = re.compile(rf"\[({_ANCHOR_PREFIX})?(\d+)\]")
_PARTIAL_ANCHOR = re.compile(rf"(?:{_ANCHOR_PREFIX})?\d*")


class CitationStream:
    """普通字符直接下发，短暂缓存跨分片的方括号引用以核对 ID。"""

    def __init__(
        self,
        chunks: list[dict],
        emit: Callable[[str], None],
    ) -> None:
        self.ids = [row["chunk_id"] for row in chunks]
        self.allowed = set(self.ids)
        self.emit = emit
        self.pending = ""
        self.used: set[int] = set()

    def feed(self, delta: str) -> None:
        """兼容真实 chunk_id 和按检索顺序的数字角标，统一输出可点击的 ID。"""
        self.pending += delta
        while self.pending:
            head, opening, tail = self.pending.partition("[")
            if head:
                self.emit(head)
            if not opening:
                self.pending = ""
                return
            body, closing, rest = tail.partition("]")
            if not closing:
                if len(tail) < 32 and (
                    any(prefix.startswith(tail) for prefix in _ANCHOR_PREFIXES)
                    or _PARTIAL_ANCHOR.fullmatch(tail)
                ):
                    self.pending = "[" + tail
                    return
                self.emit("[")
                self.pending = tail
                continue
            match = _ANCHOR.fullmatch("[" + body + "]")
            if not match or len(body) > 28:
                self.emit("[")
                self.pending = tail
                continue
            index = int(match[2])
            if index not in self.allowed and not match[1] and 1 <= index <= len(self.ids):
                index = self.ids[index - 1]
            if index in self.allowed:
                self.used.add(index)
                self.emit(f"[chunk_{index}]")
            else:
                self.emit("〔引用未核实〕")
            self.pending = rest

    def finish(self) -> None:
        """结束时释放残余文本，未标出来源时提供实际检索到的原文入口。"""
        if self.pending:
            self.emit(self.pending)
        if self.ids and not self.used:
            self.emit("\n可核对的制度原文：" + " ".join(f"[chunk_{idx}]" for idx in self.ids[:5]))
