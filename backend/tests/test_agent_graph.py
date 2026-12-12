"""用仅存在于测试中的确定性模型驱动真实 LangGraph 节点、路由与熔断。"""

import asyncio
import json
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.agent import state as agent_state
from backend.app.agent.checkpoint import thread_config
from backend.app.agent.citations import CitationStream
from backend.app.agent.compressor import compress, needs_compression, visible_text
from backend.app.agent.graph import Workflow
from backend.app.agent.planning import context
from backend.app.agent.state import new_turn
from backend.app.agent.tracer import Span
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL, WEB
from backend.app.db.models import SysUser

STUDENT = SysUser(
    id=1,
    username="fixture",
    role="student",
    student_no="20230101",
)


def router_output(question: str, **overrides) -> dict:
    """构造严格的路由响应，允许用例覆盖意图、槽位或澄清标记。"""
    return {
        "intent": "policy_qa",
        "confidence": 0.9,
        "rewritten_query": question,
        "sub_queries": [],
        "slots": {},
        "needs_clarification": False,
        "clarification_question": None,
        **overrides,
    }


class ScriptedModel:
    """仅供测试指定工具序列，记录调用内容以复核多轮上下文与驳回意见。"""

    def __init__(self, actions=(), *, decisions=()):
        self.actions = deque(actions)
        self.decisions = deque(decisions)
        self.router_inputs = []
        self.inputs = []
        self.stream_inputs = []
        self.compressions = []

    async def chat(
        self,
        messages,
        *,
        tools=None,
        response_format=None,
    ):
        usage = {"prompt_tokens": 7, "completion_tokens": 2}
        calls, content = [], ""
        if response_format:
            assert response_format == {"type": "json_object"} and not tools
            self.router_inputs.append(messages)
            question = json.loads(messages[-1]["content"])["本轮问题"]
            decision = self.decisions.popleft() if self.decisions else router_output(question)
            if isinstance(decision, Exception):
                raise decision
            content = decision if isinstance(decision, str) else json.dumps(decision)
        elif tools:
            self.inputs.append(messages)
            action = self.actions.popleft() if self.actions else None
            if action:
                name, args = action
                calls.append(
                    SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(args)))
                )
        else:
            self.compressions.append(messages)
            content = "保留关键事实和引用的测试摘要"
        return SimpleNamespace(
            usage=usage,
            choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls))],
        )

    async def stream_chat(
        self,
        messages,
        on_token,
    ):
        self.stream_inputs.append(messages)
        payload = json.loads(messages[-1]["content"])
        items = payload["可用引用"]
        review = payload["人工决议"]
        on_token("已根据依据复核")
        if items:
            on_token(f"[chunk_{items[0]['chunk_id']}]")
        if review:
            on_token("，需按意见补充：" + review["comment"])
        return {"prompt_tokens": 11, "completion_tokens": 4}


class LocalTrace:
    @asynccontextmanager
    async def step(
        self,
        state,
        name,
    ):
        yield Span()


class FixtureTools:
    def __init__(self, results):
        self.results = deque(results)
        self.calls = []

    async def call(
        self,
        state,
        name,
        args,
        *,
        phase,
    ):
        self.calls.append((name, args))
        result = self.results.popleft()
        if isinstance(result, Exception):
            raise result
        return result


def run_graph(
    model,
    tools,
    question="查询教务依据",
):
    async def run():
        graph = Workflow(
            model,
            tools,
            LocalTrace(),
        ).build(InMemorySaver())
        config = thread_config("fixture-session")
        state = new_turn(
            "fixture-session",
            "fixture-turn",
            STUDENT,
            question,
        )
        events = [
            event
            async for event in graph.astream(
                state,
                config,
                stream_mode="custom",
            )
        ]
        return events, (await graph.aget_state(config)).values

    return asyncio.run(run())


def _chunk(
    idx,
    title,
    content,
):
    return {
        "chunk_id": idx,
        "doc_id": idx,
        "doc_title": title,
        "section_title": "第五条",
        "page_no": idx,
        "snippet": content[:240],
        "content": content,
    }


def test_reference_hint_supports_targeted_followup_and_deduplicates_chunks() -> None:
    main = _chunk(
        1,
        "主办法.pdf",
        "办理要求详见《课程附件》第二条。",
    )
    appendix = _chunk(
        2,
        "课程附件.pdf",
        "初修状态以档案记载为准。",
    )
    tools = FixtureTools([{"items": [main]}, {"items": [main, appendix]}])
    model = ScriptedModel(
        [(SEARCH, {"query": "课程"}), (SEARCH, {"query": "课程附件 第二条"})]
    )
    events, state = run_graph(model, tools)
    assert [name for name, _ in tools.calls] == [SEARCH, SEARCH]
    assert tools.calls[1][1]["query"] == "课程附件 第二条"
    feedback = json.loads(model.inputs[1][-1]["content"])["系统反馈"]
    assert "候选援引：课程附件 第二条" in feedback
    assert [c["chunk_id"] for c in state["retrieved_chunks"]] == [1, 2]
    assert [k for k, _ in events].count("token") == 2


def test_reference_hint_can_be_ignored_when_the_requested_condition_is_verified() -> None:
    source = _chunk(
        1,
        "校内活动办法.pdf",
        "活动报名需登记校内邮箱。场地设备保养另见《设备维护手册》。",
    )
    model = ScriptedModel([(SEARCH, {"query": "活动报名 材料"})])
    tools = FixtureTools([{"items": [source]}])
    _, state = run_graph(
        model,
        tools,
        "报名校内活动需要登记什么？",
    )
    feedback = json.loads(model.inputs[1][-1]["content"])["系统反馈"]
    assert "候选援引：设备维护手册" in feedback
    assert len(tools.calls) == state["step_count"] == 1


def test_planner_receives_coverage_and_aggregate_guidance() -> None:
    model = ScriptedModel()
    run_graph(model, FixtureTools([{"items": []}]), "核验本学年的申报条件")

    prompt = model.inputs[0][0]["content"]
    assert "必须按缺失主题补查" in prompt and "对应权重" in prompt
    assert "COUNT(*)" in prompt and "is_failed = 1" in prompt
    assert "按 semester 和 course_type 分组" in prompt and "外层 WHERE" in prompt
    assert "区分资格预审和最终评审" in prompt
    assert "表示该范围无挂科记录" in prompt
    assert "verified = 1" in prompt
    assert "COALESCE(SUM(recognized_credits), 0)" in prompt
    assert "预审单使用 SQL 返回的合计" in prompt


def test_spoken_holiday_question_searches_calendar_and_supplies_beijing_date(monkeypatch) -> None:
    utc_after_beijing_midnight = datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(
        agent_state,
        "datetime",
        SimpleNamespace(now=lambda tz: utc_after_beijing_midnight.astimezone(tz)),
    )
    source = _chunk(30, "学年校历.md", "寒假日期按本学年校历安排。")
    model = ScriptedModel(
        decisions=[router_output("今年几号放假？校历寒假、暑假日期", slots={"category": "calendar"})]
    )
    tools = FixtureTools([{"items": [source]}])

    events, state = run_graph(model, tools, "今年几号放假")

    assert len(model.inputs) == 1 and state["step_count"] == 1
    assert [name for name, _ in tools.calls] == [SEARCH]
    assert tools.calls[0][1]["filters"]["category"] == "calendar"
    query = tools.calls[0][1]["query"]
    assert all(term in query for term in ("校历", "寒假", "暑假", "今年几号放假"))
    for call in (model.router_inputs[0], model.inputs[0], model.stream_inputs[0]):
        context_payload = json.loads(call[-1]["content"])
        assert context_payload["当前日期（北京时间）"] == "2027-01-01"
    assert "[chunk_30]" in "".join(data["delta"] for event, data in events if event == "token")


def test_calendar_question_with_explicit_notice_link_keeps_web_planning() -> None:
    url = "https://school.example.edu/notice"
    model = ScriptedModel([(WEB, {"url": url})])
    tools = FixtureTools([{"url": url, "title": "校历公告", "text": "开学时间见公告。"}])

    run_graph(model, tools, f"请查 {url} 这个放假通知的日期")

    assert tools.calls == [(WEB, {"url": url})]


def test_multihop_planner_keeps_query_order_and_each_exact_source_once() -> None:
    raw_points = _chunk(
        11,
        "实践活动认定办法.pdf",
        "评分标准。" * 50 + "原始分增加 7.25。",
    )
    weighting = _chunk(12, "综合素质考核规则.md", "实践活动计入总分，权重为 15.5%。")
    model = ScriptedModel(
        [
            (SEARCH, {"query": "实践活动认定 原始分"}),
            (SEARCH, {"query": "综合素质考核 实践活动权重"}),
        ]
    )
    question = "校级实践活动原始分是多少，折算后总分增多少？"
    tools = FixtureTools([{"items": [raw_points]}, {"items": [raw_points, weighting]}])
    _, state = run_graph(
        model,
        tools,
        question,
    )

    first_result = json.loads(model.inputs[1][-1]["content"])
    combined_text = model.inputs[2][-1]["content"]
    combined = json.loads(combined_text)
    assert first_result["工具观察"][0]["chunk_ids"] == [11]
    assert first_result["剩余工具步数"] == 7
    assert [item["query"] for item in combined["工具观察"]] == [
        "实践活动认定 原始分",
        "综合素质考核 实践活动权重",
    ]
    assert [item["chunk_ids"] for item in combined["工具观察"]] == [[11], [11, 12]]
    assert [row["chunk_id"] for row in combined["可用引用"]] == [11, 12]
    assert combined_text.count("7.25") == combined_text.count("15.5%") == 1
    assert "snippet" not in combined_text and "doc_id" not in combined_text
    assert sum(question in item["content"] for item in model.inputs[2]) == 1
    assert all("text" not in item for item in state["observations"])
    assert not model.compressions


@pytest.mark.parametrize("rows", [[], [[index, "12.75"] for index in range(6)]])
def test_academic_observation_keeps_empty_or_full_exact_rows(rows: list) -> None:
    sql = "SELECT is_failed, score FROM biz_scores WHERE student_no = '20230101'"
    model = ScriptedModel([(SQL, {"sql": sql})])
    _, state = run_graph(model, FixtureTools([{"columns": ["is_failed", "score"], "rows": rows}]))
    expected = {"tool": SQL, "sql": sql, "columns": ["is_failed", "score"], "rows": rows}
    assert json.loads(model.inputs[1][-1]["content"])["工具观察"] == [expected]
    result = json.loads(model.stream_inputs[0][-1]["content"])
    assert result["工具观察"] == [expected]
    assert state["academic_evidence"][0]["sample"] == rows[:5]


def test_synthesis_can_read_evidence_in_legacy_checkpoint() -> None:
    question = "请回顾核验结论"
    state = new_turn(
        "legacy",
        "turn",
        STUDENT,
        question,
    )
    state["messages"] = [HumanMessage(content=question, id="turn")]
    source = _chunk(41, "公开规则.md", "最低分为 2.50。")
    state["retrieved_chunks"] = [source]
    state["observations"] = [
        {"tool": "history", "text": "已有学籍记录。"},
        {"tool": SEARCH, "text": json.dumps({"items": [source]}, ensure_ascii=False)},
    ]
    state["academic_evidence"] = [
        {"sql": "SELECT gpa FROM biz_students", "columns": ["gpa"], "row_count": 1, "sample": [[3.25]]}
    ]
    payload = json.loads(context(state, synthesizing=True)[-1]["content"])
    assert payload["工具观察"][-1] == {"tool": SEARCH}
    assert payload["可用引用"][0]["content"] == "最低分为 2.50。"
    assert payload["学业核验"][0]["sample"] == [[3.25]]


@pytest.mark.parametrize(("count", "fixed"), [(1, True), (3, False)])
def test_sql_retry_budget(count: int, fixed: bool) -> None:
    args = [(SQL, {"sql": f"SELECT field_{i} FROM biz_scores"}) for i in range(count + 1)]
    results = [
        BusinessError(
            422,
            "SQL_INVALID",
            "字段有误",
        )
    ] * count
    if fixed:
        results.append({"columns": ["score"], "rows": [[88]]})
    tool = FixtureTools(results)
    model = ScriptedModel(args[: len(results)])
    _, state = run_graph(model, tool)
    assert len(tool.calls) == (2 if fixed else 3)
    assert state["sql_retries"] == (1 if fixed else 2)
    if not fixed:
        assert "纠错预算" in state["answer"]
        assert len(model.stream_inputs) == 1


def test_security_denial_cannot_trigger_sql_repair() -> None:
    model = ScriptedModel([(SQL, {"sql": "只读测试"})] * 2)
    tools = FixtureTools(
        [
            BusinessError(
                403,
                "STUDENT_SCOPE_DENIED",
                "学生仅能查询本人",
            )
        ]
    )
    _, state = run_graph(model, tools)
    assert len(model.inputs) == len(tools.calls) == 1 and state["sql_retries"] == 0
    assert state["answer"] == "学生仅能查询本人"
    assert not model.stream_inputs


def test_duplicate_signature_ignores_identity_and_key_order() -> None:
    model = ScriptedModel(
        [
            (SEARCH, {"query": " 制度 ", "top_k": 5}),
            (SEARCH, {"top_k": 5, "query": "制度", "user_role": "teacher_admin"}),
            (SEARCH, {"query": "制度"}),
        ]
    )
    tools = FixtureTools([{"items": []}])
    events, state = run_graph(model, tools)
    assert state["outcome"] == "limit" and state["step_count"] == 1
    assert len(model.inputs) == 3 and len(tools.calls) == 1
    assert sum("拦截" in data["reason"] for name, data in events if name == "reflect") == 2
    assert "连续相同" in state["answer"]
    assert "已根据依据复核" in state["answer"] and len(model.stream_inputs) == 1


def test_maximum_eight_distinct_tool_calls() -> None:
    sql = (SQL, {"sql": "SELECT gpa FROM biz_students WHERE student_no = '20230101'"})
    model = ScriptedModel([sql, *[(SEARCH, {"query": str(i)}) for i in range(12)]])
    source = _chunk(41, "公开规则.md", "最低分为 2.50。")
    tools = FixtureTools([{"columns": ["gpa"], "rows": [[3.25]]}, *[{"items": [source]}] * 7])
    events, state = run_graph(model, tools)
    assert state["step_count"] == len(tools.calls) == 8
    assert state["answer"].startswith("已达本轮最大执行步数限制（8 步）")
    assert "已根据依据复核[chunk_41]" in state["answer"]
    assert any(name == "reflect" and "8 步" in data["reason"] for name, data in events)
    payload = json.loads(model.stream_inputs[0][-1]["content"])
    assert payload["工具观察"][0]["rows"] == [[3.25]]
    assert payload["可用引用"][0]["content"] == "最低分为 2.50。"
    assert "尚缺的证据和未完成事项" in model.stream_inputs[0][0]["content"]


def test_compressor_keeps_original_values_and_avoids_reprocessing() -> None:
    latest = {"tool": WEB, "text": "本" * 2001}
    older = {"tool": WEB, "text": "旧" * 4100 + "\n学分 2.75 [chunk_42]"}
    search = {"tool": SEARCH, "chunk_ids": [42]}
    model = ScriptedModel()
    assert needs_compression([latest]) and needs_compression([older, latest, search])
    assert not needs_compression([{"text": "本" * 2000}])
    result = asyncio.run(
        compress(
            [older, search, latest],
            model,
            Span(),
        )
    )
    assert result[1:] == [search, latest]
    assert result[0]["text"] == older["text"]
    compact = visible_text(result[0], keep_original=False)
    assert "学分 2.75 [chunk_42]" in compact and len(compact) < 500
    updated = asyncio.run(
        compress(
            result,
            model,
            Span(),
        )
    )
    assert visible_text(updated[-1], keep_original=True) == latest["text"]
    assert not needs_compression(updated)


def test_graph_summarizes_only_free_text_for_later_planner_steps() -> None:
    source = {
        "url": "https://example.org/notice",
        "title": "通知",
        "text": "正文" * 1050 + "\n12 月 5 日",
    }
    model = ScriptedModel([(WEB, {"url": source["url"]}), (SEARCH, {"query": "旧制度"})])
    tools = FixtureTools([source, {"items": []}])
    run_graph(
        model,
        tools,
        "对照新通知和旧制度",
    )
    latest = json.loads(model.inputs[1][-1]["content"])["工具观察"][0]
    older = json.loads(model.inputs[2][-1]["content"])["工具观察"][0]
    final = json.loads(model.stream_inputs[0][-1]["content"])["工具观察"][0]
    assert latest["text"] == final["text"] == source["text"]
    assert "12 月 5 日" in older["text"] and len(older["text"]) < 500
    assert len(model.compressions) == 1


def test_streamed_citation_requires_an_actual_retrieved_id() -> None:
    output = []
    stream = CitationStream([{"chunk_id": 42}], output.append)
    for delta in ["见[chu", "nk_42]与[1]", "。另见[chunk_999]", "及普通[链接](地址)"]:
        stream.feed(delta)
    stream.finish()
    assert "".join(output) == "见[chunk_42]与[chunk_42]。另见〔引用未核实〕及普通[链接](地址)"
