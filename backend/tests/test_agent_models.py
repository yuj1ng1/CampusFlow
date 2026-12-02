"""在兼容端点的真实 SDK 编解码路径验证 Function Calling 与 SSE 增量协议。"""

import asyncio
import json

import httpx
import pytest

from backend.app.agent.tracer import redact
from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient
from backend.tests.test_rag_models import _settings


def test_function_call_roundtrip_and_provider_usage() -> None:
    def reply(request):
        obj = json.loads(request.content)
        assert (
            obj["tools"][0]["function"]["name"] == "read_example"
            and request.extensions["timeout"]["read"] == 45
        )
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "object": "chat.completion",
                "created": 0,
                "model": "fixture",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "read_example", "arguments": "{}"},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            result = await ModelClient(_settings(llm_provider="ollama"), http).chat(
                [{"role": "user", "content": "演示"}],
                tools=[
                    {
                        "type": "function",
                        "function": {"name": "read_example", "parameters": {"type": "object"}},
                    }
                ],
            )
            assert result.choices[0].message.tool_calls[0].function.name == "read_example"
            assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (12, 4)

    asyncio.run(run())


def _frame(delta="", usage=None):
    obj = {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "fixture",
        "choices": [{"index": 0, "delta": {"content": delta}}] if delta else [],
        "usage": usage,
    }
    return ("data: " + json.dumps(obj) + "\n\n").encode()


@pytest.mark.parametrize("disconnect", [False, True])
def test_stream_delta_usage_and_no_replay_after_visible_output(disconnect):
    received, attempts = [], []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _frame("甲")
            if disconnect:
                raise httpx.ReadError("fixture stream closed")
            yield _frame("乙")
            yield _frame(usage={"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10})
            yield b"data: [DONE]\n\n"

    def reply(request):
        attempts.append(1)
        data = json.loads(request.content)
        assert data["stream"] and data["stream_options"]["include_usage"]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Body(),
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            client = ModelClient(_settings(llm_provider="ollama"), http)
            call = client.stream_chat([{"role": "user", "content": "演示"}], received.append)
            if disconnect:
                with pytest.raises(BusinessError):
                    await call
            else:
                assert await call == {"prompt_tokens": 8, "completion_tokens": 2}

    asyncio.run(run())
    assert attempts == [1] and received == (["甲"] if disconnect else ["甲", "乙"])


def test_audit_redacts_authorization_and_named_secret_values():
    text = 'Authorization: Bearer synthetic-value, "api_key": "synthetic-key", password=synthetic-password'
    assert "synthetic-" not in redact(text)
