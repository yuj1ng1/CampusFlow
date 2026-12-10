"""验证精选清单、私用模型限制和归档清理隔离。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import literal

from backend.app.core.errors import BusinessError
from backend.app.rag.storage import DocumentStorage
from scripts import import_local_corpus as cli


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    path = tmp_path / "selected"
    path.mkdir()
    for number in range(2, 42):
        extension = ".docx" if number in (2, 36) else ".pdf"
        (path / f"{number:02}_原件{extension}").touch()
    return path


def test_profiles_select_only_manifest_and_set_private_visibility(source_dir: Path) -> None:
    public = cli.selected_sources(source_dir, private=False)
    full = cli.selected_sources(source_dir, private=True)
    assert [path.name[:2] for path, _, _ in public] == [
        "02", "03", "04", "05", "07", "09", "22", "23", "29", "30", "35", "36",
    ]
    assert all(visibility == "public" for _, _, visibility in public)
    assert full[:12] == public
    assert [(name, visibility) for _, name, visibility in full[12:]] == [
        (f"local-corpus-{number}.pdf", "admin_only") for number in (32, 33, 39, 40)
    ]


def test_profile_requires_unique_source_before_import(source_dir: Path) -> None:
    (source_dir / "09_重复文件.pdf").touch()
    with pytest.raises(BusinessError, match="编号 09"):
        cli.selected_sources(source_dir, private=False)


def test_private_profiles_require_local_chat_embedding_and_rerank() -> None:
    local = SimpleNamespace(host="host.docker.internal")
    config = SimpleNamespace(
        llm_provider="cloud",
        llm_base_url=local,
        embedding_base_url=local,
        rerank_base_url=None,
    )
    cli.require_local_models(config)
    config.rerank_base_url = SimpleNamespace(host="external.example")
    with pytest.raises(BusinessError, match="聊天、向量和精排地址均指向本机"):
        cli.require_local_models(config)


def test_clean_targets_exact_script_records_and_archives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    safe_names = ["sample-" + "a" * 64 + ".pdf", "local-corpus-99.pdf", "local-corpus-09.docx", "student-data.json"]
    for name in [*safe_names, "local-corpus-09.pdf", "local-corpus-32.pdf"]:
        (tmp_path / name).write_bytes(b"fixture")
    queries = []

    @asynccontextmanager
    async def lock(_engine, resource: str, *, timeout: int):
        assert resource == "local-corpus" and timeout > 0
        yield

    class Session:
        @staticmethod
        async def execute(statement):
            rows = [(72, "local-corpus-09.pdf", "pdf")]
            compiled = statement.compile(compile_kwargs={"literal_binds": True})
            queries.append(str(compiled))
            return SimpleNamespace(all=lambda: rows)

    @asynccontextmanager
    async def sessions():
        yield Session()

    rag = SimpleNamespace(
        storage=DocumentStorage(tmp_path, 1024),
        indexer=SimpleNamespace(delete_document=AsyncMock()),
    )
    monkeypatch.setattr(cli, "index_lock", lock)
    assert asyncio.run(cli.clean_local_corpus(None, sessions, rag)) == 1
    rag.indexer.delete_document.assert_awaited_once_with(72)
    assert {path.name for path in tmp_path.iterdir()} == set(safe_names)
    assert "kb_documents.source_uri IN" in queries[0]
    assert all(str(literal(name).compile(compile_kwargs={"literal_binds": True})) not in queries[0] for name in safe_names)
