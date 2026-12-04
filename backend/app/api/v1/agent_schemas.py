"""定义对话、审批和 Trace 的公开响应，避免暴露内部断点结构。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from backend.app.core.mcp_contract import TicketType

Status = Literal["idle", "running", "waiting_hitl", "completed", "failed"]
TicketStatus = Literal["pending_hitl", "approved", "rejected"]


class ChatMessage(BaseModel):
    """会话内可向本人展示的用户消息与最终回答。"""

    role: Literal["user", "assistant"]
    content: str
    turn_id: str


class ChatHistory(BaseModel):
    """按更新时间排列的本人会话。"""

    session_id: str
    title: str
    status: Status
    messages: list[ChatMessage]
    updated_at: datetime


class Citation(BaseModel):
    """可定位到现有知识库切块的原文引用。"""

    chunk_id: int
    doc_id: int
    doc_title: str
    section_title: str | None
    page_no: int | None
    snippet: str


class TicketView(BaseModel):
    """工单进度；详细核验依据仅向管理角色提供。"""

    id: int
    ticket_no: str
    session_id: str
    student_no: str
    ticket_type: TicketType
    status: TicketStatus
    agent_conclusion: str
    review_comment: str | None
    created_at: datetime
    evidence_json: dict[str, Any] | None = None
    reviewer_id: int | None = None


class DecisionReceipt(BaseModel):
    """已登记的决议及状态机恢复后产生的答复。"""

    id: int
    ticket_no: str
    status: Literal["approved", "rejected"]
    answer: str
    citations: list[Citation]


class TraceStep(BaseModel):
    """单步执行的脱敏审计记录。"""

    turn_id: str
    step_index: int
    node_name: str
    tool_name: str | None
    input_summary: dict[str, Any] | None
    output_summary: dict[str, Any] | None
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    status: Literal["success", "error", "interrupted"]
    error_detail: str | None
    created_at: datetime


class TraceResponse(BaseModel):
    """会话级累计用量与逐步真实耗时。"""

    session_id: str
    status: Status
    total_prompt_tokens: int
    total_completion_tokens: int
    steps: list[TraceStep]
    messages: list[ChatMessage] | None = None
