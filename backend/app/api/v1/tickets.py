"""人工预审工单列表与管理员决议入口。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.api.v1.agent_schemas import DecisionReceipt, TicketStatus, TicketView
from backend.app.api.v1.chat import Agent, User
from backend.app.core.security import require_admin
from backend.app.db.models import SysUser

router = APIRouter(prefix="/api/v1/tickets", tags=["人工审批"])


class Decision(BaseModel):
    """携带人工决议；驳回时提供可用于修订结论的意见。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def reject_with_comment(self) -> "Decision":
        if self.action == "reject" and not self.comment:
            raise ValueError("驳回时需要填写意见")
        return self


@router.get(
    "",
    response_model=list[TicketView],
    response_model_exclude_unset=True,
)
async def tickets(
    user: User,
    agent: Agent,
    status: TicketStatus | None = None,
) -> list[dict]:
    """按身份和可选状态筛选工单。"""
    return await agent.tickets(user, status)


@router.post("/{id}/decision", response_model=DecisionReceipt)
async def decide(
    id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    payload: Decision,
    admin: Annotated[SysUser, Depends(require_admin)],
    agent: Agent,
) -> dict:
    """管理员审批后返回已落库的状态和该轮最终回答。"""
    return await agent.decide(
        admin,
        id,
        payload.action,
        payload.comment,
    )
