"""用独立的虚构制度和学业记录验证跨来源规划及预审引用。"""

import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.agent.checkpoint import thread_config
from backend.app.agent.graph import Workflow
from backend.app.agent.grounding import ground_ticket, policy_view, prerequisite_links
from backend.app.agent.planning import _search_filters, _search_progress, context
from backend.app.agent.state import new_turn
from backend.app.core.mcp_contract import SEARCH, SQL, TICKET
from backend.tests.test_agent_graph import (
    STUDENT,
    FixtureTools,
    LocalTrace,
    ScriptedModel,
    router_output,
)
from backend.tests.test_agent_integration import ticket_action


def test_change_of_source_drops_stale_preferences_but_retains_history() -> None:
    question = "比较两个时期的资助规定及其引用的学籍条例"
    state = new_turn("topics", "t", STUDENT, question)
    state["intent_decision"] = router_output(
        question,
        intent="policy_multihop",
        slots={"compare_versions": True, "category": "financial_aid", "award_scope": "general"},
    )
    state["step_count"] = 1
    same = _search_filters(state, "2017年学生资助规定")
    other = _search_filters(state, "2018年学籍管理条例 学生在读认定")
    assert same.include_historical and same.category == "financial_aid" and same.year == 2017
    assert other.include_historical and other.category is None and other.year == 2018
    assert other.award_scope is None
    assert _search_filters(state, "2017年附件").category == "financial_aid"


def test_topic_abbreviation_cannot_force_a_category() -> None:
    state = new_turn("topic", "t", STUDENT, "查询两种实践要求")
    state["intent_decision"] = router_output(
        state["query"],
        intent="policy_multihop",
        slots={"category": "competition", "year": 2019},
    )
    state["step_count"] = 1
    filters = _search_filters(state, "课程考核办法 附表")
    assert filters.category is None and filters.year is None


def test_planning_feedback_counts_new_ids_across_non_adjacent_hops() -> None:
    state = new_turn("steps", "t", STUDENT, "对照三个项目的时间")
    state["observations"] = [
        {"tool": SEARCH, "chunk_ids": [1, 2, 3]},
        {"tool": SEARCH, "chunk_ids": [4, 5, 6]},
    ]
    assert not _search_progress(state)
    state["observations"].append({"tool": SEARCH, "chunk_ids": [2, 4, 8]})
    assert "新增 1 个片段" in _search_progress(state)
    state["observations"].append({"tool": SQL, "evidence_index": 0})
    assert not _search_progress(state)


@pytest.mark.parametrize("routed", [True, False])
@pytest.mark.parametrize("submit", [False, True])
def test_record_check_and_grounded_ticket(routed: bool, submit: bool) -> None:
    async def run() -> None:
        query = "按交流项目细则查我的绩点，" + ("符合请发起预审" if submit else "只核对，不提交")
        intent = "approval_workflow" if submit else "academic_query"
        actions = [
            (SEARCH, {"query": "交流项目学业门槛"}),
            (SQL, {"sql": f"SELECT gpa FROM biz_students WHERE student_no='{STUDENT.student_no}'"}),
        ]
        results = [
            {"items": [
                {"chunk_id": 21, "doc_title": "交流细则", "content": "交流项目绩点至少3。"},
                {"chunk_id": 22, "doc_title": "交流细则", "content": "夏令营另行通知。"},
            ]},
            {"columns": ["gpa"], "rows": [[3.6]]},
        ]
        if submit:
            name, args = ticket_action(STUDENT.student_no)
            args["citations"] = [21, 21, 111, True, "22"]
            args["conclusion"] = "达到绩点要求[chunk_111]"
            args["evidence_json"] = {"项目": [{"绩点": "3.6[chunk_22]"}], "制度引用角标": "无效"}
            actions.append((name, args))
            results.append({"ticket_id": 8, "ticket_no": "T8", "status": "pending_hitl", "conclusion": "待核"})
        model = ScriptedModel(actions, decisions=[router_output(query, intent=intent)])
        tools = FixtureTools(results)
        graph = Workflow(model, tools, LocalTrace()).build(InMemorySaver(), use_router=routed)
        config = thread_config("verify")
        await graph.ainvoke(new_turn("verify", "t", STUDENT, query), config)
        snap = await graph.aget_state(config)
        assert bool(snap.interrupts) == submit
        assert bool(model.router_inputs) == routed
        assert bool(snap.values["intent_decision"]) == routed
        assert "只读 SQL" in model.inputs[1][0]["content"]
        assert [name for name, _ in tools.calls] == ([SEARCH, SQL, TICKET] if submit else [SEARCH, SQL])
        if submit:
            ticket = tools.calls[-1][1]
            assert ticket["citations"] == [21] and ticket["conclusion"] == "达到绩点要求"
            details = ticket["evidence_json"]
            assert details["agent_checks"] == {
                "项目": [{"绩点": "3.6"}],
                "制度引用角标": "[chunk_21]",
            }
            assert details["academic_queries"][0]["sample"] == [[3.6]]
            assert len(details["policy_sources"]) == 2
        else:
            answer = json.loads(model.stream_inputs[0][-1]["content"])
            assert "共同条件" in answer["核验范围"]
            assert "仅制度依据段" in answer["核验范围"]
            assert "禁止加任何角标" in answer["学业事实来源"]
            assert "绑定学号" not in answer

    asyncio.run(run())


def test_missing_ticket_selection_never_uses_the_first_hit_as_evidence() -> None:
    state = new_turn("review", "t", STUDENT, "申请人工复核")
    state["retrieved_chunks"] = [{"chunk_id": 1, "content": "未明确适用的条款"}]
    _, args = ticket_action(STUDENT.student_no)
    args["citations"] = [True, 2]
    reviewed = ground_ticket(state, args)
    assert reviewed["citations"] == []
    assert "制度引用角标" not in reviewed["evidence_json"]


def test_selected_inline_proof_stays_with_its_condition() -> None:
    state = new_turn("review", "t", STUDENT, "复核出勤与课程条件")
    state["retrieved_chunks"] = [{"chunk_id": 12}, {"chunk_id": 18}]
    _, args = ticket_action(STUDENT.student_no)
    args["citations"] = [12, 18]
    args["evidence_json"] = {"明细": ["出勤符合[chunk_id:12]", "课程符合[chunk_77]"]}
    reviewed = ground_ticket(state, args)
    assert reviewed["evidence_json"] == {
        "明细": ["出勤符合[chunk_12]", "课程符合"],
        "制度引用角标": "[chunk_18]",
    }
    assert ground_ticket(state, reviewed) == reviewed


def test_same_rule_overlap_is_shown_once_and_keeps_the_next_condition() -> None:
    statement = "参与境外联合培养项目的申请人须提交经学院盖章的实践报告及带教教师签字的评阅意见。"
    row = {"doc_id": 3, "doc_title": "项目细则", "section_title": "第九条", "block_type": "text"}
    first = {**row, "chunk_id": 5, "content": "申请材料\n" + statement}
    second = {**row, "chunk_id": 8, "content": statement + "\n须在六月前办理。"}
    result = policy_view([first, second])
    assert result[0]["content"] == first["content"]
    assert result[1]["content"] == "须在六月前办理。" and result[1]["chunk_id"] == 8
    assert second["content"].startswith(statement)
    for change in ({"doc_id": 9}, {"section_title": "第十条"}, {"block_type": "table"}):
        assert policy_view([first, {**second, **change}])[1]["content"] == second["content"]


def test_cross_document_result_can_cover_several_subquestions() -> None:
    state = new_turn("coverage", "t", STUDENT, "对照三份交流管理制度")
    state["observations"] = [
        {"tool": SEARCH, "chunk_ids": [11]},
        {"tool": SEARCH, "chunk_ids": [21, 31]},
    ]
    state["retrieved_chunks"] = [{"chunk_id": 21, "doc_id": 2}, {"chunk_id": 31, "doc_id": 3}]
    assert "多份文件" in _search_progress(state)


def test_academic_year_is_distinct_from_a_semester_in_both_planners() -> None:
    async def run(use_router: bool) -> None:
        query = "核对我本人上学年的课程记录"
        model = ScriptedModel(decisions=[router_output(query, intent="academic_query")])
        graph = Workflow(model, FixtureTools([]), LocalTrace()).build(InMemorySaver(), use_router=use_router)
        await graph.ainvoke(new_turn("year", "t", STUDENT, query), thread_config("year"))
        prompt = model.inputs[0][0]["content"]
        assert "全部学期" in prompt and "精确限定该学期" in prompt
        assert "semester LIKE" in prompt

    for routed in (True, False):
        asyncio.run(run(routed))


def test_mixed_synthesis_links_prerequisites_without_discarding_other_rules() -> None:
    state = new_turn(
        "mobility",
        "t",
        STUDENT,
        "按交换细则核验我的实践学分",
    )
    state["messages"] = [HumanMessage(content=state["query"], id=state["turn_id"])]
    row = {"doc_id": 4, "doc_title": "交换细则", "block_type": "text"}
    state["retrieved_chunks"] = [
        {
            **row,
            "chunk_id": 13,
            "section_title": "短期交换 / 第十二条",
            "content": "短期交换除了符合本细则第\n三条规定外，还需导师同意。",
        },
        {**row, "chunk_id": 2, "section_title": "总则 / 第三条", "content": "实践学分应满四分。"},
        {**row, "chunk_id": 14, "section_title": "访学 / 第十三条", "content": "访学另行评议。"},
    ]
    assert "前置条款关系" not in json.loads(context(state, synthesizing=True)[-1]["content"])
    state["academic_evidence"] = [{"columns": ["recognized_credits"], "sample": [[3]]}]
    assert "前置条款关系" not in json.loads(context(state)[-1]["content"])
    payload = json.loads(context(state, synthesizing=True)[-1]["content"])
    assert payload["前置条款关系"] == [
        {"引用条款": "第十二条", "引用块": 13, "前置条款": "第三条", "原文候选": [2]}
    ]
    assert [row["chunk_id"] for row in payload["可用引用"]] == [13, 2, 14]
    assert "适用例外" in payload["核验范围"]


def test_prerequisites_require_unambiguous_sources_in_the_same_document() -> None:
    row = {"doc_id": 5, "block_type": "text"}
    source = {**row, "chunk_id": 9, "section_title": "第8条", "content": "须满足本规定第2条。"}
    target = {**row, "chunk_id": 3, "section_title": "第2条", "content": "完成全部培训。"}
    foreign = {**target, "doc_id": 12, "chunk_id": 10}
    assert prerequisite_links([source, foreign]) == []
    assert prerequisite_links([source, target, foreign])[0]["原文候选"] == [3]
    ambiguous = {**foreign, "doc_id": 5, "section_title": "附则 / 第2条"}
    assert prerequisite_links([source, target, ambiguous]) == []
    assert prerequisite_links([source, {**target, "block_type": "table"}]) == []


def test_exception_or_self_reference_never_implies_a_prerequisite() -> None:
    row = {"doc_id": 8, "block_type": "text"}
    source = {**row, "chunk_id": 3, "section_title": "第三条"}
    target = {**row, "chunk_id": 2, "section_title": "第二条"}
    for text in (
        "无须符合本办法第二条",
        "不应满足本条例第二条",
        "须遵守本办法第三条",
        "须符合本办法第二条之一",
    ):
        assert prerequisite_links([{**source, "content": text}, target]) == []
