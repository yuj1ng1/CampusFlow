"""为离线与真实 MySQL 测试提供共用的权限探针。"""

from collections.abc import Callable
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI

from backend.app.core.security import require_admin
from backend.app.db.models import SysUser


@pytest.fixture
def register_admin_probe() -> Callable[[FastAPI], None]:
    """仅在测试应用注册一条调用生产管理员依赖的路由。"""
    def register(app: FastAPI) -> None:
        @app.get("/_test/admin")
        async def admin(user: Annotated[SysUser, Depends(require_admin)]) -> dict[str, str]:
            return {"role": user.role}

    return register
