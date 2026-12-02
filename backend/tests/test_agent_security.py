"""只在解析器内验证不允许的语句；教务查询实测使用授权只读样本。"""

import asyncio
from contextlib import asynccontextmanager

import pytest

from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import SqlInput
from mcp_server.security import prepare_query
from mcp_server.tools.sql_tool import query_student_academic_sql


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TABLE example",
        "DELETE FROM example",
        "UPDATE example SET x = 1",
        "INSERT INTO example VALUES (1)",
        "ALTER TABLE example ADD c INT",
        "TRUNCATE TABLE example",
        "CREATE TABLE example (id INT)",
        "CALL example()",
        "SELECT 1; SELECT 2",
        "SELECT * FROM sys_users",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM (SELECT * FROM kb_chunks) AS preview",
        "WITH preview AS (SELECT * FROM agent_sessions) SELECT * FROM preview",
        "SELECT * FROM biz_students JOIN biz_approval_tickets USING (student_no)",
        "SELECT student_no FROM biz_students FOR UPDATE",
    ],
)
def test_sql_rejects_unsupported_ast_without_execution(statement: str) -> None:
    with pytest.raises(BusinessError) as refused:
        prepare_query(
            statement,
            "teacher_admin",
            None,
        )
    assert refused.value.code == "SQL_FORBIDDEN"


@pytest.mark.parametrize(
    "call",
    [
        "SLEEP(0)",
        "LOAD_FILE(NULL)",
        "BENCHMARK(0,1)",
        "GET_LOCK(NULL,0)",
        "RELEASE_LOCK(NULL)",
        "EXTRACTVALUE(NULL,NULL)",
        "UPDATEXML(NULL,NULL,NULL)",
        "USER()",
        "VERSION()",
    ],
)
def test_unapproved_functions_never_reach_driver(call: str) -> None:
    with pytest.raises(BusinessError) as refused:
        prepare_query(
            "SELECT " + call + " FROM biz_students",
            "teacher_admin",
            None,
        )
    assert refused.value.code == "SQL_FORBIDDEN"


@pytest.mark.parametrize(
    ("scope", "student_no"),
    [
        ("", "20230101"),
        (" WHERE student_no = '20230105'", "20230101"),
        (" WHERE student_no = '20230101'", None),
        (" WHERE student_no = '20230101'", ""),
    ],
)
def test_student_requires_own_bound_number(scope: str, student_no: str | None) -> None:
    with pytest.raises(BusinessError, match="本人"):
        prepare_query(
            "SELECT student_no FROM biz_students" + scope,
            "student",
            student_no,
        )


@pytest.mark.parametrize(("suffix", "limit"), [("", 50), (" LIMIT 91", 50), (" LIMIT 4", 4)])
def test_bounded_parameterized_sql(suffix: str, limit: int) -> None:
    query = prepare_query(
        "SELECT score FROM biz_scores WHERE student_no = '20230101'" + suffix,
        "student",
        "20230101",
    )
    assert query.statement.endswith(f"LIMIT {limit}")
    assert "MAX_EXECUTION_TIME(3000)" in query.statement and "20230101" not in query.statement
    assert list(query.parameters.values()) == ["20230101", "20230101"]


def test_join_applies_own_filter_to_each_real_source() -> None:
    query = prepare_query(
        "SELECT s.gpa, c.score FROM biz_students s JOIN biz_scores c "
        "ON s.student_no = c.student_no WHERE s.student_no = '20230101'",
        "student",
        "20230101",
    )
    assert query.statement.count("SELECT * FROM") == 2
    assert set(query.parameters.values()) == {"20230101"}


def test_authorized_admin_can_read_cte_and_nested_academic_tables() -> None:
    query = prepare_query(
        "WITH academic AS (SELECT student_no FROM biz_students) "
        "SELECT * FROM academic WHERE student_no IN (SELECT student_no FROM biz_scores)",
        "teacher_admin",
        None,
    )
    assert "WITH" in query.statement and query.statement.endswith("LIMIT 50")


def test_read_timeout_releases_session_and_never_runs_slow_sql() -> None:
    lifecycle = []

    @asynccontextmanager
    async def session():
        class DelayedDriver:
            async def execute(
                self,
                statement,
                parameters=None,
            ):
                lifecycle.append(str(statement))
                if parameters is not None:
                    await asyncio.Event().wait()

        try:
            yield DelayedDriver()
        finally:
            lifecycle.append("released")

    args = SqlInput(
        sql="SELECT student_no FROM biz_students",
        user_role="teacher_admin",
        user_student_no=None,
    )
    with pytest.raises(BusinessError) as refused:
        asyncio.run(query_student_academic_sql(args, session))
    assert refused.value.code == "SQL_TIMEOUT"
    assert lifecycle[0] == "SET TRANSACTION READ ONLY" and lifecycle[-1] == "released"
