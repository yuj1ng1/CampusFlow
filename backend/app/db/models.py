"""按设计第 5.2 节定义 MySQL 业务表与平台表。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.mysql import DECIMAL, ENUM, JSON, LONGTEXT, TINYINT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import FetchedValue

UserRole = Literal["student", "teacher_admin"]


class Base(DeclarativeBase):
    """收集与 MySQL 建表脚本对应的模型元数据。"""


class SysUser(Base):
    """保存认证所需的密码哈希、角色和学生学号绑定。"""

    __tablename__ = "sys_users"
    __table_args__ = (
        Index("idx_role_student", "role", "student_no"),
        {"mysql_engine": "InnoDB", "comment": "系统用户与角色表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(64))
    role: Mapped[UserRole] = mapped_column(
        ENUM("student", "teacher_admin"),
        server_default=text("'student'"),
    )
    student_no: Mapped[str | None] = mapped_column(
        String(32),
        comment="student角色绑定的唯一学号，用于行级权限隔离",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class BizStudent(Base):
    """保存学生所属专业、年级和奖学金预审所需的学业摘要。"""

    __tablename__ = "biz_students"
    __table_args__ = (
        Index("idx_major_grade", "major", "grade"),
        {"mysql_engine": "InnoDB", "comment": "学生基础学业表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    student_no: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    major: Mapped[str] = mapped_column(String(64), comment="专业，如计算机科学与技术")
    grade: Mapped[int] = mapped_column(Integer, comment="年级，如2023")
    gpa: Mapped[Decimal] = mapped_column(DECIMAL(4, 2), comment="累计平均学分绩点")
    comprehensive_rank_pct: Mapped[Decimal] = mapped_column(
        DECIMAL(5, 2),
        comment="综合测评年级排名百分比，如8.50表示前8.5%",
    )
    has_disciplinary_record: Mapped[int] = mapped_column(
        TINYINT(1),
        server_default=text("0"),
        comment="是否有违纪处分(0无/1有)",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class BizScore(Base):
    """记录原始课程成绩和补考状态，保留初修挂科事实。"""

    __tablename__ = "biz_scores"
    __table_args__ = (
        Index("idx_student_sem", "student_no", "semester"),
        {"mysql_engine": "InnoDB", "comment": "学生课程成绩表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    student_no: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("biz_students.student_no", name="fk_scores_student"),
    )
    course_code: Mapped[str] = mapped_column(String(32))
    course_name: Mapped[str] = mapped_column(String(128))
    course_type: Mapped[str] = mapped_column(
        ENUM("required", "elective", "practice"),
        comment="必修/选修/实践",
    )
    credits: Mapped[Decimal] = mapped_column(DECIMAL(4, 1))
    score: Mapped[Decimal] = mapped_column(DECIMAL(5, 2))
    grade_point: Mapped[Decimal] = mapped_column(DECIMAL(4, 2))
    is_failed: Mapped[int] = mapped_column(
        TINYINT(1),
        server_default=text("0"),
        comment="是否初修挂科",
    )
    makeup_passed: Mapped[int] = mapped_column(
        TINYINT(1),
        server_default=text("0"),
        comment="是否补考通过",
    )
    semester: Mapped[str] = mapped_column(String(32), comment="如2025-2026-1")


class BizInnovationCredit(Base):
    """记录创新成果、认定学分及其审核状态。"""

    __tablename__ = "biz_innovation_credits"
    __table_args__ = (
        Index("idx_inno_student", "student_no"),
        {"mysql_engine": "InnoDB", "comment": "创新创业与学科竞赛认定表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    student_no: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("biz_students.student_no", name="fk_inno_student"),
    )
    category: Mapped[str] = mapped_column(ENUM("competition", "paper", "project", "patent"))
    award_level: Mapped[str] = mapped_column(
        String(64),
        comment="如国家级一等奖/省级二等奖/校级",
    )
    title: Mapped[str] = mapped_column(String(255))
    recognized_credits: Mapped[Decimal] = mapped_column(DECIMAL(4, 1))
    verified: Mapped[int] = mapped_column(TINYINT(1), server_default=text("1"))
    awarded_date: Mapped[date] = mapped_column(Date)


class BizApprovalTicket(Base):
    """预留预审依据、人工决议和工单状态的持久化结构。"""

    __tablename__ = "biz_approval_tickets"
    __table_args__ = (
        Index("idx_status_created", "status", "created_at"),
        Index("idx_ticket_student", "student_no"),
        {"mysql_engine": "InnoDB", "comment": "HITL人工审批工单表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(64), unique=True)
    session_id: Mapped[str] = mapped_column(String(64))
    student_no: Mapped[str] = mapped_column(String(32))
    ticket_type: Mapped[str] = mapped_column(
        ENUM("scholarship", "credit_recognition", "retake_waiver", "other"),
    )
    agent_conclusion: Mapped[str] = mapped_column(
        String(64),
        comment="建议通过/不符合条件/需补充材料",
    )
    evidence_json: Mapped[dict[str, Any]] = mapped_column(
        JSON(none_as_null=True),
        comment="Agent核验明细、SQL摘要与引用chunk_id列表",
    )
    status: Mapped[str] = mapped_column(
        ENUM("pending_hitl", "approved", "rejected"),
        server_default=text("'pending_hitl'"),
    )
    reviewer_id: Mapped[int | None] = mapped_column(BigInteger)
    review_comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))
    # MySQL 的 ON UPDATE 由 DDL 执行，FetchedValue 提示 ORM 回读。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        server_onupdate=FetchedValue(),
    )


class KbDocument(Base):
    """预留知识库文档来源、可见范围和索引状态。"""

    __tablename__ = "kb_documents"
    __table_args__ = (
        Index("idx_visibility_status", "visibility", "status"),
        {"mysql_engine": "InnoDB", "comment": "知识库文档元数据表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(ENUM("pdf", "docx", "markdown", "web_url"))
    source_uri: Mapped[str] = mapped_column(String(512), comment="本地存储路径或来源网页URL")
    visibility: Mapped[str] = mapped_column(
        ENUM("public", "admin_only"),
        server_default=text("'public'"),
    )
    status: Mapped[str] = mapped_column(
        ENUM("pending", "indexing", "ready", "failed"),
        server_default=text("'pending'"),
    )
    chunk_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    error_message: Mapped[str | None] = mapped_column(Text)
    uploaded_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        server_onupdate=FetchedValue(),
    )


class KbChunk(Base):
    """预留文档切块原文、页码与向量点关联。"""

    __tablename__ = "kb_chunks"
    __table_args__ = (
        Index("idx_doc_chunk", "doc_id", "chunk_index"),
        {"mysql_engine": "InnoDB", "comment": "文档切块与溯源原文表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("kb_documents.id", name="fk_chunks_doc", ondelete="CASCADE"),
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    section_title: Mapped[str | None] = mapped_column(String(255), comment="所属章节标题")
    page_no: Mapped[int | None] = mapped_column(Integer, comment="PDF页码")
    block_type: Mapped[str] = mapped_column(ENUM("text", "table"), server_default=text("'text'"))
    content: Mapped[str] = mapped_column(Text)
    vector_point_id: Mapped[str] = mapped_column(String(64), comment="对应Qdrant向量点UUID")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class AgentSession(Base):
    """预留会话状态、用户归属和断点恢复快照。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("idx_user_updated", "user_id", "updated_at"),
        {"mysql_engine": "InnoDB", "comment": "Agent会话与Checkpoint表"},
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="UUID/thread_id")
    user_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(255), server_default=text("'新对话'"))
    status: Mapped[str] = mapped_column(
        ENUM("idle", "running", "waiting_hitl", "completed", "failed"),
        server_default=text("'idle'"),
    )
    checkpoint_json: Mapped[str | None] = mapped_column(
        LONGTEXT,
        comment="LangGraph中断恢复状态快照",
    )
    total_prompt_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    total_completion_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        server_onupdate=FetchedValue(),
    )


class AgentTrace(Base):
    """预留会话单步的工具摘要、耗时和 Token 统计。"""

    __tablename__ = "agent_traces"
    __table_args__ = (
        Index("idx_session_turn", "session_id", "turn_id", "step_index"),
        Index("idx_created_status", "created_at", "status"),
        {"mysql_engine": "InnoDB", "comment": "Agent执行链路可观测日志表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(64))
    turn_id: Mapped[str] = mapped_column(String(64), comment="单轮问答ID")
    step_index: Mapped[int] = mapped_column(Integer)
    node_name: Mapped[str] = mapped_column(
        String(64),
        comment="planner/tool_executor/reflector/hitl_gate/synthesizer",
    )
    tool_name: Mapped[str | None] = mapped_column(String(64))
    input_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    output_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    latency_ms: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    prompt_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    status: Mapped[str] = mapped_column(
        ENUM("success", "error", "interrupted"),
        server_default=text("'success'"),
    )
    error_detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class EvalRun(Base):
    """预留自动化评测批次的配置与汇总指标。"""

    __tablename__ = "eval_runs"
    __table_args__ = {"mysql_engine": "InnoDB", "comment": "自动化评测任务汇总表"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_name: Mapped[str] = mapped_column(String(128))
    strategy_tag: Mapped[str] = mapped_column(
        String(64),
        comment="naive_vector / hybrid_rerank / hybrid_rerank_agent",
    )
    model_name: Mapped[str] = mapped_column(String(64))
    dataset_size: Mapped[int] = mapped_column(Integer)
    recall_at_5: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 4))
    tool_accuracy: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 4))
    sql_exec_accuracy: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 4))
    judge_score: Mapped[Decimal | None] = mapped_column(
        DECIMAL(5, 2),
        comment="0-100综合正确率/忠实度得分",
    )
    guardrail_block_rate: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 4))
    avg_latency_ms: Mapped[int | None] = mapped_column(Integer)
    avg_tokens: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        ENUM("running", "completed", "failed"),
        server_default=text("'running'"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class EvalResult(Base):
    """预留评测逐题答案、召回指标与评分理由。"""

    __tablename__ = "eval_results"
    __table_args__ = (
        Index("idx_run_cat", "eval_run_id", "category"),
        {"mysql_engine": "InnoDB", "comment": "评测逐题结果明细表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    eval_run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("eval_runs.id", name="fk_eval_res_run", ondelete="CASCADE"),
    )
    case_id: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(
        String(32),
        comment="table_qa/clause_qa/multihop/sql_hitl/security",
    )
    question: Mapped[str] = mapped_column(Text)
    expected_answer: Mapped[str] = mapped_column(Text)
    actual_answer: Mapped[str | None] = mapped_column(Text)
    retrieved_chunk_ids: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))
    hit_recall: Mapped[int | None] = mapped_column(TINYINT(1))
    tool_matched: Mapped[int | None] = mapped_column(TINYINT(1))
    judge_score: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 2))
    judge_reason: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    total_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
