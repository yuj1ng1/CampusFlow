"""定义公开工具契约与后端签发的短期 MCP 调用凭据。"""

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.models import UserRole

SEARCH = "search_policy_kb"
SQL = "query_student_academic_sql"
WEB = "fetch_university_notice"
TICKET = "submit_approval_ticket"
StudentNo = Annotated[str, Field(min_length=1, max_length=32)]
DocCategory = Literal[
    "scholarship", "comprehensive_eval", "competition", "academic_status",
    "course_exam", "degree", "major_transfer", "postgrad_recommend",
    "calendar", "workflow", "financial_aid", "teaching_ops", "general",
]
AwardScope = Literal["school_comprehensive", "national", "national_inspirational", "general"]
PolicyYear = Annotated[int, Field(ge=1900, le=2099)]
TicketType = Literal["scholarship", "credit_recognition", "retake_waiver", "other"]


class StrictInput(BaseModel):
    """拒绝额外字段和隐式类型转换，防止模型扩展工具权限。"""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
    )


class SearchFilters(StrictInput):
    """仅描述检索偏好，身份、可见性和就绪状态均由服务端独立决定。"""

    category: DocCategory | None = None
    award_scope: AwardScope | None = None
    year: PolicyYear | None = None
    include_historical: bool = False
    prefer_standalone: bool = True


class SearchInput(StrictInput):
    """按当前身份检索制度，返回有来源的混合精排结果。"""

    query: Annotated[str, Field(min_length=1, max_length=4000)]
    top_k: Annotated[int, Field(ge=1, le=5)] = 5
    user_role: UserRole
    filters: SearchFilters | None = None


class SqlInput(StrictInput):
    """在本人或管理员的授权范围内查询教务白名单表。"""

    sql: Annotated[str, Field(min_length=1, max_length=8000)]
    user_role: UserRole
    user_student_no: StudentNo | None


class WebInput(StrictInput):
    """读取公开教务网页，返回来源、标题与正文。"""

    url: Annotated[str, Field(min_length=1, max_length=512)]


class TicketInput(StrictInput):
    """提交人工预审草案，引用使用本轮检索到的 chunk_id。"""

    ticket_type: TicketType
    student_no: StudentNo
    conclusion: Annotated[str, Field(min_length=1, max_length=64)]
    evidence_json: dict[str, Any]
    citations: Annotated[list[int], Field(max_length=40)]


TOOL_INPUTS = {SEARCH: SearchInput, SQL: SqlInput, WEB: WebInput, TICKET: TicketInput}


class CallGrant(StrictInput):
    """绑定一次服务端工具调用与所属会话，决议权由已登记的管理员行使。"""

    user_id: int
    session_id: str
    turn_id: str
    tool: str
    phase: Literal["read", "propose", "resolve", "preview"] = "read"
    ticket_id: int | None = None
    reviewer_id: int | None = None


def _signing_key(settings: Settings) -> bytes:
    # 派生独立协议密钥，用户登录 JWT 和内部工具凭据不能相互使用。
    return hmac.digest(
        settings.jwt_secret_key.get_secret_value().encode(),
        b"campusflow/internal-mcp/v1",
        hashlib.sha256,
    )


def sign_grant(grant: CallGrant, settings: Settings) -> str:
    """按单个工具和固定用途签发仅在 MCP 服务有效的短期凭据。"""
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "aud": "campusflow-mcp",
            "iat": now,
            "exp": now + timedelta(minutes=2),
            "grant": grant.model_dump(),
        },
        _signing_key(settings),
        algorithm="HS256",
    )


def read_grant(header: str, settings: Settings) -> CallGrant:
    """验签后才允许读取服务端提供的用户标识与操作阶段。"""
    scheme, _, token = header.partition(" ")
    try:
        if scheme.lower() != "bearer":
            raise ValueError
        claims = jwt.decode(
            token,
            _signing_key(settings),
            algorithms=["HS256"],
            audience="campusflow-mcp",
            options={"require": ["iat", "exp", "aud", "grant"]},
        )
        return CallGrant.model_validate(claims["grant"])
    except (jwt.InvalidTokenError, ValueError, ValidationError):
        raise BusinessError(
            401,
            "MCP_UNAUTHORIZED",
            "工具服务需要有效的内部调用凭据",
        ) from None
