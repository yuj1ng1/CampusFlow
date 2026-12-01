"""在不引入宿主机推理依赖的环境中验证本地模型 HTTP 契约。"""

import asyncio
from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from scripts.local_bge_server import EMBEDDING_MODEL, RERANK_MODEL, BgeModels, create_app


class StubEmbedding:
    """提供固定向量和分词结果，并记录执行线程及归一化开关。"""

    max_seq_length = 512
    vectors = [[0.6, 0.8], [0.0, 1.0]]

    def encode(
        self,
        texts: list[str],
        *,
        normalize_embeddings: bool,
        show_progress_bar: bool,
    ) -> list[list[float]]:
        assert normalize_embeddings and not show_progress_bar
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        self.calls.append(texts)
        return self.vectors[:len(texts)]

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def tokenizer(
        self,
        texts: list[str],
        *,
        truncation: bool,
        max_length: int,
    ) -> dict[str, list[list[int]]]:
        assert truncation and max_length == self.max_seq_length
        return {"input_ids": [[101, *map(ord, text), 102] for text in texts]}


class StubReranker:
    """提供带并列分数的可控精排结果。"""

    scores = [0.25, 0.86, 0.86]

    def predict(self, pairs: list[tuple[str, str]], *, show_progress_bar: bool) -> list[float]:
        assert not show_progress_bar
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        self.pairs = pairs
        return self.scores


@pytest.fixture
def bge() -> Iterator[tuple[TestClient, StubEmbedding, StubReranker]]:
    embedding = StubEmbedding()
    reranker = StubReranker()
    models = BgeModels(
        embedding_name=EMBEDDING_MODEL,
        embedding_dimension=2,
        rerank_name=RERANK_MODEL,
        embedding=cast(Any, embedding),
        reranker=cast(Any, reranker),
    )
    with TestClient(create_app(lambda: models)) as client:
        yield client, embedding, reranker


def test_reports_loaded_models(bge: tuple[TestClient, StubEmbedding, StubReranker]) -> None:
    client, _, _ = bge
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "embedding_model": EMBEDDING_MODEL,
        "embedding_dimension": 2,
        "rerank_model": RERANK_MODEL,
    }


@pytest.mark.parametrize("value", ["奖学金", ["奖学金", "学籍"]])
def test_embeddings_match_openai_float_contract(
    bge: tuple[TestClient, StubEmbedding, StubReranker],
    value: str | list[str],
) -> None:
    client, embedding, _ = bge
    response = client.post(
        "/v1/embeddings",
        json={"model": EMBEDDING_MODEL, "input": value, "encoding_format": "float"},
    )
    assert response.status_code == 200
    texts = [value] if isinstance(value, str) else value
    assert embedding.calls == [texts]
    tokens = sum(len(text) + 2 for text in texts)
    assert response.json() == {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": embedding.vectors[index]}
            for index in range(len(texts))
        ],
        "model": EMBEDDING_MODEL,
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    }


@pytest.mark.parametrize("top_n, indexes", [(2, [1, 2]), (9, [1, 2, 0])])
def test_rerank_preserves_candidate_indexes_and_caps_top_n(
    bge: tuple[TestClient, StubEmbedding, StubReranker],
    top_n: int,
    indexes: list[int],
) -> None:
    client, _, reranker = bge
    documents = ["甲", "乙", "丙"]
    response = client.post(
        "/v1/rerank",
        json={"model": RERANK_MODEL, "query": "乙", "documents": documents, "top_n": top_n},
    )
    assert response.status_code == 200
    assert reranker.pairs == [("乙", doc) for doc in documents]
    assert response.json() == {
        "results": [
            {"index": index, "relevance_score": reranker.scores[index]}
            for index in indexes
        ],
    }


@pytest.mark.parametrize("value", [[], [" "], ["测试原文", 9], "\n", 42])
def test_embeddings_reject_invalid_input_without_echo(
    bge: tuple[TestClient, StubEmbedding, StubReranker],
    value: object,
) -> None:
    client, embedding, _ = bge
    response = client.post("/v1/embeddings", json={"model": EMBEDDING_MODEL, "input": value})
    assert response.status_code == 422
    assert "测试原文" not in response.text and not embedding.calls


@pytest.mark.parametrize(
    "overrides",
    [{"top_n": 0}, {"top_n": True}, {"documents": []}, {"query": " "}],
)
def test_rerank_validates_input(
    bge: tuple[TestClient, StubEmbedding, StubReranker],
    overrides: dict[str, object],
) -> None:
    client, _, _ = bge
    payload = {"model": RERANK_MODEL, "query": "学籍", "documents": ["甲"], "top_n": 1}
    response = client.post("/v1/rerank", json=payload | overrides)
    assert response.status_code == 422


def test_unknown_models_are_rejected(bge: tuple[TestClient, StubEmbedding, StubReranker]) -> None:
    client, embedding, _ = bge
    response = client.post("/v1/embeddings", json={"model": "missing", "input": "甲"})
    assert response.status_code == 404 and not embedding.calls
    response = client.post(
        "/v1/rerank",
        json={"model": "missing", "query": "甲", "documents": ["乙"], "top_n": 1},
    )
    assert response.status_code == 404


def test_rejects_malformed_model_output(bge: tuple[TestClient, StubEmbedding, StubReranker]) -> None:
    client, embedding, reranker = bge
    embedding.vectors = [[float("nan"), 0.0]]
    response = client.post("/v1/embeddings", json={"model": EMBEDDING_MODEL, "input": "甲"})
    assert response.status_code == 502
    embedding.vectors = [[0.5]]
    response = client.post("/v1/embeddings", json={"model": EMBEDDING_MODEL, "input": "甲"})
    assert response.status_code == 502

    reranker.scores = [float("inf")]
    response = client.post(
        "/v1/rerank",
        json={"model": RERANK_MODEL, "query": "甲", "documents": ["乙"], "top_n": 1},
    )
    assert response.status_code == 502
