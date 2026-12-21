"""在模型上下文和核验说明中区分制度来源、条款重叠与查询事实。"""

import re
from typing import Any

from backend.app.agent.state import AgentState

_TICKET_MARK = re.compile(r"\[(?:chunk_|chunk_id[:=]|citation:)\s*(-?\d+)\]", re.IGNORECASE)
_MIN_OVERLAP = 32
_ARTICLE = r"第[零〇一二三四五六七八九十百两\d]+条"
_REQUIRES = re.compile(
    r"(?<![不无免非必])(?:除了?|应当|应|必须|须|需)(?:同时)?(?:符合|满足|具备|遵守)"
    rf"本(?:办法|规定|细则|条例|章程|规程|制度|规则)({_ARTICLE})(?!之[一二三四五六七八九十\d])"
)


def prerequisite_links(chunks: list[dict]) -> list[dict]:
    """只标出同一文件已召回条文之间的明示要求，具体适用性仍须结合原文判断。"""
    articles: dict[tuple[int, str], list[dict]] = {}
    for row in chunks:
        section = (row.get("section_title") or "").split("/")[-1].strip()
        if (
            row.get("block_type") == "text"
            and type(row.get("doc_id")) is int
            and type(row.get("chunk_id")) is int
            and re.fullmatch(_ARTICLE, section)
        ):
            articles.setdefault((row["doc_id"], section), []).append(row)

    links = []
    for (doc_id, article), parts in articles.items():
        # 汇编内可能有多份办法各自从第一条开始编号，来源或目标有歧义时不推断关系。
        if len({part["section_title"] for part in parts}) != 1:
            continue
        for row in parts:
            text = re.sub(r"\s+", "", row.get("content") or "")
            for target in dict.fromkeys(_REQUIRES.findall(text)):
                refs = articles.get((doc_id, target), [])
                if target == article or len({ref["section_title"] for ref in refs}) != 1:
                    continue
                links.append(
                    {
                        "引用条款": article,
                        "引用块": row["chunk_id"],
                        "前置条款": target,
                        "原文候选": [ref["chunk_id"] for ref in refs],
                    }
                )
    return links


def policy_view(chunks: list[dict]) -> list[dict]:
    """向模型展示本轮引用。相同章节的重复前缀只展示一次，原始证据与工具结果保持完整。"""
    fields = ("chunk_id", "doc_title", "section_title", "page_no", "content")
    visible = []
    sections: dict[tuple[int, str], list[str]] = {}
    for row in chunks:
        view = {key: row.get(key) for key in fields}
        visible.append(view)
        text = row.get("content", "")
        if (
            row.get("block_type") != "text"
            or row.get("doc_id") is None
            or not row.get("section_title")
            or len(text) <= _MIN_OVERLAP
        ):
            continue

        # 连续切块保留了前一块的结尾。这部分信息应在含完整上下文的原块上引用。
        previous = sections.setdefault((row["doc_id"], row["section_title"]), [])
        overlap = 0
        for source in previous:
            start = source.rfind(text[:_MIN_OVERLAP])
            if start > 0 and text.startswith(source[start:]):
                overlap = max(overlap, len(source) - start)
        if overlap and text[overlap:].strip():
            view["content"] = text[overlap:].lstrip()
        previous.append(text)
    return visible


def ground_ticket(state: AgentState, args: dict) -> dict:
    """让人工核验说明与工单共用同一组由模型选中、且本轮实际召回的制度引用。"""
    selected = args.get("citations")
    checks = args.get("evidence_json")
    if not isinstance(selected, list) or not isinstance(checks, dict):
        return args
    valid = {row["chunk_id"] for row in state["retrieved_chunks"]}
    ids = list(dict.fromkeys(key for key in selected if type(key) is int and key in valid))

    # 保留已验证的逐项引用。自由文本中的角标不能绕过结构化引用白名单。
    allowed = {str(key) for key in ids}
    used: set[str] = set()

    def checked_marker(match: re.Match[str]) -> str:
        key = match[1]
        if key not in allowed:
            return ""
        used.add(key)
        return f"[chunk_{key}]"

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return _TICKET_MARK.sub(checked_marker, value).strip()
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        return value

    # 独立展示核验说明时也能定位原文，不把未选中的候选自动当作适用条款。
    evidence = clean({key: value for key, value in checks.items() if key != "制度引用角标"})
    missing = [key for key in ids if str(key) not in used]
    if missing:
        evidence["制度引用角标"] = " ".join(f"[chunk_{key}]" for key in missing)
    result = {**args, "citations": ids, "evidence_json": evidence}
    if isinstance(args.get("conclusion"), str):
        result["conclusion"] = clean(args["conclusion"])
    return result
