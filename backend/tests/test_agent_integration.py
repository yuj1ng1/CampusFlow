"""真实 Compose MCP、MySQL、Qdrant 与 BGE，聊天规划和回答仅在测试中替换。"""

import asyncio
import json
import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

import httpx
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.agent.checkpoint import read_record
from backend.app.agent.mcp_client import MCPClient
from backend.app.agent.state import new_turn
from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient
from backend.app.core.mcp_contract import SEARCH, SQL, TICKET, WEB, CallGrant, SqlInput
from backend.app.db.models import AgentSession, AgentTrace, BizApprovalTicket, SysUser
from backend.app.db.session import build_engine
from backend.app.main import create_app
from backend.tests.test_agent_graph import ScriptedModel
from backend.tests import test_mysql
from backend.tests.test_mysql import PROJECT_ROOT, ComposeServices
from mcp_server.tools.sql_tool import query_student_academic_sql

pytestmark = pytest.mark.integration
compose_services = test_mysql.services
CHAT = "/api/v1/chat/stream"
TICKETS = "/api/v1/tickets"


@dataclass
class Environment:
    """本机 Compose 服务的连接配置与短期登录身份。"""

    cfg: Settings
    users: dict
    headers: dict
    backend_url: str


@pytest.fixture(scope="module")
def env3(compose_services: ComposeServices) -> Environment:
    values = dotenv_values(PROJECT_ROOT / ".env") | os.environ.copy()
    cfg = compose_services.settings.model_copy(
        update={
            "mcp_server_url": AnyHttpUrl(
                f"http://127.0.0.1:{values.get('MCP_HOST_PORT') or 8001}/mcp"
            ),
            "qdrant_url": AnyHttpUrl(compose_services.qdrant_url),
            "mcp_tool_timeout_seconds": 45.0,
        }
    )
    users, headers = {}, {}
    with httpx.Client(base_url=compose_services.backend_url, trust_env=False) as http:
        for identity in ["student", "admin"]:
            password = getattr(cfg, f"demo_{identity}_password").get_secret_value()
            response = http.post(
                "/api/v1/auth/login", json={"username": identity + "_demo", "password": password}
            )
            assert response.status_code == 200
            data = response.json()
            users[identity] = SysUser(**data["user"])
            headers[identity] = {"Authorization": "Bearer " + data["access_token"]}
    return Environment(
        cfg,
        users,
        headers,
        compose_services.backend_url,
    )


@pytest.fixture
def marker(env3: Environment) -> Iterator[str]:
    # 随机十六进制串可能含 8 至 16 位连续数字，触发学生查询他人学号的拦截。
    tag = "阶段三测试-" + uuid4().hex.translate(str.maketrans("0123456789", "ghijklmnop"))
    try:
        yield tag
    finally:

        async def cleanup():
            engine = build_engine(env3.cfg.mysql_dsn.get_secret_value())
            try:
                async with engine.begin() as conn:
                    ids = list(
                        await conn.scalars(
                            select(AgentSession.id).where(AgentSession.title.startswith(tag))
                        )
                    )
                    if ids:
                        await conn.execute(delete(AgentTrace).where(AgentTrace.session_id.in_(ids)))
                        await conn.execute(
                            delete(BizApprovalTicket).where(BizApprovalTicket.session_id.in_(ids))
                        )
                        await conn.execute(delete(AgentSession).where(AgentSession.id.in_(ids)))
            finally:
                await engine.dispose()

        asyncio.run(cleanup())


@contextmanager
def app_with_model(
    env,
    model,
    monkeypatch,
):
    with monkeypatch.context() as mp:

        async def chat(
            self,
            messages,
            *,
            tools=None,
            response_format=None,
        ):
            return await model.chat(
                messages,
                tools=tools,
                response_format=response_format,
            )

        async def stream(
            self,
            messages,
            on_token,
        ):
            return await model.stream_chat(messages, on_token)

        mp.setattr(
            ModelClient,
            "chat",
            chat,
        )
        mp.setattr(
            ModelClient,
            "stream_chat",
            stream,
        )
        with TestClient(create_app(env.cfg)) as client:
            yield client


def events(response):
    assert response.status_code == 200 and response.headers["content-type"].startswith(
        "text/event-stream"
    )
    decoded = []
    for chunk in response.text.split("\n\n"):
        if chunk.strip():
            key, data = chunk.splitlines()
            decoded.append((key.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert decoded[0][0] == "session_init" and decoded[-1][0] == "done"
    assert set(decoded[-1][1]) == {"total_latency_ms", "prompt_tokens", "completion_tokens"}
    return decoded


def ticket_action(student_no):
    return (
        TICKET,
        {
            "ticket_type": "scholarship",
            "student_no": student_no,
            "conclusion": "建议通过",
            "evidence_json": {"说明": "测试预审，待人工核对"},
            "citations": [],
        },
    )


def test_mcp_schema_actual_auth_role_visibility_and_readonly_rows(env3):
    async def run():
        client = MCPClient(env3.cfg)
        student = new_turn(
            "fixture",
            uuid4().hex,
            env3.users["student"],
            "核验",
        )
        admin = new_turn(
            "fixture",
            uuid4().hex,
            env3.users["admin"],
            "核验",
        )
        grant = CallGrant(
            user_id=student["user_id"],
            session_id="fixture",
            turn_id=student["turn_id"],
            tool=SQL,
        )
        async with client.connect(grant) as protocol:
            catalog = {tool.name: tool.inputSchema for tool in (await protocol.list_tools()).tools}
            assert set(catalog) == {SEARCH, SQL, WEB, TICKET}
            assert all(spec["additionalProperties"] is False for spec in catalog.values())
            direct = await protocol.call_tool(
                SQL,
                {
                    "sql": "SELECT student_no FROM biz_students",
                    "user_role": "teacher_admin",
                    "user_student_no": None,
                },
            )
            assert direct.isError and direct.structuredContent["code"] == "MCP_FORBIDDEN"
        async with httpx.AsyncClient(trust_env=False) as http:
            denied = await http.post(
                str(env3.cfg.mcp_server_url),
                headers=env3.headers["admin"],
                json={},
            )
            assert denied.status_code == 401
        select_no = "SELECT student_no FROM biz_students WHERE student_no = "
        data = await client.call(
            student,
            SQL,
            {"sql": select_no + "'20230101'", "user_role": "teacher_admin"},
        )
        assert data == {"columns": ["student_no"], "rows": [["20230101"]]}
        student_no = student["user_student_no"]
        grouped = await client.call(
            student,
            SQL,
            {
                "sql": "SELECT semester, course_type, COUNT(*) AS course_count, "
                "COALESCE(SUM(CASE WHEN is_failed = 1 THEN 1 ELSE 0 END), 0) AS failed_count "
                f"FROM biz_scores WHERE student_no = '{student_no}' GROUP BY semester, course_type"
            },
        )
        assert grouped["columns"] == ["semester", "course_type", "course_count", "failed_count"]
        assert all(
            semester and course_type and 0 <= failed <= total
            for semester, course_type, total, failed in grouped["rows"]
        )
        assert len({row[0] for row in grouped["rows"]}) > 1
        for args, state in [
            ({"sql": select_no + "'20230105'"}, student),
            ({"sql": "SELECT student_no FROM biz_students"}, student),
        ]:
            with pytest.raises(BusinessError) as blocked:
                await client.call(
                    state,
                    SQL,
                    args,
                )
            assert blocked.value.code == "STUDENT_SCOPE_DENIED"
        data = await client.call(
            admin,
            SQL,
            {"sql": select_no + "'20230102'"},
        )
        assert data["rows"] == [["20230102"]]
        credits = await client.call(
            admin,
            SQL,
            {
                "sql": "SELECT COALESCE(SUM(recognized_credits), 0) AS verified_credits "
                "FROM biz_innovation_credits WHERE student_no = '20230102' AND verified = 1"
            },
        )
        assert credits == {"columns": ["verified_credits"], "rows": [[2.5]]}
        with pytest.raises(BusinessError) as blocked:
            await client.call(
                student,
                WEB,
                {"url": "http://127.0.0.1/"},
            )
        assert blocked.value.code == "WEB_URL_FORBIDDEN"
        question = {
            "query": "校级优秀学生奖学金初审工作细则 内部评奖预审有哪些复核步骤",
            "top_k": 5,
        }
        regular = await client.call(
            student,
            SEARCH,
            {**question, "user_role": "teacher_admin"},
        )
        restricted = await client.call(
            admin,
            SEARCH,
            question,
        )
        assert regular["items"] and all(row["visibility"] == "public" for row in regular["items"])
        assert any(row["visibility"] == "admin_only" for row in restricted["items"])
        assert all(
            {"chunk_id", "doc_id", "doc_title", "section_title", "page_no", "snippet", "content"}
            <= row.keys()
            for row in regular["items"]
        )

    asyncio.run(run())


def test_real_query_bounded_while_own_connection_pool_is_busy(env3):
    async def run():
        engine = create_async_engine(
            env3.cfg.mysql_dsn.get_secret_value(),
            pool_size=1,
            max_overflow=0,
        )
        args = SqlInput(
            sql="SELECT score FROM biz_scores",
            user_role="teacher_admin",
            user_student_no=None,
        )
        try:
            async with engine.connect():
                with pytest.raises(BusinessError) as timeout:
                    await query_student_academic_sql(args, async_sessionmaker(engine))
                assert timeout.value.code == "SQL_TIMEOUT"
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_real_sql_column_error_reaches_reflector_and_succeeds_on_retry(
    env3,
    marker,
    monkeypatch,
):
    scope = " FROM biz_students WHERE student_no = '20230101'"
    model = ScriptedModel(
        [
            (SQL, {"sql": "SELECT fixture_missing_column" + scope}),
            (SQL, {"sql": "SELECT gpa" + scope}),
        ]
    )
    with app_with_model(
        env3,
        model,
        monkeypatch,
    ) as client:
        headers = env3.headers["student"]
        frames = events(
            client.post(
                CHAT,
                headers=headers,
                json={"query": marker + " 查询本人绩点"},
            )
        )
        assert [data["status"] for event, data in frames if event == "tool_end"] == [
            "error",
            "success",
        ]
        assert any("第 1 次修正" in data["reason"] for event, data in frames if event == "reflect")
        trace = client.get("/api/v1/traces/" + frames[0][1]["session_id"], headers=headers).json()
        errors = [step for step in trace["steps"] if step["status"] == "error"]
        assert len(errors) == 1 and errors[0]["error_detail"] and errors[0]["tool_name"] == SQL
        unauthorized_review = client.get(
            "/api/v1/traces/" + trace["session_id"],
            headers=env3.headers["admin"],
            params={"include_messages": True},
        )
        assert unauthorized_review.status_code == 403


@pytest.mark.parametrize(("role", "action"), [("admin", "approve"), ("student", "reject")])
def test_restart_hitl_sse_owner_trace_and_once_only_decision(
    env3,
    marker,
    monkeypatch,
    role,
    action,
):
    target = "20230102" if role == "admin" else "20230101"
    base = f" WHERE student_no = '{target}'"
    actions = [
        (
            SQL,
            {
                "sql": "SELECT gpa, comprehensive_rank_pct, has_disciplinary_record FROM biz_students"
                + base
            },
        ),
    ]
    if role == "admin":
        actions.insert(
            0, (SEARCH, {"query": "本科生一等奖学金 计算机科学与技术 专业门槛", "top_k": 5})
        )
        actions.extend(
            [
                (
                    SQL,
                    {
                        "sql": "SELECT COUNT(*) AS failed FROM biz_scores"
                        + base
                        + " AND course_type = 'required' AND is_failed = 1"
                    },
                ),
                (
                    SQL,
                    {
                        "sql": "SELECT SUM(recognized_credits) AS credits FROM biz_innovation_credits"
                        + base
                        + " AND verified = 1"
                    },
                ),
            ]
        )
    model = ScriptedModel([*actions, ticket_action(target)])
    headers = env3.headers
    with app_with_model(
        env3,
        model,
        monkeypatch,
    ) as first:
        stream = events(
            first.post(
                CHAT,
                headers=headers[role],
                json={"query": marker + " 请核对学业并提交预审"},
            )
        )
        sid = stream[0][1]["session_id"]
        card = dict(stream)["hitl_required"]
        assert card["status"] == "pending_hitl" and card["student_no"] == target
        assert {"ticket_id", "ticket_no", "conclusion", "evidence"} <= card.keys()
        if role == "admin":
            evidence = card["evidence"]["details"]
            assert len(evidence["academic_queries"]) == 3 and evidence["policy_sources"]
            assert all(item["row_count"] == 1 for item in evidence["academic_queries"])
        assert (
            first.post(
                CHAT,
                headers=headers[role],
                json={"query": "续聊", "session_id": sid},
            ).status_code
            == 409
        )
        decision_url = f"{TICKETS}/{card['ticket_id']}/decision"
        decision = {"action": action, "comment": "请补充课程原始成绩记录"}
        assert (
            first.post(
                decision_url,
                headers=headers["student"],
                json=decision,
            ).status_code
            == 403
        )
        assert (
            len(
                [
                    t
                    for t in first.get(
                        TICKETS,
                        headers=headers["admin"],
                        params={"status": "pending_hitl"},
                    ).json()
                    if t["id"] == card["ticket_id"]
                ]
            )
            == 1
        )
        if role == "admin":
            assert first.get("/api/v1/traces/" + sid, headers=headers["student"]).status_code == 404
            assert (
                first.post(
                    CHAT,
                    headers=headers["student"],
                    json={"query": "续聊", "session_id": sid},
                ).status_code
                == 404
            )
            assert all(
                t["id"] != card["ticket_id"]
                for t in first.get(TICKETS, headers=headers["student"]).json()
            )

        async def persisted():
            async with first.app.state.session_factory() as db:
                row = await db.get(AgentSession, sid)
                record = read_record(row)
                assert row.status == "waiting_hitl" and record["latest"] in record["snapshots"]
                ticket = await db.get(BizApprovalTicket, card["ticket_id"])
                assert ticket.status == "pending_hitl" and ticket.reviewer_id is None

        first.portal.call(persisted)

    resumed_model = ScriptedModel()
    with app_with_model(
        env3,
        resumed_model,
        monkeypatch,
    ) as restarted:
        # 新建 App、Graph、数据库连接池和 Checkpointer，并发发出两个相同的人工决议。
        def submit(_):
            return restarted.post(
                decision_url,
                headers=headers["admin"],
                json=decision,
            )

        with ThreadPoolExecutor(max_workers=2) as clients:
            replies = list(clients.map(submit, range(2)))
        assert sorted(reply.status_code for reply in replies) == [200, 409]
        completed = next(reply.json() for reply in replies if reply.status_code == 200)
        assert completed["status"] == ("approved" if action == "approve" else "rejected")
        assert card["ticket_no"] in completed["answer"]
        if action == "reject":
            assert decision["comment"] in completed["answer"]
            assert decision["comment"] in str(resumed_model.stream_inputs)
            # 单看回执不足以证明合成节点修订结论，必须核对模型补件答复和决议上下文。
            assert "需按意见补充：" + decision["comment"] in completed["answer"]
            assert "修订原结论" in resumed_model.stream_inputs[-1][0]["content"]
            assert not resumed_model.inputs and not resumed_model.router_inputs
        assert (
            restarted.post(
                decision_url,
                headers=headers["admin"],
                json=decision,
            ).status_code
            == 409
        )
        trace = restarted.get("/api/v1/traces/" + sid, headers=headers["admin"]).json()
        assert trace["status"] == "completed"
        assert "messages" not in trace
        review_trace = restarted.get(
            "/api/v1/traces/" + sid,
            headers=headers["admin"],
            params={"include_messages": True},
        )
        assert review_trace.status_code == 200
        messages = review_trace.json()["messages"]
        assert [message["role"] for message in messages] == ["user", "assistant"]
        assert messages[-1]["content"] == completed["answer"]
        student_trace = restarted.get(
            "/api/v1/traces/" + sid,
            headers=headers["student"],
            params={"include_messages": True},
        )
        assert student_trace.status_code == (404 if role == "admin" else 200)
        assert [s["step_index"] for s in trace["steps"]] == list(range(1, len(trace["steps"]) + 1))
        assert trace["total_prompt_tokens"] == sum(s["prompt_tokens"] for s in trace["steps"]) > 0
        assert any(
            s["node_name"] == "hitl_gate" and s["status"] == "interrupted" for s in trace["steps"]
        )
        assert any(s["node_name"] == "synthesizer" for s in trace["steps"])
        follow = events(
            restarted.post(
                CHAT,
                headers=headers[role],
                json={"query": "回顾刚才的申请", "session_id": sid},
            )
        )
        assert follow[0][1]["turn_id"] != stream[0][1]["turn_id"] and "token" in dict(follow)
        history = restarted.get("/api/v1/chat/sessions", headers=headers[role]).json()
        messages = next(row["messages"] for row in history if row["session_id"] == sid)
        assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
        assert card["ticket_no"] in str(resumed_model.inputs)


def test_real_cross_document_retrieval_citations_and_compact_observations(
    env3,
    marker,
    monkeypatch,
):
    model = ScriptedModel(
        [
            (SEARCH, {"query": "大三必修课挂科补考通过能否评校级优秀学生奖学金", "top_k": 5}),
            (SEARCH, {"query": "本科生奖学金评定办法 共同条件 课程成绩 附件二", "top_k": 5}),
        ]
    )
    with app_with_model(
        env3,
        model,
        monkeypatch,
    ) as client:
        reply = client.post(
            CHAT,
            headers=env3.headers["student"],
            json={"query": marker + " 必修课挂科补考通过能否评奖"},
        )
        stream = events(reply)
        starts = [data for name, data in stream if name == "tool_start"]
        assert len(starts) == 2 and all(data["tool"] == SEARCH for data in starts), [
            (name, data.get("summary") or data.get("reason") or data.get("delta"))
            for name, data in stream
            if name in {"tool_end", "reflect", "token"}
        ]
        assert all(set(data) == {"step", "tool", "args"} for data in starts)
        assert any(
            name == "reflect"
            and "候选援引：附件二" in data["reason"]
            and "所依据的主文" in data["reason"]
            for name, data in stream
        )
        ends = [data for name, data in stream if name == "tool_end"]
        assert all(
            set(data) == {"step", "tool", "latency_ms", "status", "summary"} for data in ends
        )
        assert all(data["status"] == "success" for data in ends)
        items = dict(stream)["citations"]["items"]
        assert len({row["chunk_id"] for row in items}) == len(items)
        assert any("附件二" in row["doc_title"] for row in items)
        assert any("奖学金评定办法" in row["doc_title"] and row["page_no"] == 2 for row in items), [
            (row["doc_title"], row["section_title"], row["page_no"]) for row in items
        ]
        assert any(f"[chunk_{row['chunk_id']}]" in str(stream) for row in items)
        trace = client.get(
            "/api/v1/traces/" + stream[0][1]["session_id"], headers=env3.headers["student"]
        ).json()
        assert all(s["node_name"] != "context_compressor" for s in trace["steps"])
        assert dict(stream)["done"]["prompt_tokens"] == trace["total_prompt_tokens"] > 0


def test_lost_draft_receipt_reuses_one_pending_ticket_after_restart(
    env3,
    marker,
    monkeypatch,
):
    original = MCPClient.call
    headers = env3.headers["student"]

    async def lost_receipt(self, state, name, arguments, *, phase):
        result = await original(self, state, name, arguments, phase=phase)
        if phase == "propose":
            raise BusinessError(504, "MCP_TIMEOUT", "模拟数据库提交后回执中断")
        return result

    with monkeypatch.context() as transport:
        transport.setattr(MCPClient, "call", lost_receipt)
        model = ScriptedModel([ticket_action("20230101")])
        with app_with_model(env3, model, monkeypatch) as first:
            initial = events(first.post(CHAT, headers=headers, json={"query": marker + " 恢复草案"}))
            sid = initial[0][1]["session_id"]
            assert "hitl_required" not in dict(initial)
            assert any("待确认" in data["delta"] for event, data in initial if event == "token")

    with app_with_model(env3, ScriptedModel(), monkeypatch) as restarted:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            trace = restarted.get("/api/v1/traces/" + sid, headers=headers).json()
            if trace["status"] == "waiting_hitl":
                break
            time.sleep(0.1)
        assert trace["status"] == "waiting_hitl"
        tickets = restarted.get(TICKETS, headers=headers).json()
        own = [ticket for ticket in tickets if ticket["session_id"] == sid]
        assert len(own) == 1 and own[0]["status"] == "pending_hitl"
