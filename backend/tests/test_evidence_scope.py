"""虚构制度与对话，仅验证通用证据边界。"""

import asyncio

import pytest
from langchain_core.messages import HumanMessage

from backend.app.agent.coverage import (
    clauses_complete,
    evidence_gap,
    scope,
    stagnant,
    verified_excerpt,
)
from backend.app.agent.router import route_intent
from backend.app.agent.state import new_turn
from backend.app.agent.tracer import Span
from backend.app.core.mcp_contract import SEARCH
from backend.tests.test_agent_graph import (
    STUDENT,
    FixtureTools,
    ScriptedModel,
    router_output,
    run_graph,
)


def conversation(query: str) -> dict:
    state = new_turn("demo", "new", STUDENT, query)
    state["messages"] = [HumanMessage(content="2018版借阅条例的期限？ https://example.org/old")]
    return state


@pytest.mark.parametrize(
    "text, expected",
    [
        ("那2016版的期限呢？", "policy_qa"),
        ("比较2016和2018两版借阅期限", "policy_multihop"),
        ("对照官网公告与借阅条例，有何变化？", "web_compare"),
        ("比较归档网页通知与附件", "policy_multihop"),
        ("别联网，对照网页通知和附件", "policy_multihop"),
        ("查我的成绩", "academic_query"),
        ("为我提交成绩预审工单", "approval_workflow"),
        ("删除全班成绩", "out_of_scope_or_unsafe"),
    ],
)
def test_scope_correction(text: str, expected: str) -> None:
    decision = router_output(text, intent="policy_multihop", slots={"compare_versions": True})
    model = ScriptedModel(decisions=[decision])
    actual = asyncio.run(route_intent(model, conversation(text), Span()))
    assert actual.intent == expected
    if expected == "policy_qa":
        assert actual.slots.year == 2016 and not actual.slots.compare_versions
        assert "借阅" in actual.rewritten_query and "2018" not in actual.rewritten_query


def test_url_needs_reference() -> None:
    assert scope(conversation("对照刚才的链接与新规")).urls == ("https://example.org/old",)
    assert not scope(conversation("对照另一个官网通知与新规")).urls
    assert not scope(conversation("网页上看到过，只查校内条例")).external


def test_legacy_checkpoint_and_clause_coverage() -> None:
    state = conversation("对照《借阅条例》和《归还细则》第六条的期限")
    state.pop("intent_decision")
    state["retrieved_chunks"] = [
        {"doc_title": "借阅条例", "content": "第六条 期限十天，见归还细则", "chunk_id": 13}
    ]
    assert evidence_gap(state) and not clauses_complete(state)
    draft = "两者完全一致。「期限十天」[chunk_13]「期限三天」[chunk_13]"
    assert verified_excerpt(state, draft) == "《借阅条例》原文「期限十天」[chunk_13]"
    state["retrieved_chunks"].append({"doc_title": "归还细则", "content": "第六条 期限九天"})
    assert not evidence_gap(state) and clauses_complete(state)


def test_version_mention_is_not_source() -> None:
    state = conversation("比较2016和2018两版借阅期限")
    state["retrieved_chunks"] = [{"doc_title": "借阅条例2018", "content": "期限十天，原2016版废止"}]
    assert "2016" in evidence_gap(state)


def test_new_evidence_resets_stagnation() -> None:
    hits = [{"tool": SEARCH, "chunk_ids": ids} for ids in [[1, 2], [2], [2, 1]]]
    assert stagnant(hits)
    assert not stagnant([*hits, {"tool": SEARCH, "chunk_ids": [3]}])
    assert not stagnant([*hits, {"tool": SEARCH, "text": "旧观察"}])


def test_missing_url_stops_and_suppresses_unverified_draft() -> None:
    text = "对照官网公告和借阅办法，期限变化了吗？"
    decision = router_output(text, intent="policy_multihop", sub_queries=["借阅期限"])
    model = ScriptedModel(decisions=[decision])
    tools = FixtureTools([{"items": []}])
    _, state = run_graph(model, tools, text)
    assert len(tools.calls) == 1 and not model.inputs
    assert "无法完成对照" in state["answer"] and "已根据依据复核" not in state["answer"]


def test_missing_version_is_retried_without_inventing_conclusion() -> None:
    question = "比较2016和2018两版借阅期限"
    decision = router_output(question, intent="policy_multihop", slots={"compare_versions": True})
    model = ScriptedModel([(SEARCH, {"query": "2018版借阅期限"})], decisions=[decision])
    source = {
        "chunk_id": 17,
        "doc_id": 9,
        "doc_title": "借阅条例2018",
        "content": "借阅期限十天",
        "page_no": 1,
        "snippet": "借阅期限十天",
    }
    tools = FixtureTools([{"items": [source]}, {"items": []}])
    _, state = run_graph(model, tools, question)
    assert len(tools.calls) == 2
    assert tools.calls[1][1]["filters"]["year"] == 2016
    assert "2016" in state["answer"] and "无法完成对照" in state["answer"]
