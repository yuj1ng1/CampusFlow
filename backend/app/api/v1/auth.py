"""登录和当前用户资料接口，只输出对客户端公开的字段。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings, get_app_settings
from backend.app.core.errors import ErrorResponse
from backend.app.core.security import authenticate_user, create_access_token, get_current_user
from backend.app.db.models import SysUser, UserRole
from backend.app.db.session import get_session

router = APIRouter(
    prefix="/api/v1/auth",
    tags=["认证"],
    responses={
        401: {"model": ErrorResponse, "description": "身份验证失败"},
        503: {"model": ErrorResponse, "description": "数据库暂时不可用"},
    },
)


class LoginRequest(BaseModel):
    """接收用户名与用于本次验证的密码。"""

    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=256)


class UserProfile(BaseModel):
    """当前账号可查看的公开身份字段。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    role: UserRole
    student_no: str | None


class LoginResponse(BaseModel):
    """登录成功后的访问令牌及身份资料。"""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserProfile


@router.post(
    "/login",
    response_model=LoginResponse,
    responses={422: {"model": ErrorResponse, "description": "请求参数格式有误"}},
)
async def login(
    credentials: LoginRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LoginResponse:
    """校验账号密码并返回 Bearer 令牌与角色信息。"""
    user = await authenticate_user(
        session,
        credentials.username,
        credentials.password.get_secret_value(),
    )
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        access_token=create_access_token(user.id, settings),
        user=UserProfile.model_validate(user),
    )


@router.get("/me", response_model=UserProfile)
async def read_me(
    response: Response,
    user: Annotated[SysUser, Depends(get_current_user)],
) -> UserProfile:
    """返回令牌持有者当前的角色和绑定学号。"""
    response.headers["Cache-Control"] = "no-store"
    return UserProfile.model_validate(user)
