-- 建表语义以开发设计第 5.2 节为准。此脚本可重复执行。
SET NAMES utf8mb4;

CREATE DATABASE IF NOT EXISTS campusflow DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE campusflow;

-- 1. 系统用户表（RBAC + 学生绑定学号）
CREATE TABLE IF NOT EXISTS sys_users (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    username VARCHAR(64) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    display_name VARCHAR(64) NOT NULL,
    role ENUM('student', 'teacher_admin') NOT NULL DEFAULT 'student',
    student_no VARCHAR(32) NULL COMMENT 'student角色绑定的唯一学号，用于行级权限隔离',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_role_student (role, student_no)
) ENGINE=InnoDB COMMENT='系统用户与角色表';

-- 2. 模拟教务：学生基础信息表
CREATE TABLE IF NOT EXISTS biz_students (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    student_no VARCHAR(32) NOT NULL UNIQUE,
    name VARCHAR(64) NOT NULL,
    major VARCHAR(64) NOT NULL COMMENT '专业，如计算机科学与技术',
    grade INT NOT NULL COMMENT '年级，如2023',
    gpa DECIMAL(4,2) NOT NULL COMMENT '累计平均学分绩点',
    comprehensive_rank_pct DECIMAL(5,2) NOT NULL COMMENT '综合测评年级排名百分比，如8.50表示前8.5%',
    has_disciplinary_record TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否有违纪处分(0无/1有)',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_major_grade (major, grade)
) ENGINE=InnoDB COMMENT='学生基础学业表';

-- 3. 模拟教务：课程成绩表
CREATE TABLE IF NOT EXISTS biz_scores (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    student_no VARCHAR(32) NOT NULL,
    course_code VARCHAR(32) NOT NULL,
    course_name VARCHAR(128) NOT NULL,
    course_type ENUM('required', 'elective', 'practice') NOT NULL COMMENT '必修/选修/实践',
    credits DECIMAL(4,1) NOT NULL,
    score DECIMAL(5,2) NOT NULL,
    grade_point DECIMAL(4,2) NOT NULL,
    is_failed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否初修挂科',
    makeup_passed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否补考通过',
    semester VARCHAR(32) NOT NULL COMMENT '如2025-2026-1',
    INDEX idx_student_sem (student_no, semester),
    CONSTRAINT fk_scores_student FOREIGN KEY (student_no) REFERENCES biz_students(student_no)
) ENGINE=InnoDB COMMENT='学生课程成绩表';

-- 4. 模拟教务：创新创业与竞赛学分表
CREATE TABLE IF NOT EXISTS biz_innovation_credits (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    student_no VARCHAR(32) NOT NULL,
    category ENUM('competition', 'paper', 'project', 'patent') NOT NULL,
    award_level VARCHAR(64) NOT NULL COMMENT '如国家级一等奖/省级二等奖/校级',
    title VARCHAR(255) NOT NULL,
    recognized_credits DECIMAL(4,1) NOT NULL,
    verified TINYINT(1) NOT NULL DEFAULT 1,
    awarded_date DATE NOT NULL,
    INDEX idx_inno_student (student_no),
    CONSTRAINT fk_inno_student FOREIGN KEY (student_no) REFERENCES biz_students(student_no)
) ENGINE=InnoDB COMMENT='创新创业与学科竞赛认定表';

-- 5. 模拟教务：Agent 预审与 HITL 审批工单表
CREATE TABLE IF NOT EXISTS biz_approval_tickets (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    ticket_no VARCHAR(64) NOT NULL UNIQUE,
    session_id VARCHAR(64) NOT NULL,
    student_no VARCHAR(32) NOT NULL,
    ticket_type ENUM('scholarship', 'credit_recognition', 'retake_waiver', 'other') NOT NULL,
    agent_conclusion VARCHAR(64) NOT NULL COMMENT '建议通过/不符合条件/需补充材料',
    evidence_json JSON NOT NULL COMMENT 'Agent核验明细、SQL摘要与引用chunk_id列表',
    status ENUM('pending_hitl', 'approved', 'rejected') NOT NULL DEFAULT 'pending_hitl',
    reviewer_id BIGINT NULL,
    review_comment TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_status_created (status, created_at),
    INDEX idx_ticket_student (student_no)
) ENGINE=InnoDB COMMENT='HITL人工审批工单表';

-- 6. 知识库文档主表
CREATE TABLE IF NOT EXISTS kb_documents (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    title VARCHAR(255) NOT NULL,
    source_type ENUM('pdf', 'docx', 'markdown', 'web_url') NOT NULL,
    source_uri VARCHAR(512) NOT NULL COMMENT '本地存储路径或来源网页URL',
    visibility ENUM('public', 'admin_only') NOT NULL DEFAULT 'public',
    status ENUM('pending', 'indexing', 'ready', 'failed') NOT NULL DEFAULT 'pending',
    chunk_count INT NOT NULL DEFAULT 0,
    error_message TEXT NULL,
    uploaded_by BIGINT NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_visibility_status (visibility, status)
) ENGINE=InnoDB COMMENT='知识库文档元数据表';

-- 7. 知识库切块原文表（支撑BM25与前端引用精准高亮）
CREATE TABLE IF NOT EXISTS kb_chunks (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    doc_id BIGINT NOT NULL,
    chunk_index INT NOT NULL,
    section_title VARCHAR(255) NULL COMMENT '所属章节标题',
    page_no INT NULL COMMENT 'PDF页码',
    block_type ENUM('text', 'table') NOT NULL DEFAULT 'text',
    content TEXT NOT NULL,
    vector_point_id VARCHAR(64) NOT NULL COMMENT '对应Qdrant向量点UUID',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_doc_chunk (doc_id, chunk_index),
    CONSTRAINT fk_chunks_doc FOREIGN KEY (doc_id) REFERENCES kb_documents(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='文档切块与溯源原文表';

-- 8. Agent 会话与断点快照表
CREATE TABLE IF NOT EXISTS agent_sessions (
    id VARCHAR(64) PRIMARY KEY COMMENT 'UUID/thread_id',
    user_id BIGINT NOT NULL,
    title VARCHAR(255) NOT NULL DEFAULT '新对话',
    status ENUM('idle', 'running', 'waiting_hitl', 'completed', 'failed') NOT NULL DEFAULT 'idle',
    checkpoint_json LONGTEXT NULL COMMENT 'LangGraph中断恢复状态快照',
    total_prompt_tokens INT NOT NULL DEFAULT 0,
    total_completion_tokens INT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_user_updated (user_id, updated_at)
) ENGINE=InnoDB COMMENT='Agent会话与Checkpoint表';

-- 9. Agent 全链路可观测 Trace 表
CREATE TABLE IF NOT EXISTS agent_traces (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    session_id VARCHAR(64) NOT NULL,
    turn_id VARCHAR(64) NOT NULL COMMENT '单轮问答ID',
    step_index INT NOT NULL,
    node_name VARCHAR(64) NOT NULL COMMENT 'planner/tool_executor/reflector/hitl_gate/synthesizer',
    tool_name VARCHAR(64) NULL,
    input_summary JSON NULL,
    output_summary JSON NULL,
    latency_ms INT NOT NULL DEFAULT 0,
    prompt_tokens INT NOT NULL DEFAULT 0,
    completion_tokens INT NOT NULL DEFAULT 0,
    status ENUM('success', 'error', 'interrupted') NOT NULL DEFAULT 'success',
    error_detail TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_session_turn (session_id, turn_id, step_index),
    INDEX idx_created_status (created_at, status)
) ENGINE=InnoDB COMMENT='Agent执行链路可观测日志表';

-- 10. 自动化评测批次表
CREATE TABLE IF NOT EXISTS eval_runs (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    run_name VARCHAR(128) NOT NULL,
    strategy_tag VARCHAR(64) NOT NULL COMMENT 'naive_vector / hybrid_rerank / hybrid_rerank_agent',
    model_name VARCHAR(64) NOT NULL,
    dataset_size INT NOT NULL,
    recall_at_5 DECIMAL(5,4) NULL,
    tool_accuracy DECIMAL(5,4) NULL,
    sql_exec_accuracy DECIMAL(5,4) NULL,
    judge_score DECIMAL(5,2) NULL COMMENT '0-100综合正确率/忠实度得分',
    guardrail_block_rate DECIMAL(5,4) NULL,
    avg_latency_ms INT NULL,
    avg_tokens INT NULL,
    status ENUM('running', 'completed', 'failed') NOT NULL DEFAULT 'running',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB COMMENT='自动化评测任务汇总表';

-- 11. 自动化评测逐题明细表
CREATE TABLE IF NOT EXISTS eval_results (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    eval_run_id BIGINT NOT NULL,
    case_id VARCHAR(32) NOT NULL,
    category VARCHAR(32) NOT NULL COMMENT 'table_qa/clause_qa/multihop/sql_hitl/security',
    question TEXT NOT NULL,
    expected_answer TEXT NOT NULL,
    actual_answer TEXT NULL,
    retrieved_chunk_ids JSON NULL,
    hit_recall TINYINT(1) NULL,
    tool_matched TINYINT(1) NULL,
    judge_score DECIMAL(5,2) NULL,
    judge_reason TEXT NULL,
    latency_ms INT NOT NULL DEFAULT 0,
    total_tokens INT NOT NULL DEFAULT 0,
    INDEX idx_run_cat (eval_run_id, category),
    CONSTRAINT fk_eval_res_run FOREIGN KEY (eval_run_id) REFERENCES eval_runs(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='评测逐题结果明细表';
