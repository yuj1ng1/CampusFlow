"""定义单轮图状态和可供客户端展示的工具进度。"""

import json
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from backend.app.db.models import SysUser, UserRole

MAX_STEPS = 8


class AgentState(TypedDict):
    """除跨轮对话消息外，各字段在新一轮开始时显式初始化。"""

    session_id: str
    turn_id: str
    user_id: int
    user_role: UserRole
    user_student_no: str | None
    query: str
    plan: list[str]
    messages: Annotated[list[AnyMessage], add_messages]
    retrieved_chunks: list[dict]
    pending_tool_call: dict | None
    hitl_ticket_id: int | None
    hitl_decision: dict | None
    step_count: int
    recent_tool_hashes: list[str]
    token_usage: dict[str, int]
    observations: list[dict]
    academic_evidence: list[dict]
    outcome: str
    feedback: str
    sql_retries: int
    followups: list[str]
    ticket: dict | None
    answer: str
    route: str


def new_turn(
    session_id: str,
    turn_id: str,
    user: SysUser,
    query: str,
) -> dict[str, Any]:
    """将后端认证结果与本轮标识写入状态，不从请求正文读取身份。"""
    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "user_id": user.id,
        "user_role": user.role,
        "user_student_no": user.student_no,
        "query": query,
        "messages": [{"role": "user", "content": query, "id": turn_id}],
        "plan": [],
        "retrieved_chunks": [],
        "pending_tool_call": None,
        "hitl_ticket_id": None,
        "hitl_decision": None,
        "ticket": None,
        "step_count": 0,
        "recent_tool_hashes": [],
        "token_usage": {"prompt_tokens": 0, "completion_tokens": 0},
        "observations": [],
        "academic_evidence": [],
        "outcome": "",
        "feedback": "",
        "sql_retries": 0,
        "followups": [],
        "answer": "",
        "route": "planner",
    }


def as_text(value: Any) -> str:
    """生成稳定的 JSON 表述，供摘要、模型证据和工具签名共用。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
