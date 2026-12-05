"""用仅存在于测试中的确定性模型驱动真实 LangGraph 节点、路由与熔断。"""

import asyncio
import json
from collections import deque
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.agent.checkpoint import thread_config
from backend.app.agent.citations import CitationStream
from backend.app.agent.compressor import compress, needs_compression
from backend.app.agent.graph import Workflow
from backend.app.agent.state import new_turn
from backend.app.agent.tracer import Span
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL
from backend.app.db.models import SysUser

STUDENT = SysUser(
    id=1,
    username="fixture",
    role="student",
    student_no="20230101",
)


class ScriptedModel:
    """仅供测试指定工具序列，记录调用内容以复核多轮上下文与驳回意见。"""

    def __init__(self, actions=()):
        self.actions = deque(actions)
        self.inputs = []
        self.stream_inputs = []
        self.compressions = []

    async def chat(
        self,
        messages,
        *,
        tools=None,
    ):
        usage = {"prompt_tokens": 7, "completion_tokens": 2}
        calls, content = [], ""
        if tools:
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


def test_reference_gap_fetches_target_and_deduplicates_chunks() -> None:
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
    events, state = run_graph(ScriptedModel([(SEARCH, {"query": "课程"})]), tools)
    assert [name for name, _ in tools.calls] == [SEARCH, SEARCH]
    assert tools.calls[1][1]["query"] == "课程附件 第二条"
    assert [c["chunk_id"] for c in state["retrieved_chunks"]] == [1, 2]
    assert [k for k, _ in events].count("token") == 2


def test_scholarship_planner_receives_source_order_and_verified_credit_total() -> None:
    model = ScriptedModel()
    run_graph(model, FixtureTools([]), "补考通过后核验一等奖学金申报条件")

    prompt = model.inputs[0][0]["content"]
    assert prompt.index("首轮以奖学金主文") < prompt.index("再按附件名称或编号补查")
    assert "verified = 1" in prompt
    assert "COALESCE(SUM(recognized_credits), 0)" in prompt
    assert "预审单使用 SQL 返回的合计" in prompt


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
    _, state = run_graph(ScriptedModel(args[: len(results)]), tool)
    assert len(tool.calls) == (2 if fixed else 3)
    assert state["sql_retries"] == (1 if fixed else 2)
    if not fixed:
        assert "纠错预算" in state["answer"]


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


def test_duplicate_signature_ignores_identity_and_key_order() -> None:
    model = ScriptedModel(
        [
            (SEARCH, {"query": " 制度 ", "top_k": 5}),
            (SEARCH, {"top_k": 5, "query": "制度", "user_role": "teacher_admin"}),
        ]
    )
    tools = FixtureTools([{"items": []}])
    _, state = run_graph(model, tools)
    assert len(tools.calls) == 1 and "连续相同" in state["answer"]


def test_maximum_eight_distinct_tool_calls() -> None:
    model = ScriptedModel([(SEARCH, {"query": str(i)}) for i in range(12)])
    tools = FixtureTools([{"items": []}] * 8)
    _, state = run_graph(model, tools)
    assert state["step_count"] == len(tools.calls) == 8 and "8 步" in state["answer"]


def test_compressor_retains_entire_latest_observation_and_limits_history() -> None:
    latest = {"tool": SEARCH, "text": "本" * 2001}
    older = [{"tool": SQL, "text": "旧" * 1600} for _ in range(4)]
    model = ScriptedModel()
    assert needs_compression([latest]) and needs_compression(older)
    assert not needs_compression([{"text": "本" * 2000}])
    result = asyncio.run(
        compress(
            [*older, latest],
            model,
            Span(),
        )
    )
    assert result[-1] == latest and len(result[0]["text"]) < 500
    result = asyncio.run(
        compress(
            [latest],
            model,
            Span(),
        )
    )
    assert result[0]["text"] == latest["text"] and result[0]["summary"]


def test_streamed_citation_requires_an_actual_retrieved_id() -> None:
    output = []
    stream = CitationStream([{"chunk_id": 42}], output.append)
    for delta in ["见[chu", "nk_42]与[1]", "。另见[chunk_999]", "及普通[链接](地址)"]:
        stream.feed(delta)
    stream.finish()
    assert "".join(output) == "见[chunk_42]与[chunk_42]。另见〔引用未核实〕及普通[链接](地址)"
