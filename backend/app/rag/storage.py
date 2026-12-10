"""归档知识库原件并约束所有读取、重建与删除的文件路径。"""

import re
from pathlib import Path
from typing import BinaryIO

from backend.app.core.errors import BusinessError
from backend.app.rag.parser import SourceType

UPLOAD_TYPES: dict[str, SourceType] = {".pdf": "pdf", ".docx": "docx", ".md": "markdown"}
LOCAL_CORPUS_HASH_ARCHIVE = re.compile(r"local-corpus-[a-f0-9]{64}\.(?:pdf|docx|md)")
_MANAGED_NAME = re.compile(
    r"(?:[a-f0-9]{32}|sample-[a-f0-9]{64})\.(?:pdf|docx|md)"
    r"|local-corpus-[0-9]{2}\.(?:pdf|docx)|web-[1-9]\d*\.txt"
    rf"|{LOCAL_CORPUS_HASH_ARCHIVE.pattern}",
)
_UNSAFE_FILENAME = re.compile(r'[/\\:\x00-\x1f\x7f]')


def upload_format(filename: str) -> tuple[str, SourceType]:
    """检查客户端文件名及扩展名，返回类型和生成归档名所需的后缀。"""
    if (
        not filename
        or len(filename) > 255
        or filename.startswith(".")
        or filename != filename.strip()
        or _UNSAFE_FILENAME.search(filename)
    ):
        raise BusinessError(422, "INVALID_FILENAME", "上传文件名无效")
    suffix = Path(filename).suffix.lower()
    if suffix not in UPLOAD_TYPES:
        raise BusinessError(415, "INVALID_FILE_FORMAT", "仅支持 PDF、DOCX 或 Markdown 文档")
    return suffix, UPLOAD_TYPES[suffix]


class DocumentStorage:
    """只在已配置的上传目录中保存文件，业务记录只引用受控文件名。"""

    def __init__(self, root: Path, max_upload_bytes: int) -> None:
        self._root = root.resolve()
        self.max_upload_bytes = max_upload_bytes

    def path(self, name: str) -> Path:
        """校验数据库记录也只能定位上传目录下的受控文件。"""
        if _MANAGED_NAME.fullmatch(name) is None:
            raise BusinessError(409, "INVALID_SOURCE_PATH", "文档的归档路径无效")
        path = self._root / name
        if path.is_symlink() or path.resolve().parent != self._root:
            raise BusinessError(409, "INVALID_SOURCE_PATH", "文档的归档路径无效")
        return path

    def archive_names(self, pattern: re.Pattern[str]) -> set[str]:
        """列出匹配脚本受控命名规则的归档名，用于清理没有数据库记录的文件。"""
        if not self._root.exists():
            return set()
        return {path.name for path in self._root.iterdir() if pattern.fullmatch(path.name)}

    def store_file(self, name: str, stream: BinaryIO, source_type: SourceType) -> None:
        """校验文件签名与真实大小，失败时移除已写入的部分。"""
        head = stream.read(1024)
        if not head:
            raise BusinessError(422, "EMPTY_UPLOAD", "上传文件不可为空")
        if (
            (source_type == "pdf" and b"%PDF-" not in head)
            or (source_type == "docx" and not head.startswith(b"PK\x03\x04"))
            or (source_type == "markdown" and b"\x00" in head)
        ):
            raise BusinessError(415, "INVALID_FILE_FORMAT", "文件内容与扩展名不匹配")
        stream.seek(0)

        path = self.path(name)
        self._root.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as target:
            try:
                total = 0
                while part := stream.read(64 * 1024):
                    total += len(part)
                    if total > self.max_upload_bytes:
                        raise BusinessError(413, "UPLOAD_TOO_LARGE", "上传文件超过大小上限")
                    target.write(part)
            except BaseException:
                target.close()
                path.unlink(missing_ok=True)
                raise

    def store_web(self, doc_id: int, content: str) -> None:
        """以纯文本归档已抓取的网页正文，索引重建可复用原快照。"""
        path = self.path(f"web-{doc_id}.txt")
        self._root.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as target:
            try:
                target.write(content)
            except BaseException:
                target.close()
                path.unlink(missing_ok=True)
                raise
