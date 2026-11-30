"""按阶段一清单幂等归档并索引首批八份仿真教务材料。"""

import asyncio
import filecmp
import hashlib
import sys
from pathlib import Path

from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.concurrency import run_in_threadpool

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.models import KbDocument, SysUser
from backend.app.db.session import build_engine
from backend.app.rag.indexer import index_lock
from backend.app.rag.parser import SourceType
from backend.app.rag.services import RagServices, open_rag_services
from backend.app.rag.storage import DocumentStorage, upload_format
from backend.app.rag.vector_index import Visibility

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample_docs"
SAMPLE_VISIBILITIES: dict[str, Visibility] = {
    "本科生奖学金评定办法.pdf": "public",
    "学科竞赛综测加分与创新学分认定细则.pdf": "public",
    "本科生补考与缓考管理规定（旧版）.pdf": "public",
    "附件二_校级优秀学生奖学金课程成绩认定细则.docx": "public",
    "本科生综合测评实施办法.md": "public",
    "本科生课程成绩与绩点记载细则.md": "public",
    "校级优秀学生奖学金初审工作细则（内部）.docx": "admin_only",
    "创新学分复核及异常材料处置指引（内部）.md": "admin_only",
}


def _sample_archive_name(path: Path) -> str:
    key = hashlib.sha256(path.name.encode("utf-8")).hexdigest()
    return f"sample-{key}{path.suffix}"


def _archive_sample(
    storage: DocumentStorage,
    path: Path,
    name: str,
    source_type: SourceType,
) -> None:
    target = storage.path(name)
    if target.exists():
        if not filecmp.cmp(path, target, shallow=False):
            raise BusinessError(409, "SAMPLE_ARCHIVE_CONFLICT", f"{path.name} 与已归档的样本内容不同")
        return
    with path.open("rb") as source:
        storage.store_file(name, source, source_type)


async def import_samples(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    rag: RagServices,
) -> list[tuple[str, int, int]]:
    """以已有的演示管理员为归档人，等待全部样本进入就绪状态。"""
    rag.model.require_embedding_configuration()
    for filename in SAMPLE_VISIBILITIES:
        if not (SAMPLE_DIR / filename).is_file():
            raise BusinessError(422, "SAMPLE_SOURCE_MISSING", f"缺少样本文档 {filename}")

    imported = []
    async with index_lock(engine, "sample-import", timeout=5):
        async with sessions() as session:
            admin_id = await session.scalar(
                select(SysUser.id).where(
                    SysUser.username == "admin_demo",
                    SysUser.role == "teacher_admin",
                ),
            )
        if admin_id is None:
            raise BusinessError(409, "SAMPLE_ADMIN_MISSING", "请先完成阶段一的演示管理员初始化")

        for filename, visibility in SAMPLE_VISIBILITIES.items():
            path = SAMPLE_DIR / filename
            _, source_type = upload_format(filename)
            name = _sample_archive_name(path)
            async with sessions() as session:
                document = await session.scalar(select(KbDocument).where(KbDocument.source_uri == name))

            if document is None:
                document = await rag.documents.register(
                    KbDocument(
                        title=filename,
                        source_type=source_type,
                        source_uri=name,
                        visibility=visibility,
                        uploaded_by=admin_id,
                    ),
                    lambda _doc_id: _archive_sample(rag.storage, path, name, source_type),
                )
            else:
                if document.visibility != visibility or document.source_type != source_type:
                    raise BusinessError(409, "SAMPLE_METADATA_CONFLICT", f"{filename} 的样本元数据不一致")
                await run_in_threadpool(_archive_sample, rag.storage, path, name, source_type)
                if document.status == "failed":
                    document = await rag.indexer.prepare_reindex(document.id)

            doc_id = document.id
            if document.status != "ready":
                await rag.indexer.index_document(doc_id)
            async with sessions() as session:
                fresh = await session.get(KbDocument, doc_id)
                if fresh is None or fresh.status != "ready":
                    detail = (fresh.error_message or "请稍后重试") if fresh else "记录已被移除"
                    raise BusinessError(503, "SAMPLE_INDEX_FAILED", f"{filename} 建索引失败。{detail}")
                imported.append((filename, doc_id, fresh.chunk_count))
    return imported


async def _run(settings: Settings) -> list[tuple[str, int, int]]:
    engine = build_engine(settings.mysql_dsn.get_secret_value())
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with open_rag_services(settings, engine, sessions) as rag:
            return await import_samples(engine, sessions, rag)
    finally:
        await engine.dispose()


def main() -> int:
    """输出样本状态和切块量，失败时返回非零退出码及脱敏信息。"""
    try:
        documents = asyncio.run(_run(Settings()))
    except (ValidationError, SettingsError):
        print("样本导入配置无效，请检查 .env。", file=sys.stderr)
        return 1
    except BusinessError as exc:
        print(exc.detail, file=sys.stderr)
        return 1
    except (SQLAlchemyError, OSError):
        print("数据库或归档目录暂不可用。", file=sys.stderr)
        return 1

    for title, doc_id, chunk_count in documents:
        print(f"已就绪 {doc_id} · {title} · {chunk_count} 个切块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
