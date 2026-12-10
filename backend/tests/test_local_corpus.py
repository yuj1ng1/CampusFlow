"""验证全量选档、公开索引和两种归档清理的隔离。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.core.errors import BusinessError
from backend.app.rag.storage import DocumentStorage
from scripts import import_local_corpus as cli
from scripts.import_sample_docs import SAMPLE_VISIBILITIES, _sample_archive_name


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    path = tmp_path / "selected"
    path.mkdir()
    for number in range(2, 42):
        if number in (26, 34):
            continue
        extension = ".docx" if number in (2, 36) else ".pdf"
        (path / f"{number:02}_原件{extension}").touch()
    (path / "26_申请缓考审批表.doc").touch()
    (path / "34_计算机学院学生素质综合测评加分细则（群文件扫描件）.pdf").touch()
    return path


def test_curated_profiles_keep_original_archive_names(source_dir: Path) -> None:
    public, _ = cli.selected_sources(source_dir, profile="public")
    full, _ = cli.selected_sources(source_dir, profile="full-local")
    assert [path.name[:2] for path, _ in public] == [
        "02", "03", "04", "05", "07", "09", "22", "23", "29", "30", "35", "36",
    ]
    assert full[:12] == public
    assert [name for _, name in full[12:]] == [f"local-corpus-{number}.pdf" for number in (32, 33, 39, 40)]


def test_curated_profile_requires_unique_source_before_import(source_dir: Path) -> None:
    (source_dir / "09_重复文件.pdf").touch()
    with pytest.raises(BusinessError, match="编号 09"):
        cli.selected_sources(source_dir, profile="public")


def test_all_prefers_companions_and_reports_excluded_files(source_dir: Path, tmp_path: Path) -> None:
    for number in (12, 25):
        (source_dir / f"{number}_原件结构化版.md").touch()
    (source_dir / "26_申请缓考审批表.docx").touch()
    (source_dir / "另一个文件.MD").touch()
    nested = source_dir / "附件"
    nested.mkdir()
    (nested / "另一个文件.MD").touch()

    sources, skipped = cli.selected_sources(source_dir, profile="all")
    selected = {path.relative_to(source_dir).as_posix(): archive for path, archive in sources}
    reasons = dict(skipped)

    assert len(sources) == 40
    assert len(set(selected.values())) == len(sources)
    assert len(reasons) == 5
    for number in (12, 25):
        assert f"{number}_原件结构化版.md" in selected
        assert f"已由 {number}_原件结构化版.md 替代" == reasons[f"{number}_原件.pdf"]
    assert "学生空白填写表单" in reasons["26_申请缓考审批表.doc"]
    assert "学生空白填写表单" in reasons["26_申请缓考审批表.docx"]
    assert "无可提取文本层" in reasons["34_计算机学院学生素质综合测评加分细则（群文件扫描件）.pdf"]
    assert selected["32_原件.pdf"] == "local-corpus-32.pdf"
    assert DocumentStorage(tmp_path, 1024).path(selected["12_原件结构化版.md"]).suffix == ".md"
    assert cli.selected_sources(source_dir, profile="all") == (sources, skipped)


def test_all_import_uses_cloud_config_and_indexes_only_public_documents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_dir = tmp_path / "sources"
    source_dir.mkdir()
    pdf = source_dir / "32_原件.pdf"
    pdf.write_bytes(b"%PDF- fixture")
    (source_dir / "12_校历结构化版.md").write_text("校历", encoding="utf-8")
    (source_dir / "26_申请缓考审批表.doc").touch()
    storage = DocumentStorage(tmp_path / "uploads", 1024)
    existing = SimpleNamespace(
        id=32, title="原件.pdf", source_type="pdf", source_uri="local-corpus-32.pdf",
        status="ready", visibility="admin_only", chunk_count=2,
    )
    with pdf.open("rb") as stream:
        storage.store_file(existing.source_uri, stream, "pdf")
    documents = {existing.id: existing}
    config = SimpleNamespace(
        mysql_dsn=SimpleNamespace(get_secret_value=lambda: "fixture"),
        llm_provider="cloud",
        llm_base_url=SimpleNamespace(host="api.example.com"),
    )

    class Session:
        async def scalar(self, statement):
            return 1

        async def scalars(self, statement):
            uri = statement.compile().params["source_uri_1"]
            document = next((row for row in documents.values() if row.source_uri == uri), None)
            return SimpleNamespace(one_or_none=lambda: document)

        async def get(self, _model, doc_id):
            return documents[doc_id]

    @asynccontextmanager
    async def sessions():
        yield Session()

    @asynccontextmanager
    async def lock(_engine, resource, *, timeout):
        assert resource == "local-corpus"
        yield

    async def register(document, archive):
        document.id = 12
        document.status = "pending"
        archive(document.id)
        documents[document.id] = document
        return document

    async def prepare_reindex(doc_id, *, visibility):
        assert doc_id == 32 and visibility == "public"
        existing.visibility = visibility
        existing.status = "pending"
        return existing

    async def index_document(doc_id):
        document = documents[doc_id]
        assert document.visibility == "public"
        document.status = "ready"
        document.chunk_count = 2

    indexer = SimpleNamespace(index_document=AsyncMock(side_effect=index_document), prepare_reindex=prepare_reindex)

    @asynccontextmanager
    async def services(settings, _engine, _sessions):
        assert settings is config
        yield SimpleNamespace(
            model=SimpleNamespace(require_embedding_configuration=lambda: None),
            storage=storage,
            documents=SimpleNamespace(register=register),
            indexer=indexer,
        )

    monkeypatch.setattr(cli, "Settings", lambda: config)
    monkeypatch.setattr(cli, "build_engine", lambda _dsn: SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(cli, "async_sessionmaker", lambda *_args, **_kwargs: sessions)
    monkeypatch.setattr(cli, "open_rag_services", services)
    monkeypatch.setattr(cli, "index_lock", lock)
    monkeypatch.setattr("sys.argv", ["import_local_corpus", "--profile", "all", "--source-dir", str(source_dir)])

    assert cli.main() == cli.main() == 0
    assert set(documents) == {12, 32}
    assert all(row.status == "ready" and row.visibility == "public" for row in documents.values())
    assert indexer.index_document.await_count == 2
    output = capsys.readouterr().out
    assert "[1/2] 已就绪" in output and "[2/2] 已就绪" in output
    assert "26_申请缓考审批表.doc · 学生空白填写表单" in output


@pytest.mark.parametrize("samples", [False, True])
def test_clean_targets_only_the_requested_archive_namespace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    samples: bool,
) -> None:
    sample_name = _sample_archive_name(Path(next(iter(SAMPLE_VISIBILITIES))))
    local_name = "local-corpus-09.pdf"
    local_markdown = "local-corpus-" + "a" * 64 + ".md"
    local_orphan = "local-corpus-" + "b" * 64 + ".docx"
    preserved = {"sample-" + "c" * 64 + ".pdf", "local-corpus-99.pdf", "student-data.json"}
    all_names = preserved | {sample_name, local_name, local_markdown, local_orphan}
    for name in all_names:
        (tmp_path / name).write_bytes(b"fixture")
    queries = []

    @asynccontextmanager
    async def lock(_engine, resource, *, timeout):
        assert resource == ("sample-import" if samples else "local-corpus") and timeout > 0
        yield

    class Session:
        @staticmethod
        async def execute(statement):
            rows = [(71, sample_name, "pdf")] if samples else [(72, local_name, "pdf"), (73, local_markdown, "markdown")]
            queries.append(str(statement.compile(compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(all=lambda: rows)

    @asynccontextmanager
    async def sessions():
        yield Session()

    rag = SimpleNamespace(
        storage=DocumentStorage(tmp_path, 1024),
        indexer=SimpleNamespace(delete_document=AsyncMock()),
    )
    monkeypatch.setattr(cli, "index_lock", lock)

    assert asyncio.run(cli.clean_corpus(None, sessions, rag, samples=samples)) == (1 if samples else 2)
    if samples:
        rag.indexer.delete_document.assert_awaited_once_with(71)
        assert {path.name for path in tmp_path.iterdir()} == all_names - {sample_name}
        assert "kb_documents.source_uri IN" in queries[0] and sample_name in queries[0]
    else:
        assert [call.args[0] for call in rag.indexer.delete_document.await_args_list] == [72, 73]
        assert {path.name for path in tmp_path.iterdir()} == preserved | {sample_name}
        assert "kb_documents.source_uri LIKE" in queries[0] and sample_name not in queries[0]
