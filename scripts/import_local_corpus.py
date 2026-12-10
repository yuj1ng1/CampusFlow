"""导入本地教务资料，并按归档来源清理真实校规或仿真样本。"""

import argparse
import asyncio
import filecmp
import hashlib
import sys
from collections import Counter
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
from backend.app.rag.storage import (
    LOCAL_CORPUS_HASH_ARCHIVE,
    UPLOAD_TYPES,
    DocumentStorage,
    upload_format,
)
from scripts.import_sample_docs import SAMPLE_VISIBILITIES, _sample_archive_name

_PUBLIC_IDS = ("02", "03", "04", "05", "07", "09", "22", "23", "29", "30", "35", "36")
_EXTENDED_IDS = ("32", "33", "39", "40")
_LEGACY_ARCHIVES = {
    number: f"local-corpus-{number}{'.docx' if number in {'02', '36'} else '.pdf'}"
    for number in (*_PUBLIC_IDS, *_EXTENDED_IDS)
}
_EXCLUDED_STEMS = {
    "26_申请缓考审批表": "学生空白填写表单，跳过且无需转换",
    "34_计算机学院学生素质综合测评加分细则（群文件扫描件）": "纯图片扫描件，无可提取文本层",
}


def _source_number(path: Path) -> str:
    number, separator, _ = path.name.partition("_")
    return number if separator and number.isascii() and number.isdecimal() else ""


def _all_sources(root: Path) -> tuple[list[tuple[Path, str]], list[tuple[str, str]]]:
    paths = []
    skipped = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or path.resolve() != path:
            skipped.append((relative, "链接路径不作为本地原件导入"))
        elif path.is_dir():
            continue
        elif reason := _EXCLUDED_STEMS.get(path.stem):
            skipped.append((relative, reason))
        elif not path.is_file() or path.suffix.lower() not in UPLOAD_TYPES:
            skipped.append((relative, "只支持普通 PDF、DOCX、Markdown 文件"))
        else:
            paths.append(path)

    # 编号在同一目录内对应同一资料，结构化版保留原 PDF 的颜色或流程关系。
    companions = {
        (path.parent, _source_number(path)): path.name
        for path in paths
        if path.suffix.lower() == ".md" and path.stem.endswith("结构化版") and _source_number(path)
    }
    occurrences = Counter((_source_number(path), path.suffix.lower()) for path in paths if path.parent == root)
    sources = []
    for path in paths:
        number = _source_number(path)
        suffix = path.suffix.lower()
        relative = path.relative_to(root).as_posix()
        if suffix == ".pdf" and (companion := companions.get((path.parent, number))):
            skipped.append((relative, f"已由 {companion} 替代"))
            continue

        # 保留 v1.1 唯一精选原件的归档地址。其他原件以相对路径区分同编号或同名文件。
        legacy = _LEGACY_ARCHIVES.get(number)
        if path.parent == root and legacy and legacy.endswith(suffix) and occurrences[number, suffix] == 1:
            archive = legacy
        else:
            key = hashlib.sha256(relative.encode("utf-8")).hexdigest()
            archive = f"local-corpus-{key}{suffix}"
        sources.append((path, archive))
    return sources, sorted(skipped)


def selected_sources(source_dir: Path, *, profile: str) -> tuple[list[tuple[Path, str]], list[tuple[str, str]]]:
    """生成待导入清单和跳过原因，兼容 v1.1 精选档。"""
    if not source_dir.is_dir():
        raise BusinessError(422, "LOCAL_CORPUS_DIRECTORY", "请提供校规原件所在的本地目录")
    root = source_dir.resolve()
    if profile == "all":
        return _all_sources(root)

    numbers = (*_PUBLIC_IDS, *_EXTENDED_IDS) if profile == "full-local" else _PUBLIC_IDS
    sources = []
    for number in numbers:
        archive = _LEGACY_ARCHIVES[number]
        candidates = sorted(root.glob(f"{number}_*{Path(archive).suffix}"))
        if len(candidates) != 1 or not candidates[0].is_file():
            raise BusinessError(422, "LOCAL_CORPUS_SOURCE", f"编号 {number} 须对应一份指定格式的原件")
        path = candidates[0]
        if path.is_symlink() or path.resolve().parent != root:
            raise BusinessError(422, "LOCAL_CORPUS_SOURCE", f"编号 {number} 必须是目录中的本地原件")
        sources.append((path, archive))
    return sources, []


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
    sources: list[tuple[Path, str]],
) -> list[tuple[str, int, int]]:
    """串行归档并公开所选资料，已就绪且原件相同的公开条目直接复用。"""
    rag.model.require_embedding_configuration()
    imported = []
    async with index_lock(engine, "local-corpus", timeout=5):
        async with sessions() as session:
            uploader = await session.scalar(
                select(SysUser.id).where(SysUser.username == "admin_demo", SysUser.role == "teacher_admin"),
            )
        if uploader is None:
            raise BusinessError(409, "LOCAL_CORPUS_ADMIN", "请先初始化演示管理员")

        for position, (path, archive) in enumerate(sources, start=1):
            title = path.name.partition("_")[2] if _source_number(path) else path.name
            _, source_type = upload_format(title)
            print(f"[{position}/{len(sources)}] 正在处理 {path.name}", flush=True)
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
                        visibility="public",
                        uploaded_by=uploader,
                    ),
                    archive_source,
                )
            else:
                if (document.source_uri, document.title, document.source_type) != (archive, title, source_type):
                    raise BusinessError(409, "LOCAL_CORPUS_METADATA", f"{path.name} 的归档元数据有差异")
                await run_in_threadpool(_archive, rag.storage, path, archive, source_type)
                if document.status == "failed" or document.visibility != "public":
                    document = await rag.indexer.prepare_reindex(document.id, visibility="public")

            if document.status != "ready":
                await rag.indexer.index_document(document.id)
            async with sessions() as session:
                fresh = await session.get(KbDocument, document.id)
            if fresh is None or fresh.status != "ready" or fresh.visibility != "public":
                detail = fresh.error_message if fresh else None
                raise BusinessError(503, "LOCAL_CORPUS_INDEX", f"{path.name} 建索引失败。{detail or '请重试'}")
            imported.append((title, fresh.id, fresh.chunk_count))
            print(
                f"[{position}/{len(sources)}] 已就绪 {fresh.id} · {path.name} · {fresh.chunk_count} 个切块",
                flush=True,
            )
    return imported


async def clean_corpus(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    rag: RagServices,
    *,
    samples: bool,
) -> int:
    """只清理选定导入脚本的文档、索引和遗留归档。"""
    resource = "sample-import" if samples else "local-corpus"
    async with index_lock(engine, resource, timeout=5):
        if samples:
            allowed = {_sample_archive_name(Path(name)) for name in SAMPLE_VISIBILITIES}
            condition = KbDocument.source_uri.in_(allowed)
        else:
            allowed = set(_LEGACY_ARCHIVES.values())
            condition = KbDocument.source_uri.startswith("local-corpus-")

        async with sessions() as session:
            columns = (KbDocument.id, KbDocument.source_uri, KbDocument.source_type)
            query = select(*columns).where(condition).order_by(KbDocument.id)
            rows = (await session.execute(query)).all()

        if not samples:
            allowed.update(rag.storage.archive_names(LOCAL_CORPUS_HASH_ARCHIVE))
            allowed.update(uri.lower() for _, uri, _ in rows if LOCAL_CORPUS_HASH_ARCHIVE.fullmatch(uri.lower()))
        records = [(doc_id, uri, source) for doc_id, uri, source in rows if uri.lower() in allowed]
        # MySQL 默认排序规则可能忽略大小写，删除前核对实存名称和格式。
        for _, uri, source in records:
            if uri not in allowed or UPLOAD_TYPES.get(Path(uri).suffix) != source:
                raise BusinessError(409, "LOCAL_CORPUS_METADATA", "归档命名或类型冲突，请核对运行库记录")
        for doc_id, _, _ in records:
            await rag.indexer.delete_document(doc_id)
        for name in sorted(allowed):
            archived = rag.storage.path(name)
            await asyncio.to_thread(archived.unlink, missing_ok=True)
    return len(records)


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    sources, skipped = selected_sources(args.source_dir, profile=args.profile) if args.profile else ([], [])

    engine = build_engine(settings.mysql_dsn.get_secret_value())
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with open_rag_services(settings, engine, sessions) as rag:
            if args.clean or args.clean_samples:
                count = await clean_corpus(engine, sessions, rag, samples=args.clean_samples)
                label = "仿真样本" if args.clean_samples else "本地校规"
                print(f"已清理 {count} 份{label}及对应索引")
            elif sources:
                await import_local_corpus(engine, sessions, rag, sources)
    finally:
        await engine.dispose()
        if skipped:
            print(f"共跳过 {len(skipped)} 份文件")
            for name, reason in skipped:
                print(f"- {name} · {reason}")
    return 0


def main() -> int:
    """解析导入和清理参数，失败时返回可读错误和非零退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--profile", choices=("all", "public", "full-local"), help="全量或按精选清单导入")
    operation.add_argument("--clean", action="store_true", help="清理由本脚本归档的本地校规")
    operation.add_argument("--clean-samples", action="store_true", help="清理运行库的阶段一仿真样本")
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
