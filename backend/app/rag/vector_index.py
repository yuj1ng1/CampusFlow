"""管理 Qdrant 文档向量及其检索前过滤条件。"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ApiException, UnexpectedResponse

from backend.app.core.errors import BusinessError

logger = logging.getLogger(__name__)
Visibility = Literal["public", "admin_only"]
RECALL_LIMIT = 20


@dataclass(frozen=True, slots=True)
class VectorHit:
    """Qdrant 候选标识需回查 MySQL 后才能作为引用返回。"""

    point_id: str
    chunk_id: int
    doc_id: int
    score: float


@contextmanager
def _service_errors() -> Iterator[None]:
    try:
        yield
    except (ApiException, ValidationError, TimeoutError) as exc:
        logger.warning("Qdrant 请求失败 (%s)", type(exc).__name__)
        raise BusinessError(503, "VECTOR_STORE_UNAVAILABLE", "向量索引暂不可用，请稍后重试") from None


class VectorIndex:
    """通过文档 ID 管理向量，按可见范围、就绪集合和模型配置预过滤召回。"""

    def __init__(
        self,
        client: AsyncQdrantClient,
        collection: str,
        embedding_profile: str,
    ) -> None:
        self._client = client
        self._collection = collection
        self._profile = embedding_profile
        self._initializing = asyncio.Lock()

    async def ensure_collection(self, dimension: int) -> None:
        """首批写入时建立余弦索引并核对已有集合维度。"""
        with _service_errors():
            async with self._initializing:
                if not await self._client.collection_exists(self._collection):
                    try:
                        await self._client.create_collection(
                            collection_name=self._collection,
                            vectors_config=models.VectorParams(
                                size=dimension,
                                distance=models.Distance.COSINE,
                            ),
                        )
                    except UnexpectedResponse:
                        # 多进程可同时写首份文档，只有集合确已就绪才继续。
                        if not await self._client.collection_exists(self._collection):
                            raise
                info = await self._client.get_collection(self._collection)
                parameters = info.config.params.vectors
                if not isinstance(parameters, models.VectorParams) or (
                    parameters.size != dimension or parameters.distance != models.Distance.COSINE
                ):
                    raise BusinessError(
                        409,
                        "VECTOR_CONFIG_MISMATCH",
                        "当前向量集合与模型输出维度或距离配置不兼容",
                    )
                for field, schema in (
                    ("doc_id", models.PayloadSchemaType.INTEGER),
                    ("visibility", models.PayloadSchemaType.KEYWORD),
                    ("embedding_profile", models.PayloadSchemaType.KEYWORD),
                ):
                    if field not in info.payload_schema:
                        await self._client.create_payload_index(
                            collection_name=self._collection,
                            field_name=field,
                            field_schema=schema,
                            wait=True,
                        )

    async def upsert(self, points: list[models.PointStruct]) -> None:
        """批量写入并等待 Qdrant 确认生效。"""
        for point in points:
            point.payload = {**(point.payload or {}), "embedding_profile": self._profile}
        with _service_errors():
            await self._client.upsert(collection_name=self._collection, points=points, wait=True)

    async def remove_document(self, doc_id: int) -> None:
        """按文档清除当前集合全部向量，包括失败批次留下的点。"""
        condition = models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))
        with _service_errors():
            try:
                await self._client.delete(
                    collection_name=self._collection,
                    points_selector=models.FilterSelector(filter=models.Filter(must=[condition])),
                    wait=True,
                )
            except UnexpectedResponse as exc:
                if exc.status_code != 404:
                    raise

    async def search(
        self,
        vector: list[float],
        doc_ids: list[int],
        visibilities: tuple[Visibility, ...],
    ) -> list[VectorHit]:
        """在 Qdrant Top-20 召回前限制为有权访问的就绪文档。"""
        if not doc_ids:
            return []
        # 就绪文档由 MySQL 选出。Qdrant 写入中的点和旧模型向量均不可占用召回名额。
        query_filter = models.Filter(
            must=[
                models.FieldCondition(key="doc_id", match=models.MatchAny(any=doc_ids)),
                models.FieldCondition(
                    key="visibility",
                    match=models.MatchAny(any=list(visibilities)),
                ),
                models.FieldCondition(
                    key="embedding_profile",
                    match=models.MatchValue(value=self._profile),
                ),
            ],
        )
        with _service_errors():
            result = await self._client.query_points(
                collection_name=self._collection,
                query=vector,
                query_filter=query_filter,
                limit=RECALL_LIMIT,
                with_payload=["chunk_id", "doc_id"],
            )
        hits = []
        for point in result.points:
            payload = point.payload or {}
            chunk_id = payload.get("chunk_id")
            doc_id = payload.get("doc_id")
            if type(chunk_id) is int and type(doc_id) is int:
                hits.append(VectorHit(str(point.id), chunk_id, doc_id, point.score))
        return hits
