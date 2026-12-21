"""真实 Compose MySQL、Qdrant 和 FastAPI，模型响应由测试夹具生成。"""

import asyncio
import hashlib
import math
import re
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import httpx
import jieba
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import ColumnElement, func, select

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.core.llm_client import ModelClient, RerankHit
from backend.app.db.models import KbChunk, KbDocument, UserRole
from backend.app.main import create_app
from backend.app.rag import retriever as rag_retriever
from backend.app.rag.indexer import DocumentIndexer
from backend.app.rag.retriever import SearchHit
from backend.app.rag.storage import UPLOAD_TYPES
from backend.app.rag.vector_index import VectorIndex, Visibility
from backend.tests.test_mysql import ComposeServices, services as compose_services
from scripts import import_sample_docs

pytestmark = pytest.mark.integration
_KB = "/api/v1/kb"


def _words(text: str) -> Counter[str]:
    return Counter(word for word in jieba.cut_for_search(text.casefold()) if word.isalnum())


def _vector(text: str) -> list[float]:
    vector = [0.0] * 256
    for word, count in _words(text).items():
        bucket = hashlib.sha256(word.encode()).digest()[0]
        vector[bucket] += 1.0 + math.log(count)
    return vector if any(vector) else [1.0] + vector[1:]


@dataclass
class KbWorkspace:
    """通过真实接口生成并跟踪本用例的文档、向量和归档。"""

    client: TestClient
    qdrant: httpx.Client
    collection: str
    upload_root: Path
    admin: dict[str, str]
    student: dict[str, str]
    model_inputs: list[list[str]]
    docs: set[int] = field(default_factory=set)
    sample_archives: list[str] = field(default_factory=list)

    def upload(self, title: str, content: bytes, visibility: Visibility = "public") -> int:
        response = self.client.post(
            _KB + "/upload",
            headers=self.admin,
            files={"file": (title, content)},
            data={"visibility": visibility},
        )
        assert response.status_code == 202
        doc = response.json()
        self.docs.add(doc["id"])
        assert doc["status"] == "pending" and doc["chunk_count"] == 0
        return doc["id"]

    def wait_status(self, doc_id: int, expected: str = "ready") -> dict[str, Any]:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            reply = self.client.get(_KB + "/documents", headers=self.admin)
            assert reply.status_code == 200
            document = next(item for item in reply.json() if item["id"] == doc_id)
            if document["status"] in {"ready", "failed"}:
                assert document["status"] == expected, document["error_message"]
                return document
            time.sleep(0.04)
        pytest.fail(f"文档 {doc_id} 未完成索引")

    async def db_count(self, doc_id: int) -> tuple[int, int]:
        async with self.client.app.state.session_factory() as session:
            documents = await session.scalar(
                select(func.count()).select_from(KbDocument).where(KbDocument.id == doc_id),
            )
            chunks = await session.scalar(
                select(func.count()).select_from(KbChunk).where(KbChunk.doc_id == doc_id),
            )
            return documents or 0, chunks or 0

    async def db_point_ids(self, doc_id: int) -> set[str]:
        async with self.client.app.state.session_factory() as session:
            query = select(KbChunk.vector_point_id).where(KbChunk.doc_id == doc_id)
            return set(await session.scalars(query))

    def points(self, doc_id: int) -> list[dict[str, Any]]:
        response = self.qdrant.post(
            f"/collections/{self.collection}/points/scroll",
            json={
                "filter": {"must": [{"key": "doc_id", "match": {"value": doc_id}}]},
                "limit": 100,
                "with_payload": True,
                "with_vector": False,
            },
        )
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return response.json()["result"]["points"]

    def remove(self, doc_id: int) -> httpx.Response:
        return self.client.delete(f"{_KB}/documents/{doc_id}", headers=self.admin)


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


@pytest.fixture
def kb_compose(
    compose_services: ComposeServices,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[KbWorkspace]:
    collection = "campusflow_stage2_test_" + uuid4().hex
    cfg = compose_services.settings
    settings = Settings(
        _env_file=None,
        mysql_dsn=cfg.mysql_dsn,
        jwt_secret_key=cfg.jwt_secret_key,
        qdrant_url=compose_services.qdrant_url,
        llm_provider="cloud",
        embedding_api_key="fixture-only-never-sent",
        kb_qdrant_collection=collection,
        kb_upload_dir=tmp_path,
    )
    sent_passages: list[list[str]] = []

    async def embed(_client: ModelClient, texts: list[str]) -> list[list[float]]:
        return [_vector(text) for text in texts]

    async def rerank(_client: ModelClient, query: str, texts: list[str], top_n: int) -> list[RerankHit]:
        assert 1 <= top_n <= 5 and len(texts) <= 15
        sent_passages.append(texts)
        query_terms = set(_words(query))
        scores = [len(query_terms.intersection(_words(text))) for text in texts]
        order = sorted(range(len(scores)), key=lambda index: (-scores[index], index))
        return [RerankHit(index=index, relevance_score=scores[index]) for index in order[:top_n]]

    async def no_existing_jobs(_indexer: DocumentIndexer) -> list[int]:
        # 当前用例使用临时归档目录，只处理自身触发的任务。
        return []

    monkeypatch.setattr(ModelClient, "embed", embed)
    monkeypatch.setattr(ModelClient, "rerank", rerank)
    monkeypatch.setattr(DocumentIndexer, "_pending_ids", no_existing_jobs)
    with (
        httpx.Client(base_url=compose_services.qdrant_url, trust_env=False, timeout=5) as qdrant,
        TestClient(create_app(settings)) as client,
    ):
        kb = KbWorkspace(
            client=client,
            qdrant=qdrant,
            collection=collection,
            upload_root=tmp_path,
            admin=_login(client, "admin_demo", cfg.demo_admin_password.get_secret_value()),
            student=_login(client, "student_demo", cfg.demo_student_password.get_secret_value()),
            model_inputs=sent_passages,
        )
        ready_documents = rag_retriever._ready_documents

        def fixture_ready_documents(role: UserRole) -> ColumnElement[bool]:
            # BM25 与临时向量集合使用同一批语料，排除演示库已有样本对排名的影响。
            return ready_documents(role) & KbDocument.id.in_(kb.docs)

        monkeypatch.setattr(rag_retriever, "_ready_documents", fixture_ready_documents)
        assert client.portal is not None
        try:
            yield kb
        finally:
            if kb.sample_archives:
                async def sample_ids() -> list[int]:
                    async with client.app.state.session_factory() as session:
                        query = select(KbDocument.id).where(
                            KbDocument.source_uri.in_(kb.sample_archives),
                        )
                        return list(await session.scalars(query))

                kb.docs.update(client.portal.call(sample_ids))

            for doc_id in kb.docs:
                deadline = time.monotonic() + 10
                while (reply := kb.remove(doc_id)).status_code == 409 and time.monotonic() < deadline:
                    time.sleep(0.04)
                assert reply.status_code in {204, 404}
                assert client.portal.call(kb.db_count, doc_id) == (0, 0)
                assert kb.points(doc_id) == []
            deleted = qdrant.delete(f"/collections/{collection}")
            assert deleted.is_success or deleted.status_code == 404
            assert not list(tmp_path.iterdir())


def test_kb_real_write_preview_retrieve_reindex_and_delete(kb_compose: KbWorkspace) -> None:
    kb = kb_compose
    title = f"补考流程-{uuid4().hex}.md"
    body = "# 临时补考公告\n**第一条** 2026年教学补考报名依本通知。\n"
    doc_id = kb.upload(title, body.encode())
    ready = kb.wait_status(doc_id)
    assert ready["error_message"] is None and ready["visibility"] == "public"
    page_url = f"{_KB}/documents/{doc_id}/chunks"
    chunks = kb.client.get(page_url, headers=kb.student).json()
    assert len(chunks) == ready["chunk_count"]
    assert [chunk["chunk_index"] for chunk in chunks] == list(range(len(chunks)))
    assert any("教学补考报名" in chunk["content"] for chunk in chunks)
    assert kb.client.get(page_url).status_code == 401
    assert kb.client.portal is not None
    assert kb.client.portal.call(kb.db_count, doc_id) == (1, len(chunks))

    payloads = [point["payload"] for point in kb.points(doc_id)]
    assert {payload["chunk_id"] for payload in payloads} == {chunk["chunk_id"] for chunk in chunks}
    for payload in payloads:
        assert {"category", "doc_kind", "effective_year", "is_historical", "award_scope"} <= payload.keys()
        assert payload["doc_id"] == doc_id and payload["doc_title"] == title
        assert payload["visibility"] == "public" and payload["block_type"] == "text"
        assert payload["page_no"] is None and "section_title" in payload

    rag = kb.client.app.state.rag
    search = kb.client.portal.call(rag.retriever.search, "补考报名", "student")
    assert any(result.doc_id == doc_id and "报名" in result.snippet for result in search)
    assert {chunk["chunk_id"] for chunk in chunks}.intersection(
        kb.client.portal.call(rag.sparse.search, "补考报名", "student"),
    )
    original_points = kb.client.portal.call(kb.db_point_ids, doc_id)
    reindexed = kb.client.post(f"{_KB}/documents/{doc_id}/reindex", headers=kb.admin)
    assert reindexed.status_code == 202 and reindexed.json()["status"] == "pending"
    assert kb.wait_status(doc_id)["chunk_count"] == len(chunks)
    assert kb.client.portal.call(kb.db_point_ids, doc_id) == original_points
    rebuilt = kb.client.get(page_url, headers=kb.student).json()
    assert {chunk["chunk_id"] for chunk in chunks}.isdisjoint(chunk["chunk_id"] for chunk in rebuilt)
    assert len(kb.points(doc_id)) == len(rebuilt)

    assert kb.remove(doc_id).status_code == 204
    assert kb.client.portal.call(kb.db_count, doc_id) == (0, 0)
    assert kb.points(doc_id) == []
    assert kb.client.get(page_url, headers=kb.student).status_code == 404
    assert {chunk["chunk_id"] for chunk in rebuilt}.isdisjoint(
        kb.client.portal.call(rag.sparse.search, "补考报名", "student"),
    )
    assert not list(kb.upload_root.iterdir())


def test_heading_expands_to_authorized_table_and_keeps_original_citation(kb_compose: KbWorkspace) -> None:
    kb = kb_compose
    text = (
        "# 实践活动\n交流项目安排\n\n"
        "| 活动名称 | 地点 |\n| --- | --- |\n"
        "| 手工制作 | 小剧场 |\n| 星空摄影实践 | 天文台 |"
    )
    doc_id = kb.upload("实践活动安排.md", text.encode())
    private = kb.upload("内部安排.md", text.replace("天文台", "内部机房").encode(), "admin_only")
    kb.wait_status(doc_id)
    kb.wait_status(private)
    page = f"{_KB}/documents/{doc_id}/chunks"
    chunks = kb.client.get(page, headers=kb.student).json()
    heading, table = (chunk["chunk_id"] for chunk in chunks)
    query = "交流项目安排 星空摄影实践"
    retriever = kb.client.app.state.rag.retriever

    async def verify() -> None:
        # 仅标题入围，正文须由检索器按相邻索引重新授权后发现。
        candidates = await retriever._load_chunks([heading], "student")
        passages = await retriever._rerank_candidates(query, "student", [heading], candidates)
        assert list(passages) == [heading, table]
        view = passages[table]
        assert view.matched_row and view.doc_id == doc_id
        assert view.text.index("天文台") < view.text.index("小剧场")
        assert "内部机房" not in view.text
        hits = await retriever.search(query, "student")
        original = next(hit for hit in hits if hit.chunk_id == table)
        assert original.content == chunks[1]["content"]
        assert original.content.index("天文台") > original.content.index("小剧场")

    assert kb.client.portal is not None
    kb.client.portal.call(verify)


def test_private_document_is_prefiltered_in_both_routes_and_hidden_by_api(
    kb_compose: KbWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kb = kb_compose
    keyword = "internal" + uuid4().hex
    private = kb.upload("内部测试细则.md", f"# {keyword}\n内部内容 {keyword}".encode(), "admin_only")
    public = kb.upload("公开测试细则.md", "公开规则适用本学年".encode())
    kb.wait_status(private)
    kb.wait_status(public)
    response = kb.client.get(_KB + "/documents", headers=kb.student)
    assert response.status_code == 200
    visible = {item["id"] for item in response.json()}
    assert public in visible and private not in visible
    assert kb.client.get(f"{_KB}/documents/{private}/chunks", headers=kb.student).status_code == 404
    assert kb.client.get(f"{_KB}/documents/{private}/chunks", headers=kb.admin).status_code == 200

    seen_filters = []
    original = AsyncQdrantClient.query_points

    async def query_points(self: AsyncQdrantClient, *args: Any, **kwargs: Any) -> models.QueryResponse:
        seen_filters.append(kwargs["query_filter"].model_dump(exclude_none=True))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncQdrantClient, "query_points", query_points)
    assert kb.client.portal is not None
    rag = kb.client.app.state.rag
    assert kb.client.portal.call(rag.sparse.search, keyword, "student") == []
    assert kb.client.portal.call(rag.sparse.search, keyword, "teacher_admin")
    for strategy in ("hybrid_rerank", "naive_vector"):
        hits = kb.client.portal.call(rag.retriever.search, keyword, "student", 5, strategy)
        assert all(hit.visibility == "public" and hit.doc_id != private for hit in hits)
    assert all(keyword not in text for sent in kb.model_inputs for text in sent)
    for filters in seen_filters:
        by_key = {term["key"]: term["match"] for term in filters["must"]}
        assert by_key["visibility"] == {"any": ["public"]}
        assert private not in by_key["doc_id"]["any"]
    results = kb.client.portal.call(rag.retriever.search, keyword, "teacher_admin")
    assert any(hit.doc_id == private and hit.visibility == "admin_only" for hit in results)


def test_index_and_delete_fail_closed_and_can_be_retried(
    kb_compose: KbWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kb = kb_compose
    title = f"批处理-{uuid4().hex}.md"
    text = "\n\n".join(f"## 条款 {index}\n单独的索引文字" for index in range(40))
    original = VectorIndex.upsert
    assert kb.client.portal is not None
    resume = kb.client.portal.call(asyncio.Event)
    written = Event()

    async def write_then_fail(self: VectorIndex, points: list[models.PointStruct]) -> None:
        await original(self, points)
        written.set()
        await resume.wait()
        raise BusinessError(503, "VECTOR_TEST_ERROR", "向量写入遇到临时故障")

    with monkeypatch.context() as patch:
        patch.setattr(VectorIndex, "upsert", write_then_fail)
        doc_id = kb.upload(title, text.encode())
        chunks_url = f"{_KB}/documents/{doc_id}/chunks"
        try:
            assert written.wait(12)
            assert len(kb.points(doc_id)) == 32
            assert kb.client.get(chunks_url, headers=kb.student).json() == []
            assert kb.remove(doc_id).status_code == 409
            reindex = kb.client.post(f"{_KB}/documents/{doc_id}/reindex", headers=kb.admin)
            assert reindex.status_code == 409
        finally:
            kb.client.portal.call(resume.set)
        failed = kb.wait_status(doc_id, "failed")
    assert failed["chunk_count"] == 0 and "临时故障" in failed["error_message"]
    assert kb.client.portal.call(kb.db_count, doc_id) == (1, 0)
    assert kb.points(doc_id) == []

    assert kb.client.post(f"{_KB}/documents/{doc_id}/reindex", headers=kb.admin).status_code == 202
    assert kb.wait_status(doc_id)["chunk_count"] == 40
    assert len(kb.points(doc_id)) == 40

    async def cannot_remove(_self: VectorIndex, _id: int) -> None:
        raise BusinessError(503, "VECTOR_STORE_UNAVAILABLE", "向量索引暂不可用")

    with monkeypatch.context() as patch:
        patch.setattr(VectorIndex, "remove_document", cannot_remove)
        assert kb.remove(doc_id).status_code == 503
    assert len(kb.points(doc_id)) == 40
    failed = kb.wait_status(doc_id, "failed")
    assert "重试删除" in failed["error_message"]
    assert kb.client.get(f"{_KB}/documents/{doc_id}/chunks", headers=kb.student).json() == []
    rag = kb.client.app.state.rag
    results = kb.client.portal.call(rag.retriever.search, "单独的索引文字", "student")
    assert not any(hit.doc_id == doc_id for hit in results)
    assert kb.remove(doc_id).status_code == 204
    assert kb.points(doc_id) == []


def test_web_import_archives_extracts_and_reindexes_original_snapshot(
    kb_compose: KbWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kb = kb_compose
    original = httpx.AsyncClient.send
    requests = []
    text = "本学期补考名单已发布。" + "正文信息" * 1200

    async def send(self: httpx.AsyncClient, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        if "sni_hostname" not in request.extensions:
            return await original(self, request, **kwargs)
        requests.append(request.url)
        html = f"<article><h1>教务通知</h1><script>无关脚本</script><p>{text}</p></article>"
        return httpx.Response(200, request=request, headers={"Content-Type": "text/html"}, text=html)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    reply = kb.client.post(
        _KB + "/import-url",
        headers=kb.admin,
        json={"url": "https://1.1.1.1/fictional-campus-notice"},
    )
    assert reply.status_code == 202
    doc_id = reply.json()["id"]
    kb.docs.add(doc_id)
    ready = kb.wait_status(doc_id)
    assert ready["source_type"] == "web_url" and ready["title"] == "教务通知"
    archive = kb.upload_root / f"web-{doc_id}.txt"
    value = archive.read_text(encoding="utf-8")
    assert "本学期补考名单已发布" in value and "无关脚本" not in value
    assert len(value) == 4000
    assert kb.client.post(f"{_KB}/documents/{doc_id}/reindex", headers=kb.admin).status_code == 202
    assert kb.wait_status(doc_id)["chunk_count"] == ready["chunk_count"]
    assert len(requests) == 1
    assert kb.remove(doc_id).status_code == 204 and not archive.exists()


def test_all_samples_import_idempotently_and_answer_retrieval_evidence(
    kb_compose: KbWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kb = kb_compose
    salt = uuid4().hex

    def archive_name(path: Path) -> str:
        assert path.suffix in UPLOAD_TYPES
        digest = hashlib.sha256((salt + path.name).encode()).hexdigest()
        return f"sample-{digest}{path.suffix}"

    monkeypatch.setattr(import_sample_docs, "_sample_archive_name", archive_name)
    kb.sample_archives.extend(
        archive_name(Path(name)) for name in import_sample_docs.SAMPLE_VISIBILITIES
    )
    app = kb.client.app
    assert kb.client.portal is not None
    first = kb.client.portal.call(
        import_sample_docs.import_samples,
        app.state.mysql_engine,
        app.state.session_factory,
        app.state.rag,
    )
    second = kb.client.portal.call(
        import_sample_docs.import_samples,
        app.state.mysql_engine,
        app.state.session_factory,
        app.state.rag,
    )
    assert first == second and len(first) == 8
    assert sum(count for _, _, count in first) == 88
    kb.docs.update(doc_id for _, doc_id, _ in first)
    student_ids = {item["id"] for item in kb.client.get(_KB + "/documents", headers=kb.student).json()}
    assert len(kb.docs.intersection(student_ids)) == 6
    for _, doc_id, count in first:
        assert len(kb.points(doc_id)) == count

    def retrieve(query: str) -> list[SearchHit]:
        return kb.client.portal.call(app.state.rag.retriever.search, query, "student")

    thresholds = retrieve("计算机专业评一等奖学金综测排名前百分比和创新学分要求是什么")
    assert any(
        hit.doc_title == "本科生奖学金评定办法.pdf"
        and hit.block_type == "table"
        and hit.page_no == 3
        and re.search(r"\|\s*计算机科学与技术\s*\|\s*≥3.60\s*\|\s*≤10.00%\s*\|\s*≥2.0", hit.content)
        for hit in thresholds
    )
    awards = retrieve("省级一等奖加几分")
    assert any(
        hit.doc_title == "学科竞赛综测加分与创新学分认定细则.pdf"
        and hit.block_type == "table"
        and hit.page_no == 1
        and re.search(r"\|\s*省级\s*\|\s*一等奖\s*\|\s*6.0\s*\|\s*2.0", hit.content)
        for hit in awards
    )
    makeup = retrieve("大三必修课挂科补考通过能否评校级优秀学生奖学金")
    assert any(
        hit.doc_title == "附件二_校级优秀学生奖学金课程成绩认定细则.docx"
        and hit.page_no is None
        and "第五条" in hit.content
        and "即使补考通过，也不符合" in hit.content
        for hit in makeup
    )
    assert any(
        "第六条 各档共同条件" in passage and "第四条至第六条执行" in passage
        for passage in kb.model_inputs[-1]
    )
    main_clause = retrieve("本科生奖学金评定办法 第六条 共同条件 补考 附件二")
    assert any(
        hit.doc_title == "本科生奖学金评定办法.pdf"
        and hit.page_no == 2
        and "第四条至第六条执行" in hit.content
        and "附件二" in hit.content
        for hit in main_clause
    )
