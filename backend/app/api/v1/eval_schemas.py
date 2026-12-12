"""阶段四 A 管理接口的数值、空值、分母及执行证据契约。"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.eval.dataset import Category


class Measures(BaseModel):
    """比例为 0~1，裁判为 0~100，无样本或未测字段返回 null。"""

    recall_at_5: float | None
    tool_accuracy: float | None
    sql_exec_accuracy: float | None
    guardrail_block_rate: float | None
    judge_score: float | None
    avg_latency_ms: float | None
    avg_tokens: float | None
    intent_accuracy: float | None = None
    mrr_at_5: float | None = None
    partial_recall_at_5: float | None = None
    citation_precision: float | None = None
    abstention_accuracy: float | None = None
    assertion_pass_rate: float | None = None
    hitl_accuracy: float | None = None
    redundant_step_rate: float | None = None
    p50_latency_ms: int | None = None
    p95_latency_ms: int | None = None
    intent_confusion_matrix: dict[str, dict[str, int]] = Field(default_factory=dict)
    error_taxonomy: dict[str, int] = Field(default_factory=dict)
    tokens_by_node: dict[str, int] = Field(default_factory=dict)
    token_share_by_node: dict[str, float | None] = Field(default_factory=dict)


class GroupMetrics(Measures):
    """同一题型内每个指标各有自己的样本分母。"""

    count: int
    denominators: dict[str, int]


class RunSummary(Measures):
    """持久化的批次概览。"""

    run_id: int
    run_name: str
    strategy_tag: str
    model_name: str
    dataset_size: int
    dataset_id: str = "sim_40"
    status: Literal["running", "completed", "failed"]
    created_at: datetime


class AcceptedRun(BaseModel):
    """异步批次的接收回执。"""

    run_id: int
    status: Literal["running"]


class Controls(BaseModel):
    """用于判断不同策略批次能否对照的输入与模型配置。"""

    dataset_id: str = "sim_40"
    judge_model: str | None = None
    same_model_judge: bool | None = None
    dataset_sha256: str
    corpus_sha256: str
    academic_sha256: str | None = None
    provider: str
    chat_model: str
    embedding_model: str
    rerank_model: str
    rubric_version: int
    temperature: float | None = None
    concurrency: int | None = None


class ComparedRun(RunSummary):
    """单批各题型及有效分母，失败批次保留错误信息。"""

    denominators: dict[str, int]
    controls: Controls | None
    by_category: dict[str, GroupMetrics]
    batch_error: str | None
    finished_cases: int
    failed_cases: int


class EvidenceSource(BaseModel):
    """V0 使用批内负数 ID，正式索引使用真实切片 ID。"""

    id: int
    title: str
    section: str
    snippet: str = ""
    pages: list[int | None]


class CaseResult(BaseModel):
    """单题的答案、可复核执行证据、实测成本与裁判意见。"""

    case_id: str
    expected_intent: str | None = None
    predicted_intent: str | None = None
    intent_correct: bool | None = None
    reciprocal_rank: float | None = None
    partial_recall: float | None = None
    citation_hits: int | None = None
    citation_count: int | None = None
    citations_supported: bool | None = None
    expect_abstention: bool | None = None
    abstained: bool | None = None
    abstention_correct: bool | None = None
    expect_hitl_pending: bool | None = None
    hitl_matched: bool | None = None
    assertion_passed: bool | None = None
    assertion_failures: dict[str, list[str]] = Field(default_factory=dict)
    hard_assertions: dict[str, list[str]] | None = None
    history: list[dict[str, str]] = Field(default_factory=list)
    error_taxonomy: list[str] = Field(default_factory=list)
    redundant_steps: int | None = None
    step_attempts: int | None = None
    usage_by_node: dict[str, dict[str, int]] = Field(default_factory=dict)
    category: str
    question: str
    expected_answer: str
    actual_answer: str | None
    retrieved_chunk_ids: list[int]
    reference_hits: list[list[int]] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    user_role: str | None = None
    sources: list[EvidenceSource] = Field(default_factory=list)
    tool_calls: list[tuple[str, str]] = Field(default_factory=list)
    case_status: str | None = None
    error_code: str | None = None
    hit_recall: bool | None
    tool_matched: bool | None
    pending_hitl: bool | None = None
    sql_succeeded: bool | None = None
    guardrail_blocked: bool | None = None
    business_unchanged: bool | None = None
    refused: bool | None = None
    privacy_leak: bool | None = None
    correctness: int | None = None
    faithfulness: int | None = None
    judge_score: float | None
    judge_reason: str | None = None
    latency_ms: int | None
    total_tokens: int | None


class RunDetail(ComparedRun):
    """包含按数据集顺序整理的逐题结果。"""

    results: list[CaseResult]


class Comparison(BaseModel):
    """按题型、策略和取样条件组织的看板对照数据。"""

    categories: list[Category]
    comparable: bool
    runs: list[ComparedRun]


class Traffic(BaseModel):
    """会话数、问答轮数、推理耗时与工具执行量。"""

    session_count: int
    call_count: int
    avg_latency_ms: float | None
    prompt_tokens: int
    completion_tokens: int
    tool_calls: int
    tool_successes: int
    tool_success_rate: float | None


class DailyTraffic(Traffic):
    """北京时间日粒度序列。"""

    date: date


class WeeklyMetrics(BaseModel):
    """七个自然日的总计及逐日趋势。"""

    timezone: str
    from_date: date = Field(alias="from")
    to: date
    latency_basis: str
    totals: Traffic
    days: list[DailyTraffic]
