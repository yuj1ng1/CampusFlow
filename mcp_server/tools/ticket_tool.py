"""将同轮草案幂等写为待审，按已持久化的人工决议流转终态。"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import CallGrant, TicketInput
from backend.app.db.models import AgentSession, BizApprovalTicket, BizStudent, SysUser


def receipt(ticket: BizApprovalTicket) -> dict[str, Any]:
    """返回冻结审批卡片所需的工单号、核验依据与状态。"""
    return {
        "ticket_id": ticket.id,
        "ticket_no": ticket.ticket_no,
        "student_no": ticket.student_no,
        "conclusion": ticket.agent_conclusion,
        "evidence": ticket.evidence_json,
        "status": ticket.status,
    }


async def submit_approval_ticket(
    args: TicketInput,
    grant: CallGrant,
    sessions: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """锁定会话与工单，重放同一调用只返回原回执。"""
    if grant.phase == "preview":
        # 评测凭据只能请求预览，公开工具参数无该开关；此分支从不访问工单表。
        async with sessions() as db:
            owner = await db.get(SysUser, grant.user_id)
            if owner is None or not grant.session_id.startswith("eval-"):
                raise BusinessError(
                    403,
                    "TICKET_FORBIDDEN",
                    "预审演练身份无效",
                )
            if owner.role == "student" and owner.student_no != args.student_no:
                raise BusinessError(
                    403,
                    "STUDENT_SCOPE_DENIED",
                    "学生仅可发起本人预审",
                )
            exists = await db.scalar(
                select(BizStudent.id).where(BizStudent.student_no == args.student_no)
            )
            if exists is None:
                raise BusinessError(
                    422,
                    "STUDENT_NOT_FOUND",
                    "申请学号不存在",
                )
        return {
            "ticket_id": 0,
            "ticket_no": "EVAL-" + grant.turn_id,
            "student_no": args.student_no,
            "conclusion": args.conclusion,
            "evidence": {"details": args.evidence_json, "citations": args.citations},
            "status": "pending_hitl",
        }

    async with sessions.begin() as db:
        session = await db.get(
            AgentSession,
            grant.session_id,
            with_for_update=True,
        )
        owner = await db.get(SysUser, grant.user_id)
        if session is None or owner is None or session.user_id != owner.id:
            raise BusinessError(
                403,
                "TICKET_FORBIDDEN",
                "工单与当前用户会话不匹配",
            )
        if owner.role == "student" and owner.student_no != args.student_no:
            raise BusinessError(
                403,
                "STUDENT_SCOPE_DENIED",
                "学生仅可发起本人预审",
            )
        record = json.loads(session.checkpoint_json or "{}")
        if record.get("turn_id") != grant.turn_id:
            raise BusinessError(
                409,
                "TICKET_CONFLICT",
                "工单轮次与会话断点不匹配",
            )

        ticket_no = "TK" + grant.turn_id
        ticket = await db.scalar(
            select(BizApprovalTicket)
            .where(BizApprovalTicket.ticket_no == ticket_no)
            .with_for_update()
        )
        if grant.phase == "propose" and session.status == "running":
            if ticket is None:
                exists = await db.scalar(
                    select(BizStudent.id).where(BizStudent.student_no == args.student_no)
                )
                if exists is None:
                    raise BusinessError(
                        422,
                        "STUDENT_NOT_FOUND",
                        "申请学号不存在",
                    )
                ticket = BizApprovalTicket(
                    ticket_no=ticket_no,
                    session_id=session.id,
                    student_no=args.student_no,
                    ticket_type=args.ticket_type,
                    agent_conclusion=args.conclusion,
                    evidence_json={"details": args.evidence_json, "citations": args.citations},
                    status="pending_hitl",
                )
                db.add(ticket)
                await db.flush()
            return receipt(ticket)

        # 模型入参没有审批字段。二次调用还须匹配审批接口持久化的决议和当前管理员。
        review = record.get("review") or {}
        reviewer = await db.get(SysUser, grant.reviewer_id) if grant.reviewer_id else None
        if (
            grant.phase != "resolve"
            or ticket is None
            or ticket.id != grant.ticket_id
            or review.get("ticket_id") != ticket.id
            or reviewer is None
            or reviewer.role != "teacher_admin"
            or reviewer.id != review.get("reviewer_id")
            or review.get("action") not in {"approve", "reject"}
        ):
            raise BusinessError(
                403,
                "HITL_REQUIRED",
                "需要与断点匹配的管理员审批决议",
            )
        status = "approved" if review["action"] == "approve" else "rejected"
        if ticket.status == "pending_hitl":
            ticket.status = status
            ticket.reviewer_id = reviewer.id
            ticket.review_comment = review["comment"]
        elif ticket.status != status or ticket.reviewer_id != reviewer.id:
            raise BusinessError(
                409,
                "TICKET_CONFLICT",
                "工单已经处理",
            )
        return receipt(ticket)
