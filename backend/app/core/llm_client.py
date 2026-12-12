"""通过同一异步适配层调用聊天、向量化和 Cross-Encoder 重排服务。"""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from copy import copy
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessageParam
from pydantic import BaseModel, FiniteFloat, SecretStr

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.network import is_transient_status, retry_transient

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class _Endpoint:
    name: str
    base_url: str | None
    api_key: SecretStr | None
    model: str
    timeout: float


class RerankHit(BaseModel):
    """重排服务返回的候选下标及有限分数。"""

    index: int
    relevance_score: FiniteFloat


class _RerankResponse(BaseModel):
    results: list[RerankHit]


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, APIStatusError):
        return is_transient_status(exc.status_code)
    return isinstance(exc, (APIConnectionError, httpx.TransportError, TimeoutError))


def _usable_token(key: SecretStr | None) -> str | None:
    value = key.get_secret_value().strip() if key is not None else ""
    placeholders = ("replace", "your", "placeholder", "example", "dummy", "sk-replace", "sk-your")
    if not value or value.lower().startswith(placeholders):
        return None
    return value


def _require_token(endpoint: _Endpoint) -> str:
    token = _usable_token(endpoint.api_key)
    if endpoint.base_url is None or token is None:
        raise BusinessError(503, "MODEL_NOT_CONFIGURED", f"{endpoint.name} 服务尚未配置")
    return token


class ModelClient:
    """共用 HTTP 连接并统一模型超时、重试、响应校验和公开错误。"""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._http = http
        self._chat_options: dict[str, float] = {}
        if settings.llm_provider == "ollama":
            local_url = str(settings.ollama_base_url)
            local_token = SecretStr("ollama")
            local_rerank_url = settings.ollama_rerank_base_url
            self._chat = _Endpoint(
                "LLM",
                local_url,
                local_token,
                settings.ollama_llm_model,
                45,
            )
            self._embed = _Endpoint(
                "Embedding",
                local_url,
                local_token,
                settings.ollama_embedding_model,
                25,
            )
            self._rerank = _Endpoint(
                "Rerank",
                str(local_rerank_url) if local_rerank_url is not None else None,
                local_token,
                settings.ollama_rerank_model,
                20,
            )
        else:
            embedding_url = str(settings.embedding_base_url)
            rerank_url = str(settings.rerank_base_url or settings.embedding_base_url)
            # 仅在端点相同时沿用 Embedding 密钥，避免把凭据发送给另一个服务。
            rerank_key = settings.rerank_api_key
            if _usable_token(rerank_key) is None and rerank_url.rstrip("/") == embedding_url.rstrip("/"):
                rerank_key = settings.embedding_api_key
            self._chat = _Endpoint(
                "LLM",
                str(settings.llm_base_url),
                settings.llm_api_key,
                settings.llm_model,
                45,
            )
            self._embed = _Endpoint(
                "Embedding",
                embedding_url,
                settings.embedding_api_key,
                settings.embedding_model,
                25,
            )
            self._rerank = _Endpoint(
                "Rerank",
                rerank_url,
                rerank_key,
                settings.rerank_model,
                20,
            )

    def for_evaluation(self) -> "ModelClient":
        """共用端点和连接池，为各组问答及裁判单独固定采样温度。"""
        model = copy(self)
        model._chat_options = {"temperature": 0.0}
        return model

    @property
    def chat_model(self) -> str:
        """仅对外提供用于批次对照的模型名。"""
        return self._chat.model

    def for_judge(self, settings: Settings) -> "ModelClient":
        """独立裁判沿用统一重试和采样策略，绝不跨地址转发主模型凭据。"""
        model = self.for_evaluation()
        url = str(settings.judge_llm_base_url or self._chat.base_url).rstrip("/")
        key = settings.judge_llm_api_key
        if url == str(self._chat.base_url).rstrip("/") and not _usable_token(key):
            key = self._chat.api_key
        model._chat = _Endpoint(
            "Judge",
            url,
            key,
            settings.judge_llm_model.strip() or self.chat_model,
            self._chat.timeout,
        )
        return model

    async def _call(
        self,
        endpoint: _Endpoint,
        operation: Callable[[AsyncOpenAI], Awaitable[T]],
        can_retry: Callable[[Exception], bool] = _is_transient,
    ) -> T:
        token = _require_token(endpoint)
        client = AsyncOpenAI(
            base_url=endpoint.base_url,
            api_key=token,
            http_client=self._http,
            timeout=endpoint.timeout,
            max_retries=0,
        )

        try:
            async with asyncio.timeout(endpoint.timeout):
                return await retry_transient(lambda: operation(client), can_retry)
        except (APIError, httpx.HTTPError, TimeoutError, ValueError) as exc:
            # 厂商响应和 SDK 异常可能含请求凭据及原文，日志只记录操作和错误类别。
            logger.warning("%s 请求失败 (%s)", endpoint.name, type(exc).__name__)
            if isinstance(exc, (APITimeoutError, TimeoutError)):
                raise BusinessError(504, "MODEL_TIMEOUT", f"{endpoint.name} 服务请求超时") from None
            raise BusinessError(502, "MODEL_UNAVAILABLE", f"{endpoint.name} 服务暂不可用") from None

    async def chat(
        self,
        messages: list[ChatCompletionMessageParam],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ChatCompletion:
        """用统一端点完成普通、工具或结构化对话，保留原始 usage。"""
        options: dict[str, Any] = dict(self._chat_options)
        if tools:
            options["tools"] = tools
        if response_format:
            options["response_format"] = response_format
        return await self._call(
            self._chat,
            lambda client: client.chat.completions.create(
                model=self._chat.model,
                messages=messages,
                **options,
            ),
        )

    async def stream_chat(
        self,
        messages: list[ChatCompletionMessageParam],
        on_token: Callable[[str], None],
    ) -> dict[str, int]:
        """边接收边推送可见回答，返回服务端上报的 Token 数。"""
        emitted = False

        async def consume(client: AsyncOpenAI) -> dict[str, int]:
            nonlocal emitted
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
            stream = await client.chat.completions.create(
                model=self._chat.model,
                messages=messages,
                stream=True,
                stream_options={"include_usage": True},
                **self._chat_options,
            )
            async with stream:
                async for chunk in stream:
                    if chunk.usage:
                        usage = {
                            "prompt_tokens": chunk.usage.prompt_tokens,
                            "completion_tokens": chunk.usage.completion_tokens,
                        }
                    if chunk.choices and (delta := chunk.choices[0].delta.content):
                        emitted = True
                        on_token(delta)
            return usage

        # 已向浏览器送出的字符无法撤销，中途断连时由上层给出明确结束状态。
        return await self._call(
            self._chat,
            consume,
            lambda exc: not emitted and _is_transient(exc),
        )

    def require_chat_configuration(self) -> None:
        """启动评测前核对聊天配置，避免为无法生成答案的批次构建向量索引。"""
        _require_token(self._chat)

    def require_embedding_configuration(self) -> None:
        """初始化样本文档前校验配置存在，避免生成一批无凭据的失败记录。"""
        _require_token(self._embed)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """返回与输入顺序一致的向量，拒绝缺项、重复下标和异常数值。"""
        if not texts:
            return []
        response = await self._call(
            self._embed,
            lambda client: client.embeddings.create(
                model=self._embed.model,
                input=texts,
                encoding_format="float",
            ),
        )
        try:
            indexed = sorted(response.data, key=lambda item: item.index)
            if [item.index for item in indexed] != list(range(len(texts))):
                raise ValueError
            vectors = [item.embedding for item in indexed]
            dimension = len(vectors[0])
            if not dimension or any(
                len(vector) != dimension or not all(map(math.isfinite, vector)) or not any(vector)
                for vector in vectors
            ):
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            raise BusinessError(502, "INVALID_EMBEDDINGS", "Embedding 服务返回的向量无效") from None
        return vectors

    async def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankHit]:
        """按 SiliconFlow 兼容协议重排候选，并校验返回下标。"""
        limit = min(top_n, len(documents))
        if limit <= 0:
            return []
        response = await self._call(
            self._rerank,
            lambda client: client.post(
                "/rerank",
                cast_to=dict,
                body={
                    "model": self._rerank.model,
                    "query": query,
                    "documents": documents,
                    "top_n": limit,
                },
            ),
        )
        try:
            hits = _RerankResponse.model_validate(response).results
            indexes = {hit.index for hit in hits}
            if len(hits) < limit or len(indexes) != len(hits):
                raise ValueError
            if any(not 0 <= index < len(documents) for index in indexes):
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            raise BusinessError(502, "INVALID_RERANK", "Rerank 服务返回的排名无效") from None
        return sorted(hits, key=lambda hit: (-hit.relevance_score, hit.index))[:limit]
