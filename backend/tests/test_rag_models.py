"""用受控 HTTP 响应核对模型协议、时间预算、重试和权限模式。"""

import asyncio
import json
import logging

import httpx
import pytest

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient


def _settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        mysql_dsn="mysql+asyncmy://test@127.0.0.1/campusflow",
        jwt_secret_key="stage2-fixture-key-not-for-deployment",
        **overrides,
    )


def _embedding_response(items: list[tuple[int, list[float]]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "object": "list",
            "model": "fixture",
            "usage": {"prompt_tokens": 2, "total_tokens": 2},
            "data": [
                {"object": "embedding", "index": index, "embedding": vector}
                for index, vector in items
            ],
        },
    )


def test_openai_compatible_embedding_and_rerank_use_expected_protocols() -> None:
    settings = _settings(
        embedding_base_url="https://embedding.example/v1",
        embedding_api_key="fixture-embedding-key",
        rerank_base_url="https://rerank.example/v1",
        rerank_api_key="fixture-rerank-key",
    )
    sent = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        payload = json.loads(request.content)
        if request.url.path == "/v1/embeddings":
            assert request.headers["Authorization"] == "Bearer fixture-embedding-key"
            assert request.extensions["timeout"]["read"] == 25
            assert payload["model"] == "BAAI/bge-m3"
            assert payload["input"] == ["正文甲", "正文乙"] and payload["encoding_format"] == "float"
            return _embedding_response([(1, [0.0, 1.0]), (0, [1.0, 0.0])])
        assert request.url.path == "/v1/rerank"
        assert request.headers["Authorization"] == "Bearer fixture-rerank-key"
        assert request.extensions["timeout"]["read"] == 20
        assert payload == {
            "model": "BAAI/bge-reranker-v2-m3",
            "query": "甲",
            "documents": ["正文甲", "正文乙"],
            "top_n": 1,
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.2},
                    {"index": 0, "relevance_score": 0.8},
                ],
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            model = ModelClient(settings, http)
            assert await model.embed(["正文甲", "正文乙"]) == [[1.0, 0.0], [0.0, 1.0]]
            (hit,) = await model.rerank("甲", ["正文甲", "正文乙"], 1)
            assert (hit.index, hit.relevance_score) == (0, 0.8)

    asyncio.run(run())
    assert sent == ["/v1/embeddings", "/v1/rerank"]


@pytest.mark.parametrize(("status", "attempts"), [(503, 3), (401, 1)])
def test_model_retry_is_bounded_and_logs_are_redacted(
    status: int,
    attempts: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(embedding_api_key="fixture-sensitive-key")
    calls = 0

    def reply(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": "fixture-sensitive-key 私有输入"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            with pytest.raises(BusinessError) as failure:
                await ModelClient(settings, http).embed(["私有输入"])
            assert failure.value.code == "MODEL_UNAVAILABLE"
            assert "fixture-sensitive-key" not in failure.value.detail

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    assert calls == attempts
    assert "fixture-sensitive-key" not in caplog.text and "私有输入" not in caplog.text


def test_ollama_uses_local_chat_and_embedding_and_requires_local_rerank() -> None:
    settings = _settings(
        llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434/v1",
        embedding_api_key="fixture-unused-cloud-token",
        rerank_api_key="fixture-unused-cloud-rerank-token",
    )
    calls = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.headers["Authorization"] == "Bearer ollama"
        calls.append(request.url.path)
        if request.url.path == "/v1/embeddings":
            assert json.loads(request.content)["model"] == "bge-m3"
            return _embedding_response([(0, [1.0, 0.0])])
        assert request.url.path == "/v1/chat/completions"
        assert request.extensions["timeout"]["read"] == 45
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "fixture",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "完成"},
                             "finish_reason": "stop"}],
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            model = ModelClient(settings, http)
            assert await model.embed(["课程"]) == [[1.0, 0.0]]
            response = await model.chat([{"role": "user", "content": "课程"}])
            assert response.choices[0].message.content == "完成"
            with pytest.raises(BusinessError) as failure:
                await model.rerank("课程", ["正文"], 1)
            assert failure.value.code == "MODEL_NOT_CONFIGURED"

    asyncio.run(run())
    assert calls == ["/v1/embeddings", "/v1/chat/completions"]


@pytest.mark.parametrize("separate_rerank", [True, False])
def test_missing_model_credentials_never_send_requests(separate_rerank: bool) -> None:
    settings = _settings(
        embedding_api_key="fixture-valid-key" if separate_rerank else "replace_embedding_api_key",
        rerank_base_url="https://other.example/v1" if separate_rerank else None,
        rerank_api_key=None,
    )

    def unexpected(_request: httpx.Request) -> httpx.Response:
        pytest.fail("未配置当前端点密钥时不应发送模型请求")

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as http:
            model = ModelClient(settings, http)
            with pytest.raises(BusinessError) as failure:
                if separate_rerank:
                    await model.rerank("课程", ["正文"], 1)
                else:
                    await model.embed(["课程"])
            assert failure.value.code == "MODEL_NOT_CONFIGURED"

    asyncio.run(run())
