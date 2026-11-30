"""bcrypt、JWT 与基于数据库当前身份的角色鉴权。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

import bcrypt
import jwt
from fastapi import Depends, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings, get_app_settings
from backend.app.core.errors import BusinessError
from backend.app.db.models import SysUser
from backend.app.db.session import get_session

JWT_ALGORITHM = "HS256"
BCRYPT_MAX_BYTES = 72
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """用独立 bcrypt 盐生成密码哈希，拒绝会超出算法上限的输入。"""
    raw = password.encode("utf-8")
    if not raw or len(raw) > BCRYPT_MAX_BYTES:
        raise ValueError("密码长度必须为 1 至 72 个 UTF-8 字节")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """核验 bcrypt 哈希，长度超限或哈希损坏时返回失败。"""
    raw = password.encode("utf-8")
    if not raw or len(raw) > BCRYPT_MAX_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, password_hash.encode("ascii"))
    except (ValueError, UnicodeError):
        return False


# 未找到用户时同样执行 bcrypt，减少登录耗时暴露账号是否存在的差异。
_UNKNOWN_USER_HASH = hash_password("campusflow-bcrypt-timing-placeholder")


async def authenticate_user(
    session: AsyncSession,
    username: str,
    password: str,
) -> SysUser:
    """根据用户名读取用户并在工作线程校验密码，失败统一返回 401。"""
    user = await session.scalar(select(SysUser).where(SysUser.username == username))
    password_hash = user.password_hash if user is not None else _UNKNOWN_USER_HASH
    password_matches = await run_in_threadpool(verify_password, password, password_hash)
    if user is None or not password_matches:
        raise _unauthorized("INVALID_CREDENTIALS", "用户名或密码错误")
    return user


def create_access_token(user_id: int, settings: Settings) -> str:
    """签发带用户 ID 和到期时间的访问令牌，角色由服务端实时读取。"""
    issued_at = datetime.now(UTC)
    expires_at = issued_at + timedelta(minutes=settings.jwt_access_token_minutes)
    return jwt.encode(
        {"sub": str(user_id), "iat": issued_at, "exp": expires_at},
        settings.jwt_secret_key.get_secret_value(),
        algorithm=JWT_ALGORITHM,
    )


def _unauthorized(code: str, message: str) -> BusinessError:
    return BusinessError(
        status.HTTP_401_UNAUTHORIZED,
        code,
        message,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SysUser:
    """校验 Bearer 令牌并按用户 ID 读取当前身份，拒绝已失效的账号。"""
    if credentials is None:
        raise _unauthorized("AUTH_REQUIRED", "请提供 Bearer 访问令牌")

    try:
        claims = jwt.decode(
            credentials.credentials,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
        subject = claims["sub"]
        if len(subject) > 19:
            raise ValueError("用户 ID 超出 BIGINT 范围")
        user_id = int(subject)
        if not 0 < user_id <= 2**63 - 1 or subject != str(user_id):
            raise ValueError("用户 ID 格式无效")
    except jwt.ExpiredSignatureError:
        raise _unauthorized("TOKEN_EXPIRED", "访问令牌已过期") from None
    except (jwt.InvalidTokenError, ValueError):
        raise _unauthorized("INVALID_TOKEN", "访问令牌无效") from None

    user = await session.get(SysUser, user_id)
    if user is None:
        raise _unauthorized("INVALID_TOKEN", "访问令牌无效")
    return user


async def require_admin(
    user: Annotated[SysUser, Depends(get_current_user)],
) -> SysUser:
    """允许教务管理员进入管理接口，普通学生返回 403。"""
    if user.role != "teacher_admin":
        raise BusinessError(
            status.HTTP_403_FORBIDDEN,
            "FORBIDDEN",
            "需要教务管理员权限",
        )
    return user
