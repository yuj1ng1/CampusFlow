"""知识库 REST 接口，集中处理鉴权、请求校验及响应契约。"""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from backend.app.core.errors import BusinessError, ErrorResponse
from backend.app.core.security import get_current_user, require_admin
from backend.app.db.models import SysUser
from backend.app.rag.parser import BlockType, SourceType
from backend.app.rag.services import RagServices
from backend.app.rag.vector_index import Visibility

router = APIRouter(
    prefix="/api/v1/kb",
    tags=["知识库"],
    responses={
        401: {"model": ErrorResponse, "description": "身份验证失败"},
        403: {"model": ErrorResponse, "description": "需要教务管理员权限"},
        422: {"model": ErrorResponse, "description": "请求参数有误或网页安全校验失败"},
    },
)


class DocumentResponse(BaseModel):
    """公开文档管理所需元数据，保护服务端路径和原始网络异常。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    source_type: SourceType
    visibility: Visibility
    status: Literal["pending", "indexing", "ready", "failed"]
    chunk_count: int
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ChunkResponse(BaseModel):
    """返回切块原文与引用锚点。"""

    model_config = ConfigDict(from_attributes=True)

    chunk_id: int = Field(validation_alias="id")
    doc_id: int
    chunk_index: int
    section_title: str | None
    page_no: int | None
    block_type: BlockType
    content: str


class ImportUrlRequest(BaseModel):
    """接收管理员提供的公开链接及目标文档可见范围。"""

    url: str = Field(min_length=1, max_length=512)
    visibility: Visibility = "public"


def _rag(request: Request) -> RagServices:
    return request.app.state.rag


_Services = Annotated[RagServices, Depends(_rag)]
_Admin = Annotated[SysUser, Depends(require_admin)]
_User = Annotated[SysUser, Depends(get_current_user)]
_DocId = Annotated[int, Path(ge=1, le=2**63 - 1)]


def _upload_too_large() -> BusinessError:
    return BusinessError(413, "UPLOAD_TOO_LARGE", "上传文件超过大小上限")


@asynccontextmanager
async def _read_upload(
    request: Request,
    max_file_bytes: int,
) -> AsyncIterator[tuple[UploadFile, Visibility]]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        raise BusinessError(415, "INVALID_UPLOAD", "请以 multipart/form-data 上传文件")

    # 同时限制整个请求和文件内容，无 Content-Length 也不能持续增长临时文件。
    max_request_bytes = max_file_bytes + 64 * 1024
    content_length = request.headers.get("content-length", "")
    if len(content_length) > 19 or (
        content_length.isascii() and content_length.isdecimal() and int(content_length) > max_request_bytes
    ):
        raise _upload_too_large()

    async def read_body() -> AsyncGenerator[bytes, None]:
        total = 0
        async for data in request.stream():
            total += len(data)
            if total > max_request_bytes:
                raise _upload_too_large()
            yield data

    try:
        parser = MultiPartParser(
            request.headers,
            read_body(),
            max_files=1,
            max_fields=1,
            max_part_size=1024,
        )
        form = await parser.parse()
    except MultiPartException:
        raise BusinessError(422, "INVALID_UPLOAD", "上传表单格式无效") from None

    try:
        file = form.get("file")
        visibility = form.get("visibility", "public")
        if set(form) - {"file", "visibility"} or not isinstance(file, UploadFile):
            raise BusinessError(422, "INVALID_UPLOAD", "请在 file 字段提供一个文件")
        if visibility not in ("public", "admin_only"):
            raise BusinessError(422, "INVALID_VISIBILITY", "文档可见范围无效")
        yield file, cast(Visibility, visibility)
    finally:
        await form.close()


@router.post(
    "/upload",
    status_code=202,
    response_model=DocumentResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "visibility": {
                                "type": "string",
                                "enum": ["public", "admin_only"],
                                "default": "public",
                            },
                        },
                    },
                },
            },
        },
    },
)
async def upload_document(request: Request, admin: _Admin, rag: _Services) -> DocumentResponse:
    """接收管理员上传的单个 PDF、DOCX 或 Markdown 文件。"""
    async with _read_upload(request, rag.storage.max_upload_bytes) as (file, visibility):
        document = await rag.documents.upload(
            file,
            visibility,
            admin.id,
        )
    return DocumentResponse.model_validate(document)


@router.post("/import-url", status_code=202, response_model=DocumentResponse)
async def import_document(payload: ImportUrlRequest, admin: _Admin, rag: _Services) -> DocumentResponse:
    """抓取公开教务网页并异步建立索引。"""
    document = await rag.documents.import_url(
        payload.url,
        payload.visibility,
        admin.id,
    )
    return DocumentResponse.model_validate(document)


@router.get("/documents", response_model=list[DocumentResponse])
async def list_documents(user: _User, rag: _Services) -> list[DocumentResponse]:
    """列出当前登录身份可见的文档。"""
    documents = await rag.documents.list_documents(user.role)
    return [DocumentResponse.model_validate(document) for document in documents]


@router.get("/documents/{id}/chunks", response_model=list[ChunkResponse])
async def list_chunks(id: _DocId, user: _User, rag: _Services) -> list[ChunkResponse]:
    """返回可见且就绪文档的切块，并隐藏无权访问的文档。"""
    chunks = await rag.documents.read_chunks(
        id,
        user.role,
    )
    return [ChunkResponse.model_validate(chunk) for chunk in chunks]


@router.delete("/documents/{id}", status_code=204, response_class=Response)
async def delete_document(id: _DocId, _admin: _Admin, rag: _Services) -> Response:
    """删除知识库文档原件、切块和索引。"""
    await rag.indexer.delete_document(id)
    return Response(status_code=204)


@router.post("/documents/{id}/reindex", status_code=202, response_model=DocumentResponse)
async def reindex_document(id: _DocId, _admin: _Admin, rag: _Services) -> DocumentResponse:
    """将已归档文档重新交给后台解析。"""
    document = await rag.indexer.prepare_reindex(id)
    rag.indexer.enqueue(document.id)
    return DocumentResponse.model_validate(document)
