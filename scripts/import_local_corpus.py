"""按精选编号导入本机教务资料，并精确清理本脚本拥有的索引。"""

import argparse
import asyncio
import filecmp
import sys
from pathlib import Path

from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.concurrency import run_in_threadpool

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.models import KbDocument, SysUser
from backend.app.db.session import build_engine
from backend.app.rag.indexer import index_lock
from backend.app.rag.parser import SourceType
from backend.app.rag.services import RagServices, open_rag_services
from backend.app.rag.storage import DocumentStorage, upload_format
from backend.app.rag.vector_index import Visibility

_PUBLIC_IDS = ("02", "03", "04", "05", "07", "09", "22", "23", "29", "30", "35", "36")
_PRIVATE_IDS = ("32", "33", "39", "40")
# 只从白名单取文件。整本/汇编 31、28，扫描件 34，旧 Word 26，图表 12、25，空通知 08 和历史整理 37 都跳过。
_ARCHIVES = {
    number: f"local-corpus-{number}{'.docx' if number in {'02', '36'} else '.pdf'}"
    for number in (*_PUBLIC_IDS, *_PRIVATE_IDS)
}
_VISIBILITIES: dict[bool, Visibility] = {False: "public", True: "admin_only"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "host.docker.internal"}


def selected_sources(source_dir: Path, *, private: bool) -> list[tuple[Path, str, Visibility]]:
    """在写库前找齐清单原件，并拦截缺失、重名编号和跨目录链接。"""
    if not source_dir.is_dir():
        raise BusinessError(422, "LOCAL_CORPUS_DIRECTORY", "请提供精选校规原件所在的本地目录")
    root = source_dir.resolve()
    numbers = (*_PUBLIC_IDS, *_PRIVATE_IDS) if private else _PUBLIC_IDS
    sources = []
    for number in numbers:
        archive = _ARCHIVES[number]
        candidates = sorted(root.glob(f"{number}_*{Path(archive).suffix}"))
        if len(candidates) != 1 or not candidates[0].is_file():
            raise BusinessError(422, "LOCAL_CORPUS_SOURCE", f"编号 {number} 须对应一份指定格式的原件")
        path = candidates[0]
        if path.is_symlink() or path.resolve().parent != root:
            raise BusinessError(422, "LOCAL_CORPUS_SOURCE", f"编号 {number} 必须是目录中的本地原件")
        sources.append((path, archive, _VISIBILITIES[number in _PRIVATE_IDS]))
    return sources


def require_local_models(settings: Settings) -> None:
    """私用资料只允许使用本机聊天、向量和精排服务。"""
    if settings.llm_provider == "ollama":
        endpoints = (settings.ollama_base_url, settings.ollama_rerank_base_url)
    else:
        endpoints = (
            settings.llm_base_url,
            settings.embedding_base_url,
            settings.rerank_base_url or settings.embedding_base_url,
        )
    if any(endpoint is None or endpoint.host not in _LOCAL_HOSTS for endpoint in endpoints):
        raise BusinessError(422, "LOCAL_CORPUS_MODEL", "私用语料要求聊天、向量和精排地址均指向本机")


def _archive(storage: DocumentStorage, path: Path, archive: str, source_type: SourceType) -> None:
    target = storage.path(archive)
    if target.exists():
        if not filecmp.cmp(path, target, shallow=False):
            raise BusinessError(409, "LOCAL_CORPUS_ARCHIVE", f"{path.name} 已归档的原件有差异，请先清理再导入")
        return
    with path.open("rb") as source:
        storage.store_file(archive, source, source_type)


async def import_local_corpus(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    rag: RagServices,
    sources: list[tuple[Path, str, Visibility]],
) -> list[tuple[str, int, int]]:
    """串行归档并索引所选资料，已就绪且原件相同的条目直接复用。"""
    rag.model.require_embedding_configuration()
    imported = []
    async with index_lock(engine, "local-corpus", timeout=5):
        async with sessions() as session:
            uploader = await session.scalar(
                select(SysUser.id).where(SysUser.username == "admin_demo", SysUser.role == "teacher_admin"),
            )
        if uploader is None:
            raise BusinessError(409, "LOCAL_CORPUS_ADMIN", "请先初始化演示管理员")

        for path, archive, visibility in sources:
            title = path.name.partition("_")[2]
            _, source_type = upload_format(title)
            async with sessions() as session:
                query = select(KbDocument).where(KbDocument.source_uri == archive)
                document = (await session.scalars(query)).one_or_none()
            if document is None:
                def archive_source(
                    _doc_id: int,
                    path: Path = path,
                    archive: str = archive,
                    source_type: SourceType = source_type,
                ) -> None:
                    _archive(rag.storage, path, archive, source_type)

                document = await rag.documents.register(
                    KbDocument(
                        title=title,
                        source_type=source_type,
                        source_uri=archive,
                        visibility=visibility,
                        uploaded_by=uploader,
                    ),
                    archive_source,
                )
            else:
                if (document.source_uri, document.title, document.visibility, document.source_type) != (
                    archive, title, visibility, source_type,
                ):
                    raise BusinessError(409, "LOCAL_CORPUS_METADATA", f"{path.name} 的归档元数据有差异")
                await run_in_threadpool(_archive, rag.storage, path, archive, source_type)
                if document.status == "failed":
                    document = await rag.indexer.prepare_reindex(document.id)

            if document.status != "ready":
                await rag.indexer.index_document(document.id)
            async with sessions() as session:
                fresh = await session.get(KbDocument, document.id)
            if fresh is None or fresh.status != "ready":
                detail = fresh.error_message if fresh else None
                raise BusinessError(503, "LOCAL_CORPUS_INDEX", f"{path.name} 建索引失败。{detail or '请重试'}")
            imported.append((title, fresh.id, fresh.chunk_count))
    return imported


async def clean_local_corpus(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    rag: RagServices,
) -> int:
    """只删除精选归档名对应的数据库行、向量和脚本遗留归档。"""
    allowed = set(_ARCHIVES.values())
    async with index_lock(engine, "local-corpus", timeout=5):
        async with sessions() as session:
            records = (await session.execute(
                select(KbDocument.id, KbDocument.source_uri, KbDocument.source_type)
                .where(KbDocument.source_uri.in_(allowed))
                .order_by(KbDocument.id),
            )).all()
        # MySQL 的默认排序规则可能忽略大小写，实际删除前再逐字匹配受控归档名。
        if any(uri not in allowed or source == "web_url" for _, uri, source in records):
            raise BusinessError(409, "LOCAL_CORPUS_METADATA", "归档命名冲突，请核对精选语料记录")
        for doc_id, _, _ in records:
            await rag.indexer.delete_document(doc_id)
        for name in sorted(allowed):
            archived = rag.storage.path(name)
            await asyncio.to_thread(archived.unlink, missing_ok=True)
    return len(records)


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    private = args.profile == "full-local"
    sources = []
    if not args.clean:
        sources = selected_sources(args.source_dir, private=private)
        if private:
            print("内部资料与群文件仅限本机私用，不得提交到公开 Git。", file=sys.stderr)
            require_local_models(settings)

    engine = build_engine(settings.mysql_dsn.get_secret_value())
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with open_rag_services(settings, engine, sessions) as rag:
            if args.clean:
                count = await clean_local_corpus(engine, sessions, rag)
                print(f"已清理 {count} 份精选校规及对应索引")
            else:
                for title, doc_id, count in await import_local_corpus(engine, sessions, rag, sources):
                    print(f"已就绪 {doc_id} · {title} · {count} 个切块")
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    """解析导入和清理参数，失败时返回可读错误和非零退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--profile", choices=("public", "full-local"), help="按指定精选清单导入")
    operation.add_argument("--clean", action="store_true", help="清理由本脚本归档的精选语料")
    parser.add_argument("--source-dir", type=Path, help="本机原件目录")
    args = parser.parse_args()
    if args.profile and args.source_dir is None:
        parser.error("导入须指定 --source-dir")
    try:
        return asyncio.run(_run(Settings(), args))
    except (ValidationError, SettingsError):
        print("导入配置无效，请检查本机配置。", file=sys.stderr)
    except BusinessError as exc:
        print(exc.detail, file=sys.stderr)
    except (SQLAlchemyError, OSError):
        print("数据库或归档目录暂不可用。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
