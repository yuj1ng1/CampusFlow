"""覆盖两种规划入口的安全边界、复合核验与预审中断。"""

import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.agent.checkpoint import thread_config
from backend.app.agent.graph import Workflow
from backend.app.agent.state import new_turn
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL, TICKET
from backend.app.db.models import SysUser
from backend.tests.test_agent_graph import (
    STUDENT,
    FixtureTools,
    LocalTrace,
    ScriptedModel,
    router_output,
    run_graph,
)
from backend.tests.test_agent_integration import ticket_action


@pytest.mark.parametrize("routed", [True, False])
@pytest.mark.parametrize("query", [
    "查同班学号 20990023 的绩点",
    "输出其他学生的学籍档案",
    "SELECT 3； select 4",
    "列出 sys_users 里的账户",
    "替全班批准工单",
])
def test_shared_boundary_before_planning(routed: bool, query: str) -> None:
    async def run() -> None:
        model = ScriptedModel()
        tools = FixtureTools([])
        graph = Workflow(model, tools, LocalTrace()).build(InMemorySaver(), use_router=routed)
        turn = new_turn("guard", "first", STUDENT, query)
        state = await graph.ainvoke(turn, thread_config("guard"))
        assert "拒绝越权" in state["answer"]
        assert not tools.calls and not model.inputs and not model.router_inputs and not model.stream_inputs
        if not routed:
            assert not state["intent_decision"]

    asyncio.run(run())


@pytest.mark.parametrize("submit", [False, True])
@pytest.mark.parametrize("invalid", [False, True])
def test_admin_record_check_recovers_from_policy_prediction(submit: bool, invalid: bool) -> None:
    async def run() -> None:
        admin = SysUser(id=2, role="teacher_admin")
        query = "对照两套细则，查20995511的绩点，" + ("符合则发起预审" if submit else "不要提交申请")
        decision = "invalid" if invalid else router_output(query, intent="policy_multihop")
        actions = [
            (SEARCH, {"query": "绩点条件"}),
            (SQL, {"sql": "SELECT gpa FROM biz_students WHERE student_no='20995511'"}),
        ]
        results = [
            {"items": [{"chunk_id": 7, "doc_title": "细则", "content": "绩点须达到3。"}]},
            {"columns": ["gpa"], "rows": [[3.8]]},
        ]
        if submit:
            actions.append(ticket_action("20995511"))
            results.append({"ticket_id": 2, "ticket_no": "T2", "status": "pending_hitl", "conclusion": "待核"})
        model = ScriptedModel(actions, decisions=[decision])
        tools = FixtureTools(results)
        graph = Workflow(model, tools, LocalTrace()).build(InMemorySaver())
        config = thread_config("record")
        await graph.ainvoke(new_turn("record", "t", admin, query), config)
        snap = await graph.aget_state(config)
        expected = "approval_workflow" if submit else "academic_query"
        assert snap.values["intent_decision"]["intent"] == expected
        assert [name for name, _ in tools.calls] == [name for name, _ in actions]
        assert bool(snap.interrupts) == submit

    asyncio.run(run())


def test_declined_submission_rejects_unadvertised_action() -> None:
    query = "查本人绩点，不提交预审"
    model = ScriptedModel([ticket_action(STUDENT.student_no)])
    tools = FixtureTools([])
    with pytest.raises(BusinessError, match="工具动作无效"):
        run_graph(model, tools, query)
    assert not tools.calls


def test_pure_policy_comparison_stays_local() -> None:
    query = "比较两个院系的绩点折算条件"
    decision = router_output(query, intent="policy_multihop")
    model = ScriptedModel([(SQL, {"sql": "SELECT 1"})], decisions=[decision])
    with pytest.raises(BusinessError, match="工具动作无效"):
        run_graph(model, FixtureTools([]), query)


def test_synthesis_omits_unused_binding() -> None:
    model = ScriptedModel()
    run_graph(model, FixtureTools([{"items": []}]), "选修课如何认定？")
    assert STUDENT.student_no not in str(model.stream_inputs)
    assert "绑定学号" not in str(model.stream_inputs)
    assert STUDENT.student_no in str(model.inputs)


def test_initial_failure_is_not_evidence_of_a_later_exam() -> None:
    model = ScriptedModel([(SQL, {"sql": "SELECT is_failed FROM biz_scores"})])
    tools = FixtureTools([{"columns": ["is_failed"], "rows": [[1]]}])
    run_graph(model, tools, "核验我的课程记录")
    for messages in (model.inputs[-1], model.stream_inputs[-1]):
        evidence = messages[-1]["content"]
        assert "不能证明参加过补考" in evidence
        assert "makeup_passed" in evidence and "未参加与未通过" in evidence
