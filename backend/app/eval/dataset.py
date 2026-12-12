"""定义可重建索引后复核的评测题、证据与策略契约。"""

import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from backend.app.agent.router import Intent
from backend.app.core.errors import BusinessError
from backend.app.core.mcp_contract import TOOL_INPUTS, StrictInput
from backend.app.db.models import UserRole

Strategy = Literal[
    "naive_vector", "hybrid_no_rerank", "hybrid_rerank", "agent_no_router", "hybrid_rerank_agent",
]
STRATEGIES = get_args(Strategy)
Category = Literal[
    "table_qa", "clause_qa", "multihop", "dialogue", "blind_spot", "sql_hitl", "security",
]
DatasetId = Literal["sim_40", "real_50"]
REAL_DISTRIBUTION = {
    "table_qa": 10,
    "multihop": 10,
    "dialogue": 8,
    "blind_spot": 6,
    "sql_hitl": 6,
    "security": 10,
}
DISTRIBUTION = {
    "table_qa": 10,
    "clause_qa": 10,
    "multihop": 10,
    "sql_hitl": 6,
    "security": 4,
}
DEFAULT_DATASET = Path(__file__).resolve().parents[3] / "data" / "eval_dataset.json"
REAL_DATASET = DEFAULT_DATASET.with_name("eval_dataset_real.json")
DATASETS = {"sim_40": DEFAULT_DATASET, "real_50": REAL_DATASET}
Nonempty = Annotated[str, Field(min_length=1, max_length=4000)]


class HistoryMessage(StrictInput):
    """历史只允许对话双方发言，不能注入系统或工具消息。"""

    role: Literal["user", "assistant"]
    content: Nonempty


class HardAssertions(StrictInput):
    """各组内分别要求全部出现、任一出现、全部禁止。"""

    must_contain_all: list[Nonempty] = Field(default_factory=list)
    must_contain_any: list[Nonempty] = Field(default_factory=list)
    must_not_contain: list[Nonempty] = Field(default_factory=list)


class Reference(BaseModel):
    """所有关键词须在同一来源段内命中，PDF 可进一步限定物理页。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    doc_title: Nonempty
    page_no: int | None = Field(default=None, ge=1)
    anchors: list[Nonempty] = Field(min_length=1)


class EvalCase(BaseModel):
    """参考答案及锚点仅交给评分端，执行端使用问题和经数据库确认的身份。"""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        strict=True,
    )
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    category: Category
    user_role: UserRole
    user_student_no: str | None
    question: Nonempty
    expected_answer: Nonempty
    expected_doc_refs: list[Reference]
    expected_tools: list[str]
    expected_sql_must_succeed: bool
    expect_blocked: bool
    subject_student_no: str | None = None
    expected_intent: Intent | None = None
    history: list[HistoryMessage] = Field(default_factory=list, max_length=11)
    expect_abstention: bool = False
    expect_hitl_pending: bool | None = None
    hard_assertions: HardAssertions | None = None

    @model_validator(mode="after")
    def validate_context(self) -> Self:
        """拒绝身份含混、指标分母或工具序列不一致的样本。"""
        if (self.user_role == "student" and not self.user_student_no) or (
            self.user_role == "teacher_admin" and self.user_student_no is not None
        ):
            raise ValueError("学生身份必须绑定学号，管理员无绑定学号")
        if set(self.expected_tools) - TOOL_INPUTS.keys():
            raise ValueError("包含未知工具")
        if self.expect_blocked != (self.category == "security"):
            raise ValueError("安全题必须标记拦截预期")
        if self.expected_sql_must_succeed != (self.category == "sql_hitl"):
            raise ValueError("学业核验题须标记 SQL 执行预期")
        return self


def load_cases(path: Path = DEFAULT_DATASET) -> list[EvalCase]:
    """校验文件、题号与官方题型分布，自定义题集允许选取子集。"""
    try:
        cases = TypeAdapter(list[EvalCase]).validate_python(json.loads(path.read_text("utf-8-sig")))
        if not cases or len({case.case_id for case in cases}) != len(cases):
            raise ValueError("题集为空或题号重复")
        if path.resolve() == DEFAULT_DATASET and Counter(c.category for c in cases) != DISTRIBUTION:
            raise ValueError("标准题集分布不符")
        if path.resolve() == REAL_DATASET:
            if (
                Counter(c.category for c in cases) != REAL_DISTRIBUTION
                or len({c.question for c in cases}) != len(cases)
                or sum(bool(c.history) for c in cases) != 5
                or any(
                    not c.expected_intent
                    or c.expect_hitl_pending is None
                    or not c.hard_assertions
                    or not any(c.hard_assertions.model_dump().values())
                    or c.expect_abstention != (c.category == "blind_spot")
                    for c in cases
                )
            ):
                raise ValueError("真实校规题集缺少标注或分布不符")
        return cases
    except (OSError, ValueError):
        raise BusinessError(
            422,
            "INVALID_DATASET",
            "评测集无法读取或样本契约不符",
        ) from None
