"""通过实际 FastAPI 路由验证管理权限、上传边界和网页抓取防线。"""

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.agent.services import AgentServices
from backend.app.core.config import Settings
from backend.app.core.security import get_current_user
from backend.app.db.models import SysUser
from backend.app.eval.runner import EvalRunner
from backend.app.main import create_app
from backend.app.rag.indexer import DocumentIndexer

_KB = "/api/v1/kb"


@pytest.fixture
def policy_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    # 本夹具的数据库地址不可达，启动恢复与索引后台任务由真实 Compose 集成测试覆盖。
    monkeypatch.setattr(AgentServices, "start", lambda _agent: None)
    monkeypatch.setattr(EvalRunner, "start", lambda _runner: None)
    monkeypatch.setattr(DocumentIndexer, "run_worker", AsyncMock())
    config = Settings(
        _env_file=None,
        mysql_dsn="mysql+asyncmy://fixture@127.0.0.1:1/campusflow",
        qdrant_url="http://127.0.0.1:1",
        jwt_secret_key="stage2-route-fixture-signing-key",
        kb_upload_dir=tmp_path,
        kb_max_upload_bytes=256,
    )
    app = create_app(config)

    def identity() -> SysUser:
        return SysUser(id=1, role="teacher_admin")

    app.dependency_overrides[get_current_user] = identity
    with TestClient(app) as client:
        yield client
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/upload"),
        ("POST", "/import-url"),
        ("DELETE", "/documents/1"),
        ("POST", "/documents/1/reindex"),
    ],
)
def test_student_cannot_use_any_kb_write_route(policy_client: TestClient, method: str, path: str) -> None:
    policy_client.app.dependency_overrides[get_current_user] = lambda: SysUser(id=1, role="student")
    response = policy_client.request(method, _KB + path)
    assert response.status_code == 403 and response.json()["code"] == "FORBIDDEN"


@pytest.mark.parametrize(("filename", "status", "error"), [
    ("setup.exe", 415, "INVALID_FILE_FORMAT"),
    ("../政策.md", 422, "INVALID_FILENAME"),
    ("..\\政策.md", 422, "INVALID_FILENAME"),
])
def test_upload_rejects_bad_name_before_archiving(
    policy_client: TestClient,
    filename: str,
    status: int,
    error: str,
) -> None:
    response = policy_client.post(_KB + "/upload", files={"file": (filename, b"text")})
    assert response.status_code == status and response.json()["code"] == error


@pytest.mark.parametrize("size", [257, 80_000])
def test_upload_rejects_oversized_file_or_entire_body(policy_client: TestClient, size: int) -> None:
    response = policy_client.post(_KB + "/upload", files={"file": ("政策.md", b"x" * size)})
    assert response.status_code == 413 and response.json()["code"] == "UPLOAD_TOO_LARGE"


def test_upload_caps_stream_without_content_length(policy_client: TestClient) -> None:
    def payload() -> Iterator[bytes]:
        yield b'--test\r\nContent-Disposition: form-data; name="file"; filename="policy.md"\r\n\r\n'
        for _ in range(6):
            yield b"x" * 16_384
        yield b"\r\n--test--\r\n"

    request = policy_client.build_request(
        "POST",
        _KB + "/upload",
        headers={"Content-Type": "multipart/form-data; boundary=test"},
        content=payload(),
    )
    assert "content-length" not in request.headers
    response = policy_client.send(request)
    assert response.status_code == 413 and response.json()["code"] == "UPLOAD_TOO_LARGE"


def test_openapi_and_cors_cover_frozen_paths_and_delete(policy_client: TestClient) -> None:
    paths = policy_client.get("/openapi.json").json()["paths"]
    expected = {
        "/upload": "post",
        "/import-url": "post",
        "/documents": "get",
        "/documents/{id}/chunks": "get",
        "/documents/{id}": "delete",
        "/documents/{id}/reindex": "post",
    }
    for path, verb in expected.items():
        assert verb in paths[_KB + path]
    upload = paths[_KB + "/upload"]["post"]
    schema = upload["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert schema["required"] == ["file"] and schema["properties"]["file"]["format"] == "binary"
    response = policy_client.options(
        _KB + "/documents/1",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE"},
    )
    assert response.status_code == 200
    assert "DELETE" in response.headers["Access-Control-Allow-Methods"]


@pytest.mark.parametrize("url", [
    "file:///fictional-policy.md",
    "http://127.0.0.1",
    "http://10.0.0.1",
    "http://192.168.2.4",
    "http://172.16.0.1",
    "http://169.254.169.254",
    "http://[::1]",
    "http://[fe80::1]",
    "http://[fd00::1]",
    "http://[::ffff:127.0.0.1]",
])
def test_web_import_blocks_non_public_targets_without_sending_http(
    policy_client: TestClient,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unexpected(*_args: Any, **_kwargs: Any) -> httpx.Response:
        pytest.fail("被拒绝的 URL 不应建立 HTTP 连接")

    monkeypatch.setattr(httpx.AsyncClient, "send", unexpected)
    response = policy_client.post(_KB + "/import-url", json={"url": url})
    assert response.status_code == 422 and response.json()["code"] == "WEB_URL_FORBIDDEN"


def test_web_import_rejects_domain_if_any_dns_answer_is_private(
    policy_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = socket.getaddrinfo

    def lookup(host: str, port: int, *args: Any, **kwargs: Any) -> list:
        if host == "notice.example":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))
                for address in ("1.1.1.1", "192.168.1.10")
            ]
        return original(host, port, *args, **kwargs)

    async def unexpected(*_args: Any, **_kwargs: Any) -> httpx.Response:
        pytest.fail("混合 DNS 答复应在连接前被拦截")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(httpx.AsyncClient, "send", unexpected)
    response = policy_client.post(_KB + "/import-url", json={"url": "https://notice.example/a"})
    assert response.status_code == 422 and response.json()["code"] == "WEB_URL_FORBIDDEN"


def test_web_import_pins_approved_address_and_rejects_redirect_to_private_network(
    policy_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = socket.getaddrinfo

    def lookup(host: str, port: int, *args: Any, **kwargs: Any) -> list:
        if host == "notice.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("1.1.1.1", port))]
        return original(host, port, *args, **kwargs)

    sent = []

    async def redirect(_client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        sent.append(str(request.url))
        assert kwargs["follow_redirects"] is False
        assert request.url.host == "1.1.1.1"
        assert request.headers["Host"] == "notice.example"
        assert request.extensions["sni_hostname"] == "notice.example"
        return httpx.Response(
            302,
            request=request,
            headers={"Location": "http://127.0.0.1/fictional-policy"},
        )

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(httpx.AsyncClient, "send", redirect)
    response = policy_client.post(_KB + "/import-url", json={"url": "https://notice.example/a"})
    assert response.status_code == 422 and response.json()["code"] == "WEB_URL_FORBIDDEN"
    assert sent == ["https://1.1.1.1/a"]
