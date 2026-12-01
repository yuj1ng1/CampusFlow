"""用宿主机的 BGE 模型提供 CampusFlow 所需的向量与精排 HTTP 接口。"""

from __future__ import annotations

import argparse
import asyncio
import math
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from threading import Lock
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder, SentenceTransformer

EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
RERANK_MODEL = "BAAI/bge-reranker-base"

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, strict=True)]
Texts = Annotated[list[NonBlank], Field(min_length=1)]


class EmbeddingRequest(BaseModel):
    """接收单条或批量文本，使用 ModelClient 的浮点向量格式。"""

    model: NonBlank
    input: NonBlank | Texts
    encoding_format: Literal["float"] = "float"


class EmbeddingItem(BaseModel):
    """保留输入下标及对应向量。"""

    object: Literal["embedding"] = "embedding"
    index: int
    embedding: list[float]


class EmbeddingUsage(BaseModel):
    """记录实际进入模型窗口的 Token 数，包含特殊 Token。"""

    prompt_tokens: int
    total_tokens: int


class EmbeddingResponse(BaseModel):
    """返回 OpenAI Embeddings 的列表结构。"""

    object: Literal["list"] = "list"
    data: list[EmbeddingItem]
    model: str
    usage: EmbeddingUsage


class RerankRequest(BaseModel):
    """接收 ModelClient 发送的查询、候选文本和返回数量。"""

    model: NonBlank
    query: NonBlank
    documents: Texts
    top_n: Annotated[int, Field(strict=True, gt=0)]


class RerankItem(BaseModel):
    """保留原候选下标和模型分数。"""

    index: int
    relevance_score: float


class RerankResponse(BaseModel):
    """返回与 ModelClient 兼容的精排结果。"""

    results: list[RerankItem]


@dataclass(slots=True)
class BgeModels:
    """同一进程内复用两套已加载的模型，串行访问推理和分词对象。"""

    embedding_name: str
    embedding_dimension: int
    rerank_name: str
    embedding: SentenceTransformer
    reranker: CrossEncoder
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def embed(self, texts: list[str]) -> EmbeddingResponse:
        """在线程中生成归一化向量，并返回与输入顺序一致的结果。"""
        # 锁在线程内部持有，请求取消后仍等待实际推理结束再释放模型。
        with self._lock:
            vectors = self.embedding.encode(
                texts,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            token_ids = self.embedding.tokenizer(
                texts,
                truncation=True,
                max_length=self.embedding.max_seq_length,
            )["input_ids"]

        if len(vectors) != len(texts) or any(
            len(vector) != self.embedding_dimension or not all(map(math.isfinite, vector))
            for vector in vectors
        ):
            raise HTTPException(status_code=502, detail="Embedding 模型返回了无效向量")
        token_count = sum(map(len, token_ids))
        return EmbeddingResponse(
            model=self.embedding_name,
            data=[
                EmbeddingItem(index=index, embedding=list(vector))
                for index, vector in enumerate(vectors)
            ],
            usage=EmbeddingUsage(prompt_tokens=token_count, total_tokens=token_count),
        )

    def rerank(self, request: RerankRequest) -> RerankResponse:
        """在线程中打分，按分数降序和原下标升序返回候选。"""
        pairs = [(request.query, document) for document in request.documents]
        with self._lock:
            scores = [float(score) for score in self.reranker.predict(pairs, show_progress_bar=False)]

        if len(scores) != len(pairs) or not all(map(math.isfinite, scores)):
            raise HTTPException(status_code=502, detail="Rerank 模型返回了无效分数")
        ordered = sorted(range(len(scores)), key=lambda index: (-scores[index], index))
        return RerankResponse(
            results=[
                RerankItem(index=index, relevance_score=scores[index])
                for index in ordered[:request.top_n]
            ],
        )


def _load_models(embedding_name: str, rerank_name: str, *, offline: bool) -> BgeModels:
    # 重型依赖只在宿主机加载，后端环境可直接导入路由工厂运行契约测试。
    from sentence_transformers import CrossEncoder, SentenceTransformer

    embedding = SentenceTransformer(embedding_name, local_files_only=offline)
    get_dimension = getattr(embedding, "get_embedding_dimension", None)
    dimension = (get_dimension or embedding.get_sentence_embedding_dimension)()
    if not dimension:
        raise RuntimeError("无法确定 Embedding 模型的输出维度")
    return BgeModels(
        embedding_name=embedding_name,
        embedding_dimension=dimension,
        rerank_name=rerank_name,
        embedding=embedding,
        reranker=CrossEncoder(rerank_name, local_files_only=offline),
    )


def create_app(load_models: Callable[[], BgeModels]) -> FastAPI:
    """在开始接收请求前加载两套模型，允许测试注入轻量替身。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.models = await asyncio.to_thread(load_models)
        yield

    app = FastAPI(title="CampusFlow 本地 BGE", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError) -> JSONResponse:
        # 校验错误不回显输入，避免档案正文被写入调用方的错误日志。
        return JSONResponse({"detail": "模型请求参数无效"}, status_code=422)

    @app.get("/health")
    async def health(request: Request) -> dict[str, str | int]:
        models: BgeModels = request.app.state.models
        return {
            "status": "ok",
            "embedding_model": models.embedding_name,
            "embedding_dimension": models.embedding_dimension,
            "rerank_model": models.rerank_name,
        }

    @app.post("/v1/embeddings")
    async def embeddings(payload: EmbeddingRequest, request: Request) -> EmbeddingResponse:
        models: BgeModels = request.app.state.models
        if payload.model != models.embedding_name:
            raise HTTPException(status_code=404, detail="指定的 Embedding 模型未加载")
        texts = [payload.input] if isinstance(payload.input, str) else payload.input
        return await asyncio.to_thread(models.embed, texts)

    @app.post("/v1/rerank")
    async def rerank(payload: RerankRequest, request: Request) -> RerankResponse:
        models: BgeModels = request.app.state.models
        if payload.model != models.rerank_name:
            raise HTTPException(status_code=404, detail="指定的 Rerank 模型未加载")
        return await asyncio.to_thread(models.rerank, payload)

    return app


def main() -> None:
    """从本机缓存启动单进程服务，命令行可调整模型及监听地址。"""
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8009)
    parser.add_argument("--embedding-model", default=EMBEDDING_MODEL)
    parser.add_argument("--rerank-model", default=RERANK_MODEL)
    parser.add_argument("--allow-download", action="store_true", help="缓存缺失时允许下载模型")
    args = parser.parse_args()
    loader = partial(
        _load_models,
        args.embedding_model,
        args.rerank_model,
        offline=not args.allow_download,
    )
    uvicorn.run(
        create_app(loader),
        host=args.host,
        port=args.port,
        workers=1,
    )


if __name__ == "__main__":
    main()
