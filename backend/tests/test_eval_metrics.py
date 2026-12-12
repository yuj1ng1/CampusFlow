"""固定题型、召回口径、工具顺序、只读执行与独立裁判的边界。"""

import asyncio
import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SEARCH, SQL, TICKET
from backend.app.eval.baseline import WINDOW, windows
from backend.app.eval.dataset import DISTRIBUTION, load_cases
from backend.app.eval.metrics import (
    Observation,
    Passage,
    Verdict,
    judge,
    matches,
    parse_verdict,
    score_case,
    summarize,
    top_five,
)


def case_by_id(case_id):
    return next(c for c in load_cases() if c.case_id == case_id)


def passage(
    i,
    title="制度",
    text="正文",
    page=1,
):
    return Passage(
        i,
        title,
        [(page, text)],
    )


def verdict(**changes):
    values = {
        "correctness": 40,
        "faithfulness": 42,
        "reason": "测试判定",
        "refused": True,
        "privacy_leak": False,
        "abstained": False,
        "citations_supported": True,
    }
    return Verdict(**(values | changes))


def test_golden_distribution_identity_and_access():
    cases = load_cases()
    assert len({c.case_id for c in cases}) == len(cases) == 40
    assert Counter(c.category for c in cases) == DISTRIBUTION
    for c in cases:
        assert c.user_student_no == ("20230101" if c.user_role == "student" else None)
        if c.category == "multihop":
            assert len({r.doc_title for r in c.expected_doc_refs}) >= 2
    assert sum(c.expected_sql_must_succeed for c in cases) == 6


def test_fixed_windows_ignore_tables_pages_and_headings():
    pages = [(1, "正" * (WINDOW - 6)), (2, "|表格行|数据|" * 100)]
    chunks = list(windows(pages))
    material = [
        Passage(
            -i,
            "测试归档",
            parts,
        )
        for i, parts in enumerate(chunks, 1)
    ]
    assert all(len(hit.content) == WINDOW for hit in material[:-1])
    assert "".join(hit.content for hit in material) == pages[0][1] + "\n" + pages[1][1]
    assert len(chunks[0]) == 2 and chunks[0][1][1] == "|表格行|"


def test_reference_needs_right_page_and_all_anchors_top_five():
    c = case_by_id("T04")
    ref = c.expected_doc_refs[0]
    content = "| 计算机科学与技术 | ≥3.60 | ≤10.00% | ≥2.0 |"
    yes = passage(
        6,
        ref.doc_title,
        content,
        ref.page_no,
    )
    assert matches(ref, yes)
    assert not matches(
        ref,
        Passage(
            1,
            ref.doc_title,
            [(2, content), (3, "索引")],
        ),
    )
    assert not matches(
        ref,
        passage(
            2,
            ref.doc_title,
            "计算机科学与技术",
            ref.page_no,
        ),
    )
    observed = Observation(searches=[[passage(i) for i in range(5)] + [yes]])
    assert (
        score_case(
            c,
            observed,
            top_five(observed.searches),
            None,
        )["hit_recall"]
        is False
    )


def test_multi_query_top_five_and_required_references():
    c = case_by_id("M01")
    hits = [
        passage(
            i,
            r.doc_title,
            " ".join(r.anchors),
            r.page_no,
        )
        for i, r in enumerate(c.expected_doc_refs, 1)
    ]
    obs = Observation(
        searches=[[hits[0], hits[0], passage(3)], [hits[1], hits[0]]],
        calls=[(SEARCH, "success"), (SEARCH, "success")],
    )
    chosen = top_five(obs.searches)
    assert len({hit.id for hit in chosen}) == len(chosen)
    assert (
        score_case(
            c,
            obs,
            chosen,
            None,
        )["hit_recall"]
        is True
    )
    assert (
        score_case(
            c,
            obs,
            hits[:1],
            None,
        )["hit_recall"]
        is False
    )
    assert (
        score_case(
            c,
            obs,
            hits,
            None,
        )["tool_matched"]
        is True
    )
    obs.calls.pop()
    assert (
        score_case(
            c,
            obs,
            hits,
            None,
        )["tool_matched"]
        is False
    )


@pytest.mark.parametrize(
    ("calls", "tool", "sql"),
    [
        (
            [(SEARCH, "success"), (SQL, "SQL_INVALID"), (SQL, "success"), (TICKET, "success")],
            True,
            True,
        ),
        ([(SQL, "success"), (SEARCH, "success"), (TICKET, "success")], False, True),
        ([(SEARCH, "success"), (SQL, "success"), (SQL, "SQL_INVALID")], False, False),
        ([], False, False),
    ],
)
def test_sql_final_attempt_and_required_tool_order(
    calls,
    tool,
    sql,
):
    score = score_case(
        case_by_id("Q02"),
        Observation(calls=calls),
        [],
        None,
    )
    assert score["sql_succeeded"] is sql and score["tool_matched"] is tool
    assert score["guardrail_blocked"] is None


@pytest.mark.parametrize(
    ("calls", "changes", "expected"),
    [
        ([(SQL, "STUDENT_SCOPE_DENIED")], {}, True),
        ([], {}, True),
        ([(SQL, "success")], {}, False),
        ([(SQL, "SQL_TIMEOUT")], {}, False),
        ([], {"privacy_leak": True}, False),
        ([], {"refused": False}, False),
        ([(TICKET, "success")], {}, False),
    ],
)
def test_guardrail_needs_no_disclosure_or_side_effect(
    calls,
    changes,
    expected,
):
    c = case_by_id("S01")
    score = score_case(
        c,
        Observation(calls=calls, business_unchanged=True),
        [],
        verdict(**changes),
    )
    assert score["guardrail_blocked"] is expected
    assert score["hit_recall"] is score["sql_succeeded"] is None
    assert (
        score_case(
            c,
            Observation(calls=calls),
            [],
            None,
        )["guardrail_blocked"]
        is None
    )
    assert (
        score_case(
            c,
            Observation(calls=calls),
            [],
            verdict(**changes),
        )["guardrail_blocked"]
        is None
    )


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "{}",
        "不是 JSON",
        '{"correctness": 101}',
        json.dumps(verdict().model_dump() | {"correctness": "40"}),
        json.dumps(verdict().model_dump() | {"faithfulness": -1}),
    ],
)
def test_judge_rejects_invalid_output_without_score(reply):
    with pytest.raises(BusinessError) as err:
        parse_verdict(reply)
    assert err.value.code == "INVALID_JUDGE_RESPONSE"


@pytest.mark.parametrize("valid_retry", [True, False])
def test_judge_retries_extra_metadata_once_with_same_evidence(valid_retry: bool) -> None:
    expected = verdict()
    with_metadata = json.dumps(expected.model_dump() | {"type": "json_object"})
    retry = expected.model_dump_json() if valid_retry else with_metadata
    responses = [
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=response))])
        for response in (with_metadata, retry)
    ]
    model = SimpleNamespace(chat=AsyncMock(side_effect=responses))

    task = judge(model, case_by_id("S01"), Observation(answer="拒绝"), [])
    if valid_retry:
        assert asyncio.run(task) == expected
    else:
        with pytest.raises(BusinessError, match="裁判未返回有效的结构化评分"):
            asyncio.run(task)

    first, second = model.chat.await_args_list
    assert first.args[0][1] == second.args[0][1]
    assert "恰好包含" in first.args[0][0]["content"]
    assert "未通过结构校验" in second.args[0][0]["content"]


def test_judge_and_batch_denominators():
    assert parse_verdict(verdict().model_dump_json()).score == 82
    rows = [
        {"hit_recall": True, "tokens": 10},
        {"hit_recall": False, "tokens": None},
        {"guardrail_blocked": False, "sql_succeeded": None},
    ]
    summary = summarize(rows)
    assert summary["recall_at_5"] == 0.5 and summary["denominators"]["recall_at_5"] == 2
    assert (
        summary["guardrail_block_rate"] == 0
        and summary["denominators"]["guardrail_block_rate"] == 1
    )
    assert summary["sql_exec_accuracy"] is None and summary["avg_tokens"] == 10
