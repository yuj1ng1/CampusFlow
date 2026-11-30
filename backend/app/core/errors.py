"""HTTP 业务拒绝的统一表示。"""

from fastapi import HTTPException
from pydantic import BaseModel


class ErrorResponse(BaseModel):
    """客户端可依赖的业务错误码及中文说明。"""

    code: str
    message: str


class BusinessError(HTTPException):
    """携带 HTTP 状态、稳定错误码和可公开的中文说明。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            status_code=status_code,
            detail=message,
            headers=headers,
        )
        self.code = code
