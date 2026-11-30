"""使用内存会话替身验证认证 HTTP 契约、JWT 与 bcrypt。"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from secrets import token_hex

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Select

from backend.app.core.config import Settings
from backend.app.core.security import (
    JWT_ALGORITHM,
    create_access_token,
    hash_password,
    verify_password,
)
from backend.app.db.models import SysUser
from backend.app.db.session import get_session
from backend.app.main import create_app


class MemoryUserSession:
    """为认证测试提供按用户名或主键读取用户的会话替身。"""

    def __init__(self, users: list[SysUser]) -> None:
        self.users = users

    async def scalar(self, statement: Select[tuple[SysUser]]) -> SysUser | None:
        [username] = statement.compile().params.values()
        return next((user for user in self.users if user.username == username), None)

    async def get(self, _model: type[SysUser], user_id: int) -> SysUser | None:
        return next((user for user in self.users if user.id == user_id), None)


@pytest.fixture(scope="module")
def test_password() -> str:
    return token_hex(16)


@pytest.fixture(scope="module")
def test_settings() -> Settings:
    return Settings(
        _env_file=None,
        mysql_dsn="mysql+asyncmy://mock@localhost/campusflow",
        jwt_secret_key=token_hex(32),
    )


@pytest.fixture(scope="module")
def test_user_hash(test_password: str) -> str:
    return hash_password(test_password)


@pytest.fixture
def client(
    test_settings: Settings,
    test_user_hash: str,
    register_admin_probe: Callable[[FastAPI], None],
) -> Iterator[TestClient]:
    users = [
        SysUser(
            id=1,
            username="student_demo",
            display_name="学生演示账号",
            role="student",
            student_no="20230101",
            password_hash=test_user_hash,
        ),
        SysUser(
            id=2,
            username="admin_demo",
            display_name="教务管理员演示账号",
            role="teacher_admin",
            student_no=None,
            password_hash=test_user_hash,
        ),
    ]
    app = create_app(test_settings)
    register_admin_probe(app)
    app.dependency_overrides[get_session] = lambda: MemoryUserSession(users)
    with TestClient(app) as test_client:
        yield test_client


def test_bcrypt_rejects_invalid_input(test_password: str, test_user_hash: str) -> None:
    assert verify_password(test_password, test_user_hash)
    assert not verify_password(token_hex(16), test_user_hash)
    assert not verify_password("学" * 25, test_user_hash)
    assert not verify_password(test_password, "已损坏")
    with pytest.raises(ValueError, match="72"):
        hash_password("学" * 25)


def test_weak_jwt_key_is_rejected() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            mysql_dsn="mysql+asyncmy://mock@localhost/campusflow",
            jwt_secret_key="replace_with_random_32_byte_secret",
        )


def test_openapi_declares_auth_contract(test_settings: Settings) -> None:
    paths = create_app(test_settings).openapi()["paths"]
    auth_paths = {path for path in paths if path.startswith("/api/v1/auth/")}
    assert auth_paths == {"/api/v1/auth/login", "/api/v1/auth/me"}
    assert "/health" in paths
    specs = (
        (paths["/api/v1/auth/login"]["post"], ("401", "422", "503")),
        (paths["/api/v1/auth/me"]["get"], ("401", "503")),
    )
    for route, error_codes in specs:
        for code in error_codes:
            error_schema = route["responses"][code]["content"]["application/json"]["schema"]
            assert error_schema["$ref"] == "#/components/schemas/ErrorResponse"


@pytest.mark.parametrize(
    ("username", "role", "student_no", "admin_status"),
    [
        ("student_demo", "student", "20230101", 403),
        ("admin_demo", "teacher_admin", None, 200),
    ],
)
def test_login_profile_and_role_guard(
    client: TestClient,
    test_password: str,
    username: str,
    role: str,
    student_no: str | None,
    admin_status: int,
) -> None:
    credentials = {"username": username, "password": test_password}
    login = client.post("/api/v1/auth/login", json=credentials)
    assert login.status_code == 200
    assert login.headers["Cache-Control"] == "no-store"
    body = login.json()
    assert set(body) == {"access_token", "token_type", "user"}
    assert body["token_type"] == "bearer"
    assert set(body["user"]) == {"id", "username", "display_name", "role", "student_no"}
    assert body["user"]["username"] == username
    assert body["user"]["role"] == role
    assert body["user"]["student_no"] == student_no

    headers = {"Authorization": f"Bearer {body['access_token']}"}
    profile = client.get("/api/v1/auth/me", headers=headers)
    assert profile.status_code == 200
    assert profile.headers["Cache-Control"] == "no-store"
    assert profile.json() == body["user"]

    admin = client.get("/_test/admin", headers=headers)
    assert admin.status_code == admin_status
    expected = {"role": role} if admin_status == 200 else {
        "code": "FORBIDDEN",
        "message": "需要教务管理员权限",
    }
    assert admin.json() == expected


@pytest.mark.parametrize("username", ["student_demo", "unknown_demo"])
def test_login_failure_does_not_disclose_account(client: TestClient, username: str) -> None:
    login = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": token_hex(16)},
    )
    assert login.status_code == 401
    assert login.json() == {"code": "INVALID_CREDENTIALS", "message": "用户名或密码错误"}


def test_request_validation_does_not_echo_password(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "student_demo", "password": "x" * 257},
    )
    assert response.status_code == 422
    assert response.json() == {"code": "INVALID_REQUEST", "message": "请求参数格式有误"}


@pytest.mark.parametrize(
    ("header", "code"),
    [
        (None, "AUTH_REQUIRED"),
        ("Basic unused", "AUTH_REQUIRED"),
        ("Bearer invalid", "INVALID_TOKEN"),
    ],
)
def test_missing_or_malformed_token(client: TestClient, header: str | None, code: str) -> None:
    headers = {"Authorization": header} if header else {}
    response = client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == code


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("expired", "TOKEN_EXPIRED"),
        ("different_key", "INVALID_TOKEN"),
        ("without_expiration", "INVALID_TOKEN"),
        ("missing_account", "INVALID_TOKEN"),
    ],
)
def test_token_claim_and_signature_validation(
    client: TestClient,
    test_settings: Settings,
    case: str,
    expected_code: str,
) -> None:
    if case == "missing_account":
        token = create_access_token(999, test_settings)
    else:
        now = datetime.now(UTC)
        claims = {"sub": "1", "iat": now - timedelta(minutes=2)}
        if case != "without_expiration":
            claims["exp"] = now + timedelta(minutes=-1 if case == "expired" else 1)
        key = (
            token_hex(32)
            if case == "different_key"
            else test_settings.jwt_secret_key.get_secret_value()
        )
        token = jwt.encode(
            claims,
            key,
            algorithm=JWT_ALGORITHM,
        )

    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["code"] == expected_code


def test_development_cors_preflight(client: TestClient) -> None:
    response = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, Authorization",
        },
    )
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
