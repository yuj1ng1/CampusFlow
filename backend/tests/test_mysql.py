"""对照冻结的建表基线，并可用实际 Compose 数据库验证结构与接口。"""

import asyncio
import os
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex
from typing import TypeVar

import httpx
import pytest
from dotenv import dotenv_values
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import Connection, Table, UniqueConstraint, inspect, select, text
from sqlalchemy.engine import make_url

from backend.app.db.models import Base, BizInnovationCredit, BizScore, BizStudent, SysUser
from backend.app.db.session import build_engine
from backend.app.main import create_app
from scripts.seed_mock_data import SeedSettings, generate_mock_data, seed_mock_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
T = TypeVar("T")


@dataclass(frozen=True)
class ComposeServices:
    """记录当前本地 Compose 演示库和宿主机接口地址。"""

    settings: SeedSettings
    backend_url: str
    qdrant_url: str


@pytest.fixture(scope="module")
def services() -> ComposeServices:
    if os.environ.get("CAMPUSFLOW_RUN_COMPOSE_TESTS") != "1":
        pytest.skip("在 Stage 1 Compose 演示库显式设置 CAMPUSFLOW_RUN_COMPOSE_TESTS=1 后运行")

    env_file = PROJECT_ROOT / ".env"
    env_values = dotenv_values(env_file) | os.environ.copy()
    config = SeedSettings(_env_file=env_file)
    mysql_url = make_url(config.mysql_dsn.get_secret_value()).set(
        host="127.0.0.1",
        port=int(env_values.get("MYSQL_HOST_PORT") or 3306),
    )
    backend_url = f"http://127.0.0.1:{env_values.get('BACKEND_HOST_PORT') or 8000}"
    qdrant_url = f"http://127.0.0.1:{env_values.get('QDRANT_HOST_PORT') or 6333}"
    settings = config.model_copy(
        update={
            "mysql_dsn": SecretStr(mysql_url.render_as_string(hide_password=False)),
            "qdrant_url": AnyHttpUrl(qdrant_url),
        },
    )
    return ComposeServices(settings, backend_url, qdrant_url)


def _with_database(services: ComposeServices, verify: Callable[[Connection], T]) -> T:
    async def run() -> T:
        engine = build_engine(services.settings.mysql_dsn.get_secret_value())
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(verify)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_init_sql_preserves_frozen_ddl() -> None:
    design = (PROJECT_ROOT / "docs/development_design.md").read_text(encoding="utf-8")
    ddl = design.split("### 5.2 ", 1)[1].split("```sql", 1)[1].split("```", 1)[0].strip()
    script = (PROJECT_ROOT / "scripts/init_db.sql").read_text(encoding="utf-8")
    assert script.count("CREATE TABLE IF NOT EXISTS ") == 11
    schema = script[script.index("CREATE DATABASE"):]
    assert schema.replace("CREATE TABLE IF NOT EXISTS ", "CREATE TABLE ").strip() == ddl


def _normalized_default(value: str | None) -> str | None:
    if value is None or value.upper() == "NULL":
        return None
    if value.lower().startswith("current_timestamp"):
        return value.upper().replace("()", "")
    return value.strip("'")


def _assert_schema(connection: Connection) -> None:
    database = inspect(connection)
    dialect = connection.dialect
    assert connection.scalar(text("SELECT VERSION()")).startswith("8.0.")
    assert connection.scalar(text("SELECT @@character_set_database")) == "utf8mb4"
    assert connection.scalar(text("SELECT @@collation_database")) == "utf8mb4_unicode_ci"
    assert set(database.get_table_names()) == set(Base.metadata.tables)

    for table in Base.metadata.tables.values():
        actual_columns = database.get_columns(table.name)
        assert [column["name"] for column in actual_columns] == list(table.columns.keys())
        for actual, model in zip(actual_columns, table.columns, strict=True):
            # MySQL 可能在反射中展开继承的字符集和排序规则，单独核对这些属性。
            actual_type = actual["type"]
            assert getattr(actual_type, "charset", None) in (None, "utf8mb4")
            assert getattr(actual_type, "collation", None) in (None, "utf8mb4_unicode_ci")
            type_sql = actual_type.compile(dialect=dialect)
            type_sql = type_sql.removesuffix(" COLLATE utf8mb4_unicode_ci")
            type_sql = type_sql.removesuffix(" CHARACTER SET utf8mb4")
            assert type_sql == model.type.compile(dialect=dialect)
            assert actual["nullable"] == model.nullable
            assert bool(actual.get("autoincrement")) == (model.autoincrement is True)
            expected_default = str(model.server_default.arg) if model.server_default else None
            assert _normalized_default(actual["default"]) == _normalized_default(expected_default)
            assert (actual.get("comment") or None) == model.comment

        assert database.get_table_comment(table.name)["text"] == table.comment
        assert database.get_table_options(table.name)["mysql_engine"] == "InnoDB"
        assert database.get_pk_constraint(table.name)["constrained_columns"] == [
            column.name for column in table.primary_key
        ]

        actual_indexes = {
            (index["name"], tuple(index["column_names"]))
            for index in database.get_indexes(table.name)
            if not index["unique"]
        }
        assert actual_indexes == {
            (index.name, tuple(index.columns.keys())) for index in table.indexes
        }
        expected_unique = {
            tuple(constraint.columns.keys())
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        assert {
            tuple(constraint["column_names"])
            for constraint in database.get_unique_constraints(table.name)
        } == expected_unique
        assert {
            (
                attribute["name"],
                attribute["constrained_columns"][0],
                attribute["referred_table"],
                attribute["referred_columns"][0],
                attribute["options"].get("ondelete"),
            )
            for attribute in database.get_foreign_keys(table.name)
        } == {
            (
                key.constraint.name,
                key.parent.name,
                key.column.table.name,
                key.column.name,
                key.ondelete,
            )
            for key in table.foreign_keys
        }


@pytest.mark.integration
def test_mysql_schema_matches_all_orm_models(services: ComposeServices) -> None:
    _with_database(services, _assert_schema)


def _data_ids(connection: Connection) -> dict[str, tuple[int, ...]]:
    tables = [model.__table__ for model in (SysUser, BizStudent, BizScore, BizInnovationCredit)]
    return {
        table.name: tuple(connection.scalars(select(table.c.id).order_by(table.c.id)))
        for table in tables
    }


def _assert_seeded_rows(connection: Connection) -> None:
    demo = generate_mock_data()
    student_columns = ("student_no",)
    score_columns = ("student_no", "course_code", "semester")
    credit_columns = ("student_no", "category", "title", "awarded_date")
    fixtures = (
        (BizStudent.__table__, demo.students, student_columns),
        (BizScore.__table__, demo.scores, score_columns),
        (BizInnovationCredit.__table__, demo.innovation, credit_columns),
    )
    for table, expected, keys in fixtures:
        columns = [table.c[name] for name in expected[0]]
        actual = connection.execute(select(*columns)).mappings().all()
        assert len(actual) == len(expected)
        assert {tuple(row[key] for key in keys): dict(row) for row in actual} == {
            tuple(row[key] for key in keys): row for row in expected
        }

    users: Table = SysUser.__table__
    accounts = connection.execute(
        select(users.c.username, users.c.role, users.c.student_no),
    )
    assert set(accounts) == {
        ("student_demo", "student", "20230101"),
        ("admin_demo", "teacher_admin", None),
    }


@pytest.mark.integration
def test_mysql_seed_repeat_and_full_data_alignment(services: ComposeServices) -> None:
    before = _with_database(services, _data_ids)
    first = asyncio.run(seed_mock_data(services.settings))
    second = asyncio.run(seed_mock_data(services.settings))
    assert first == second == {table: 0 for table in before}
    assert {table: len(ids) for table, ids in before.items()} == {
        "sys_users": 2,
        "biz_students": 80,
        "biz_scores": 1600,
        "biz_innovation_credits": 160,
    }
    assert _with_database(services, _data_ids) == before
    _with_database(services, _assert_seeded_rows)


@pytest.mark.integration
def test_compose_health_and_qdrant(services: ComposeServices) -> None:
    with httpx.Client(timeout=5, trust_env=False) as http:
        health = http.get(f"{services.backend_url}/health")
        vector_store = http.get(f"{services.qdrant_url}/readyz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "mysql": "ok", "qdrant": "ok"}
    assert vector_store.status_code == 200


@pytest.mark.integration
def test_health_reports_unreachable_qdrant(services: ComposeServices) -> None:
    # 保留一个未监听的本地端口，验证故障分支时无需中断实际 Qdrant。
    with socket.socket() as closed_endpoint:
        closed_endpoint.bind(("127.0.0.1", 0))
        port = closed_endpoint.getsockname()[1]
        settings = services.settings.model_copy(
            update={"qdrant_url": AnyHttpUrl(f"http://127.0.0.1:{port}")},
        )
        with TestClient(create_app(settings)) as probe:
            health = probe.get("/health")

    assert health.status_code == 503
    assert health.json() == {"status": "unavailable", "mysql": "ok", "qdrant": "unavailable"}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("username", "role", "student_no", "admin_status"),
    [
        ("student_demo", "student", "20230101", 403),
        ("admin_demo", "teacher_admin", None, 200),
    ],
)
def test_compose_auth_and_real_database_admin_guard(
    services: ComposeServices,
    register_admin_probe: Callable[[FastAPI], None],
    username: str,
    role: str,
    student_no: str | None,
    admin_status: int,
) -> None:
    password_field = f"demo_{username.split('_')[0]}_password"
    password = getattr(services.settings, password_field).get_secret_value()
    with httpx.Client(base_url=services.backend_url, timeout=5, trust_env=False) as http:
        login = http.post("/api/v1/auth/login", json={"username": username, "password": password})
        assert login.status_code == 200
        identity = login.json()["user"]
        assert set(identity) == {"id", "username", "display_name", "role", "student_no"}
        assert identity["role"] == role
        assert identity["student_no"] == student_no
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        profile = http.get("/api/v1/auth/me", headers=headers)
        assert profile.status_code == 200
        assert profile.json() == identity

    probe_app = create_app(services.settings)
    register_admin_probe(probe_app)
    with TestClient(probe_app) as probe:
        assert probe.get("/_test/admin", headers=headers).status_code == admin_status


@pytest.mark.integration
def test_compose_login_failure_and_missing_token(services: ComposeServices) -> None:
    with httpx.Client(base_url=services.backend_url, timeout=5, trust_env=False) as http:
        for username in ("student_demo", "missing_demo"):
            login = http.post(
                "/api/v1/auth/login",
                json={"username": username, "password": token_hex(16)},
            )
            assert login.status_code == 401
            assert login.json()["code"] == "INVALID_CREDENTIALS"
        profile = http.get("/api/v1/auth/me")
    assert profile.status_code == 401
    assert profile.headers["WWW-Authenticate"] == "Bearer"
