"""从用户原话与已授权检索结果派生比较范围，不向断点写入新字段。"""

import re
from dataclasses import dataclass

from backend.app.agent.state import AgentState, recent_messages
from backend.app.core.mcp_contract import SEARCH, WEB
from backend.app.rag.metadata import infer_category, infer_metadata

YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_URL = re.compile(r"https?://[^\s，。；！？、<>]+", re.I)
_COMPARE = re.compile(r"对照|比较|对比|比对|区别|差异|一致|变化|改变|改了|不同|分别|两版|再查")
_WEB = re.compile(r"网页|网站|官网|站点|网上|在线通知|链接|网址|联网|上网|抓取|爬取|\b(?:url|web)\b", re.I)


@dataclass(frozen=True)
class Scope:
    """对照对象只来自用户消息，历史链接需本轮明确回指。"""

    years: tuple[str, ...]
    compare: bool
    external: bool
    offline: bool
    urls: tuple[str, ...]


def scope(state: AgentState) -> Scope:
    """区分来源描述、实际联网要求和版本选择。"""
    query = state["query"]
    offline = bool(re.search(
        r"(?:不(?:要|用|必|需|再)?|别|无需|禁止)(?:再|去)?(?:联网|上网|查网页|抓取|访问|看网站)|"
        r"(?:归档|已入库|本地|库内|已收录).{0,8}(?:网页|通知)|只(?:看|查|用)校内",
        query,
    ))
    urls = _URL.findall(query)
    if not urls and re.search(r"(?:刚才|上面|上轮|上一条|之前|那个|该|这个)的?(?:链接|网址|网页|通知)", query):
        for msg in reversed(recent_messages(state)[-4:]):
            if msg["role"] == "user" and (urls := _URL.findall(msg["content"])):
                break
    if offline:
        urls = []
    positive = re.sub(r"(?:不(?:要|用|必|需|再)?|别|无需)(?:再)?(?:对照|比较|对比|比对)", "", query)
    compare = bool(_COMPARE.search(positive))
    external = not offline and bool(urls or (
        _WEB.search(query) and (
            compare or re.search(r"抓取|爬取|联网|上网|(?:查|核对|读取|访问|打开).{0,6}(?:网页|官网|网站|链接)", query)
        )
    ))
    return Scope(
        years=tuple(dict.fromkeys(YEAR.findall(_URL.sub("", query)))),
        compare=compare,
        external=external,
        offline=offline,
        urls=tuple(urls),
    )


def stagnant(observations: list[dict]) -> bool:
    """连续两轮没有新增片段才判为停滞，缺失旧断点明细时不推断。"""
    if len(observations) < 3:
        return False
    seen = set()
    for index, item in enumerate(observations):
        if item["tool"] != SEARCH or "chunk_ids" not in item:
            return False
        ids = set(item["chunk_ids"])
        if index >= len(observations) - 2 and ids - seen:
            return False
        seen.update(ids)
    return True


def relevant(query: str, row: dict) -> bool:
    """只把正文含问题词组的片段作为候选，版号和题名不能独立证明条款。"""
    content = row.get("content") or ""
    clauses = re.findall(r"第[一二三四五六七八九十百零0-9]+条", query)
    if clauses and not any(clause in content for clause in clauses):
        return False
    return any(
        word in content and word not in {"规定", "办法", "管理", "学生", "制度", "是否"}
        for word in re.findall(r"(?=([一-龥]{2}))", query)
    )


def evidence_gap(state: AgentState) -> str:
    """题名确认版本，正文提及其他年份不能证明取得该版原件。"""
    decision = state.get("intent_decision") or {}
    if decision.get("intent") in {"academic_query", "approval_workflow"}:
        return ""
    request = scope(state)
    if request.external and request.compare:
        if not any(item["tool"] == WEB and item.get("text") for item in state["observations"]):
            return "尚未核验网页通知" if request.urls else "未提供网页通知网址，请补充链接"
        if not state["retrieved_chunks"]:
            return "缺少可核对的制度原文"
    titles = re.findall(r"《([^》]+)》", state["query"])
    if request.compare and len(set(titles)) >= 2:
        for title in titles:
            if not any(
                title in (row.get("doc_title") or "") and relevant(state["query"], row)
                for row in state["retrieved_chunks"]
            ):
                return f"尚缺《{title}》的直接依据"
    if missing := missing_versions(state, request):
        return "缺少可确认版本的原文（" + "、".join(missing) + "年）"
    return ""


def missing_versions(state: AgentState, request: Scope) -> list[str]:
    """只核对用户明确要求比较的版本，不能把两份不同制度的发布日期当作版本。"""
    if not request.compare or len(request.years) != 2 or request.external:
        return []
    if re.search(r"两版|版本|\d版|历史版|比较\d{4}", state["query"]):
        category = infer_category(state["query"])
        versions = set()
        for row in state["retrieved_chunks"]:
            meta = infer_metadata(row.get("doc_title") or "")
            if category != "general" and meta.category not in (category, "general"):
                continue
            if relevant(state["query"], row):
                versions.add(str(meta.effective_year))
        return [year for year in request.years if year not in versions]
    return []


def verified_excerpt(state: AgentState, draft: str) -> str:
    """缺证时仅输出能在对应切块逐字定位的引文，阻止模型先流出无依据结论。"""
    sources = {str(row["chunk_id"]): row for row in state["retrieved_chunks"]}
    lines = []
    for quote, key in re.findall(r"「([^「」]{4,500})」\s*\[chunk_(\d+)\]", draft):
        source = sources.get(key)
        if not source or not quote.strip() or not relevant(state["query"], source):
            continue
        if "".join(quote.split()) in "".join(source.get("content", "").split()):
            lines.append(f"《{source.get('doc_title') or '制度'}》原文「{quote}」[chunk_{key}]")
    return "\n".join(dict.fromkeys(lines))


def clauses_complete(state: AgentState) -> bool:
    """仅在点名的文件和条号均有对应正文时跳过下一轮规划。"""
    query = state["query"]
    titles = set(re.findall(r"《([^》]+)》", query))
    clauses = set(re.findall(r"第[一二三四五六七八九十百零0-9]+条", query))
    if len(titles) < 2 or not clauses or evidence_gap(state):
        return False
    return all(
        any(
            title in row["doc_title"] and clause in row["content"]
            for row in state["retrieved_chunks"]
        )
        for title in titles for clause in clauses
    )
