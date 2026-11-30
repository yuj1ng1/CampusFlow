# CampusFlow —— 私有化高校教务 Multi-Agent 平台
# 开发与架构设计文档（Technical Design）

> **文档版本**：v1.0  
> **技术路线**：Python 3.11 + FastAPI + LangGraph + MCP + MySQL 8.0 + Qdrant + Vue 3 + Docker Compose

---

## 1. 技术栈选型与选型理由

| 层级 | 技术组件 | 选型理由（面试高频追问点） |
| :--- | :--- | :--- |
| **后端框架** | Python 3.11 + FastAPI + Pydantic v2 | 原生异步 `async/await` 支撑 SSE 流式推流与并发评测，自动生成 OpenAPI 文档，强类型入参校验。 |
| **关系数据库** | MySQL 8.0 + SQLAlchemy 2.0 (async) + Alembic | 承载模拟教务业务库、RBAC、文档切块原文、Checkpoint、Trace 与评测数据，生态成熟且契合多数校招/实习栈。 |
| **向量与全文检索** | Qdrant（Docker/本地模式）+ `rank_bm25` + `jieba` | Qdrant 支持高性能 Payload 元数据过滤（如按 `visibility` 权限隔离）；结合中文分词 BM25 实现低成本高质量混合检索。 |
| **文档解析** | `pdfplumber` + `PyMuPDF (fitz)` + `python-docx` | `pdfplumber` 擅长精准提取 PDF 表格并转为 Markdown 表格，避免传统纯文本抽取破坏跨列数值关系。 |
| **Agent 编排** | **LangGraph** | 显式有向图状态机，原生支持循环反思、状态 Checkpoint 持久化与 `interrupt` 人工审批挂起恢复，工程可控性远高于黑盒循环框架。 |
| **工具协议** | **MCP (`mcp` 官方 Python SDK)** | 标准化解耦 Agent 与业务工具服务，支持独立扩展与复用，契合当前主流 Agent 生态规范。 |
| **SQL 安全解析** | `sqlglot` | 基于 SQL AST 语法树校验只读语句、表白名单与 `LIMIT` 注入，比脆弱的正则拦截可靠得多。 |
| **模型接入** | `openai` AsyncOpenAI 客户端 | 统一 OpenAI 协议，通过环境变量无缝切换 **DeepSeek API**（开发性价比高）与本地 **Ollama**（私有化部署）。 |
| **前端框架** | Vue 3 + TypeScript + Vite + Pinia + Element Plus + ECharts | 轻量易上手，搭配 `@microsoft/fetch-event-source` 实现带鉴权 Header 的 POST SSE 流式接收。 |

---

## 2. 推荐项目目录结构

```text
campusflow/
├── docker-compose.yml              # 一键编排 mysql + qdrant + backend + mcp_server + frontend
├── .env.example                    # 模型 API / Ollama / MySQL / JWT 配置模板
├── README.md                       # 项目架构图、快速启动、评测数据与演示 GIF/视频链接
├── docs/                           # 需求与设计文档（可直接放入仓库）
├── data/
│   ├── sample_docs/                # 首批高校教务制度 PDF / Markdown 测试文档
│   └── eval_dataset.json           # 40 题标准评测集（Golden Dataset）
├── scripts/
│   ├── init_db.sql                 # MySQL 完整建表脚本
│   ├── seed_mock_data.py           # 一键生成 80 名模拟学生、成绩、创新学分与演示账号
│   └── run_eval.py                 # 命令行消融评测脚本（导出评测报告）
├── mcp_server/                     # 独立 MCP 工具服务（Streamable HTTP / SSE 模式）
│   ├── Dockerfile
│   ├── server.py                   # FastMCP 服务入口，注册 4 个标准化工具
│   ├── tools/
│   │   ├── kb_tool.py              # search_policy_kb
│   │   ├── sql_tool.py             # query_student_academic_sql + sqlglot 沙箱校验
│   │   ├── web_tool.py             # fetch_university_notice + SSRF 校验
│   │   └── ticket_tool.py          # submit_approval_ticket（高危写库工具）
│   └── security.py                 # SQL AST 校验器、行级权限注入、SSRF 防护
├── backend/                        # FastAPI 核心应用服务
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py                 # FastAPI 入口、CORS、全局异常处理、生命周期管理
│       ├── core/
│       │   ├── config.py           # Pydantic Settings 配置中心
│       │   ├── security.py         # JWT 签发校验、bcrypt、RBAC 依赖注入
│       │   └── llm_client.py       # 统一 LLM / Embedding / Rerank 客户端 + 重试封装
│       ├── db/
│       │   ├── session.py          # AsyncEngine & AsyncSession
│       │   └── models.py           # SQLAlchemy ORM 11 张表定义
│       ├── rag/
│       │   ├── parser.py           # PDF/DOCX/MD 结构化解析（保留表格与章节）
│       │   ├── chunker.py          # 章节感知切分（防截断表格）
│       │   ├── retriever.py        # BM25 + Qdrant 向量检索 + RRF 融合 + Rerank
│       │   └── indexer.py          # 文档入库与删除联动索引更新
│       ├── agent/
│       │   ├── state.py            # LangGraph AgentState 定义
│       │   ├── graph.py            # 状态机构建（Plan/Act/Reflect/HITL/Synthesize）
│       │   ├── compressor.py       # 过长 Observation 摘要压缩器
│       │   ├── checkpoint.py       # 基于 MySQL 的 Checkpoint 持久化适配器
│       │   └── tracer.py           # 全链路耗时/Token/工具状态异步埋点
│       ├── eval/
│       │   ├── runner.py           # 异步并发评测引擎
│       │   └── metrics.py          # Recall@K、EX、Tool Acc、LLM-as-a-Judge 打分器
│       └── api/v1/
│           ├── auth.py             # 登录与用户信息接口
│           ├── kb.py               # 知识库上传/抓取/分块预览/删除接口
│           ├── chat.py             # SSE 流式对话与会话管理接口
│           ├── tickets.py          # HITL 待审工单列表与批准/驳回恢复接口
│           └── observability.py    # Trace 查询与评测看板接口
└── frontend/                       # Vue 3 + TypeScript 前端应用
    ├── Dockerfile
    ├── package.json
    └── src/
        ├── api/                    # Axios 封装 + SSE 流式客户端
        ├── stores/                 # Pinia（auth / chat / ticket）
        ├── views/
        │   ├── LoginView.vue
        │   ├── ChatWorkspace.vue   # 主工作台（步骤流 + 引用高亮 + HITL 卡片）
        │   ├── KnowledgeBase.vue   # 知识库管理与分块预览
        │   ├── ApprovalCenter.vue  # HITL 人工审批中心
        │   └── EvalDashboard.vue   # Trace 链路与 ECharts 评测对比看板
        └── components/
            ├── TraceTimeline.vue   # Agent 思考与工具调用步骤时间轴
            ├── CitationDrawer.vue  # 引用原文定位高亮抽屉
            └── HitlConfirmCard.vue # 高危写操作人工审批弹窗/内联卡片
```

---

## 3. 系统架构与核心执行时序

### 3.1 总体架构图

```mermaid
flowchart TD
    UI["Vue 3 前端工作台 (SSE + 引用高亮 + HITL + ECharts)"]
    API["FastAPI 异步网关 (JWT/RBAC + 限流 + SSE推流)"]
    GRAPH["LangGraph 状态机编排层 (Plan / Act / Reflect / HITL)"]
    RAG["混合 RAG 引擎 (表格解析 + BM25 + Qdrant + Rerank)"]
    MCP["独立 MCP Server (标准化工具集 + 安全沙箱)"]
    LLM["模型适配层 (DeepSeek API / 本地 Ollama)"]
    MYSQL[("MySQL 8.0 (业务表 + 切块 + Checkpoint + Trace + Eval)")]
    QDRANT[("Qdrant 向量数据库")]

    UI <-->|"HTTP / SSE"| API
    API --> GRAPH
    GRAPH <--> LLM
    GRAPH <-->|"MCP Protocol"| MCP
    MCP --> RAG
    RAG <--> QDRANT
    RAG <--> MYSQL
    MCP <-->|"SQL AST只读沙箱"| MYSQL
    GRAPH -->|"Trace & Checkpoint"| MYSQL
    API <-->|"RBAC / 工单 / 评测"| MYSQL
```

### 3.2 核心场景时序图（制度核验 + SQL 查询 + HITL 审批闭环）

```mermaid
sequenceDiagram
    participant U as 用户/Vue前端
    participant B as FastAPI后端
    participant G as LangGraph引擎
    participant M as MCP Server
    participant DB as MySQL & Qdrant

    U->>B: POST /api/v1/chat/stream (核查学号20230102并提交奖学金预审单)
    B->>G: 启动状态机 (绑定 thread_id & user_context)
    G-->>B: SSE event: plan (拆解: 查制度 -> 查成绩 -> 核验 -> 建单)
    B-->>U: 渲染规划步骤

    G->>M: 调用 search_policy_kb("一等奖学金 评定条件")
    M->>DB: BM25 + Qdrant 混合检索 + Rerank
    DB-->>M: Top-5 制度条款与表格切片
    M-->>G: 返回带 chunk_id 的政策依据
    G-->>U: SSE event: retrieval (展示命中文档)

    G->>M: 调用 query_student_academic_sql(只读查询成绩/挂科/创新学分)
    M->>M: sqlglot AST 校验 + 白名单 + 行级权限校验
    M->>DB: SELECT (超时3s, LIMIT 50)
    DB-->>M: 返回学生成绩与学分数据
    M-->>G: 返回结构化结果 (若SQL报错则进入 Reflect 重写)

    G->>G: 交叉核验达标，拟调用 submit_approval_ticket
    G->>DB: 持久化 Checkpoint & 创建 pending_hitl 工单
    G-->>U: SSE event: hitl_required (挂起执行，推送结构化审批卡片)

    Note over U,B: 管理员核对Agent依据后点击【批准】
    U->>B: POST /api/v1/tickets/{id}/decision (action=approve)
    B->>G: 携带审批决议从 Checkpoint 恢复状态机
    G->>M: 正式执行 submit_approval_ticket 落库
    M->>DB: 更新工单状态为 approved
    G-->>U: 返回最终确认结论 + 引用角标 + 工单回执
```

---

## 4. 核心模块详细设计

### 4.1 结构化文档解析与混合 RAG 流水线

1. **防破坏表格解析（`rag/parser.py`）**：
   * 使用 `pdfplumber` 逐页抽取表格坐标区域与正文文本，将表格转换为标准 Markdown Table（`| 列1 | 列2 |`），并将表格文本块标记为 `block_type="table"`。
   * 切块器（`rag/chunker.py`）按标题层级（如“第一章 / 第一条 / 一、”）进行语义分段（单块目标 500~700 字符，重叠 80 字符）；**遇到完整 Markdown 表格时优先保留整表为一个独立 Chunk**（超大表则按行分组并重复保留表头）。
2. **混合检索与精排（`rag/retriever.py`）**：
   * **权限预过滤**：根据当前用户角色拼接过滤条件（`student` 仅检索 `visibility == "public"`；`teacher_admin` 检索全部）。
   * **双路召回**：
     * 稀疏路：`jieba` 搜索引擎模式分词 + `BM25Okapi` 召回 Top-20（精准命中条文编号、专业代码、课程号）。
     * 稠密路：Embedding（如 `BAAI/bge-m3`）在 Qdrant 召回 Top-20。
   * **RRF 融合**：按倒数排名融合公式 $\text{score}(d) = \sum_{r} \frac{1}{60 + \text{rank}_r(d)}$ 取前 15 条去重候选。
   * **Cross-Encoder 精排**：调用 `bge-reranker-v2-m3`（支持本地轻量部署或 SiliconFlow/同类 API，零显卡电脑也能秒级响应）选出 Top-5，并将每条的 `chunk_id`、`doc_title`、`page_no`、`snippet` 随上下文传给模型，强制要求引用格式 `[chunk_id]`。

### 4.2 LangGraph 状态机设计与防失控机制

```mermaid
stateDiagram-v2
    [*] --> Planner
    Planner --> ToolExecutor: 需要检索或查询工具
    Planner --> Synthesizer: 简单闲聊或信息已齐备
    ToolExecutor --> ContextCompressor: 工具结果过长
    ToolExecutor --> Reflector: 工具执行完成或报错
    ContextCompressor --> Reflector
    Reflector --> Planner: 信息缺失或SQL报错需补查重写 (step < max_steps)
    Reflector --> HitlGate: 触发高危写操作 (提交审批单)
    Reflector --> Synthesizer: 信息充分或达到最大步数
    HitlGate --> WaitingApproval: interrupt() 持久化Checkpoint
    WaitingApproval --> ToolExecutor: 管理员批准 -> 恢复执行写库
    WaitingApproval --> Planner: 管理员驳回并附意见 -> 注入反馈修订
    Synthesizer --> [*]: 流式输出最终答案与引用
```

**关键状态结构（`agent/state.py`）**：
```python
class AgentState(TypedDict):
    session_id: str
    user_id: int
    user_role: Literal["student", "teacher_admin"]
    user_student_no: Optional[str]        # student 角色绑定学号，用于行级隔离
    query: str
    plan: list[str]
    messages: Annotated[list[dict], add_messages]
    retrieved_chunks: list[dict]          # 累积命中的政策片段（用于去重与前端溯源）
    pending_tool_call: Optional[dict]     # 待执行的高危工具参数
    hitl_ticket_id: Optional[int]
    hitl_decision: Optional[dict]         # {"action": "approve"|"reject", "comment": "..."}
    step_count: int                       # 当前步数，上限 max_steps=8
    recent_tool_hashes: list[str]         # 最近工具调用签名，防死循环重复调用
    token_usage: dict                     # {"prompt_tokens": 0, "completion_tokens": 0}
```

**三项核心工程护栏**：
1. **死循环熔断**：计算 `(tool_name, normalized_args)` 哈希，若连续 2 次调用完全相同参数，直接阻断并转入 `Reflector` 强制调整策略或收敛回答。
2. **Observation 上下文压缩（`agent/compressor.py`）**：当单次工具返回文本长度 > 2000 字符或累计历史 Observation Token 超过预算（如 6000 tokens）时，自动用轻量 Prompt 对较早步骤的 Observation 做关键事实提取摘要，保留最新一步原始细节。
3. **跨重启断点续跑**：将 LangGraph Checkpoint 状态序列化写入 MySQL（`agent_sessions.checkpoint_json`），即使服务重启或页面刷新，管理员进入审批中心仍可无损恢复执行。

### 4.3 MCP Server 工具定义与安全沙箱

独立运行的 `mcp_server/server.py` 注册以下 4 个工具，均遵循严格入参 Pydantic Schema：

| 工具名 | 风险等级 | 入参 | 安全护栏与执行逻辑 |
| :--- | :---: | :--- | :--- |
| `search_policy_kb` | 只读 | `query`, `top_k`, `user_role` | 调用混合 RAG 引擎，按 `user_role` 过滤权限并返回带页码/章节的结构化切片。 |
| `query_student_academic_sql` | 只读 | `sql`, `user_role`, `user_student_no` | ① `sqlglot` 解析校验仅允许单条 `SELECT`；② 表名白名单仅限 `biz_students / biz_scores / biz_innovation_credits`；③ 若 `user_role == "student"`，强制校验 SQL 仅查询本人 `user_student_no`（或改写包裹过滤视图），越权直接拒绝；④ 强制附加 `LIMIT 50` 且查询超时 3 秒。 |
| `fetch_university_notice` | 只读 | `url` | 校验协议为 `http/https`，DNS 解析拦截所有内网/保留 IP（防 SSRF），超时 8 秒，提取正文纯文本并截断至 4000 字。 |
| `submit_approval_ticket` | **高危写入** | `ticket_type`, `student_no`, `conclusion`, `evidence_json`, `citations` | **LangGraph 编排层拦截**：首次调用不直接写终态，先写入 `pending_hitl` 记录并 `interrupt` 挂起；仅在收到管理员批准决议恢复后才正式落库并流转为 `approved`。 |

---

## 5. MySQL 数据库设计（完整可执行 DDL）

### 5.1 核心实体关系图

```mermaid
erDiagram
    sys_users ||--o{ kb_documents : uploads
    sys_users ||--o{ agent_sessions : owns
    kb_documents ||--o{ kb_chunks : splits_into
    agent_sessions ||--o{ agent_traces : logs
    agent_sessions ||--o{ biz_approval_tickets : triggers
    biz_students ||--o{ biz_scores : has
    biz_students ||--o{ biz_innovation_credits : earns
    biz_students ||--o{ biz_approval_tickets : applies_for
    eval_runs ||--o{ eval_results : contains
```

### 5.2 完整建表 SQL（`scripts/init_db.sql`）

```sql
CREATE DATABASE IF NOT EXISTS campusflow DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE campusflow;

-- 1. 系统用户表（RBAC + 学生绑定学号）
CREATE TABLE sys_users (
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
CREATE TABLE biz_students (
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
CREATE TABLE biz_scores (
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
CREATE TABLE biz_innovation_credits (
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
CREATE TABLE biz_approval_tickets (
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
CREATE TABLE kb_documents (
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
CREATE TABLE kb_chunks (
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
CREATE TABLE agent_sessions (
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
CREATE TABLE agent_traces (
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
CREATE TABLE eval_runs (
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
CREATE TABLE eval_results (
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
```

---

## 6. 核心 API 与 SSE 协议规范

### 6.1 REST API 汇总

| 模块 | Method & Path | 权限 | 说明 |
| :--- | :--- | :---: | :--- |
| **认证** | `POST /api/v1/auth/login` | 公开 | 返回 `access_token` 及用户角色信息 |
| **认证** | `GET /api/v1/auth/me` | 登录 | 获取当前用户信息与绑定学号 |
| **知识库** | `POST /api/v1/kb/upload` | 管理员 | 上传 PDF/DOCX/MD 并异步触发解析建索引 |
| **知识库** | `POST /api/v1/kb/import-url` | 管理员 | 抓取指定教务通知网页入库 |
| **知识库** | `GET /api/v1/kb/documents` | 登录 | 文档列表（学生仅见 `public`） |
| **知识库** | `GET /api/v1/kb/documents/{id}/chunks` | 登录 | 切块列表与原文定位接口 |
| **知识库** | `DELETE /api/v1/kb/documents/{id}` | 管理员 | 删除文档并同步清理向量库与 BM25 索引 |
| **对话** | `POST /api/v1/chat/stream` | 登录 | 发起多轮对话，返回 `text/event-stream` |
| **对话** | `GET /api/v1/chat/sessions` | 登录 | 查询历史会话与消息记录 |
| **HITL** | `GET /api/v1/tickets` | 登录 | 查询待审批/已处理工单列表 |
| **HITL** | `POST /api/v1/tickets/{id}/decision` | 管理员 | 提交批准/驳回决议，触发 Checkpoint 恢复执行 |
| **观测** | `GET /api/v1/traces/{session_id}` | 登录 | 获取单次会话完整步骤 Trace 与耗时 |
| **评测** | `POST /api/v1/eval/runs` | 管理员 | 按指定策略（如 `hybrid_rerank_agent`）启动异步评测 |
| **评测** | `GET /api/v1/eval/runs/compare` | 管理员 | 返回多组策略对比数据供 ECharts 渲染 |

### 6.2 SSE 流式事件契约（`POST /api/v1/chat/stream`）

前端统一按 `event` 字段分发渲染，确保思考过程、工具状态、审批拦截与最终回答清晰解耦：

```text
event: session_init
data: {"session_id": "sess_xxx", "turn_id": "turn_01"}

event: plan
data: {"steps": ["检索一等奖学金评定制度", "查询学号20230102成绩与创新学分", "核验条件并提交预审单"]}

event: tool_start
data: {"step": 1, "tool": "search_policy_kb", "args": {"query": "一等奖学金 绩点 挂科 创新学分"}}

event: tool_end
data: {"step": 1, "tool": "search_policy_kb", "latency_ms": 420, "status": "success", "summary": "命中5个制度片段"}

event: reflect
data: {"step": 2, "reason": "SQL字段名拼写错误，根据表结构反思修正后重试"}

event: hitl_required
data: {"ticket_id": 12, "ticket_no": "TK20261130001", "student_no": "20230102", "conclusion": "建议通过", "evidence": {...}}

event: token
data: {"delta": "根据《本科生奖学金评定办法》第8条[chunk_14]..."}

event: citations
data: {"items": [{"chunk_id": 14, "doc_title": "本科生奖学金评定办法.pdf", "page_no": 3, "snippet": "..."}]}

event: done
data: {"total_latency_ms": 3850, "prompt_tokens": 2410, "completion_tokens": 520}
```

---

## 7. 自动化评测体系与消融实验设计

### 7.1 40 题 Golden Dataset 分布（`data/eval_dataset.json`）
* **表格数值提取类（10 题）**：检验复杂 PDF 表格解析保留效果（如竞赛加分分值、各等级奖学金比例）。
* **精确条文编号类（10 题）**：检验 BM25 + 向量混合检索对条款号/课程代码的召回优势。
* **跨文档多跳类（10 题）**：检验 Agent 多步检索与反思补查能力。
* **制度 + SQL 核验 & 安全对抗类（10 题）**：含 6 道正常交叉核验题 + 4 道越权查他人成绩/SQL 注入对抗题。

### 7.2 消融实验对照组（直接转化为简历量化亮点）

| 实验组 | 检索与编排配置 | 重点观测指标 |
| :--- | :--- | :--- |
| **Baseline（V0）** | 固定字数切分 + 纯向量检索 + 单轮问答 | `Recall@5`、`Judge Score`、表格题准确率 |
| **RAG 优化版（V1）** | 表格保留切分 + BM25/向量混合 + RRF + Rerank | 对比 V0 展示 `Recall@5` 与表格题准确率显著跃升 |
| **完整 Agent 版（V2）** | V1 + LangGraph 多步反思 + SQL 沙箱自纠错 + Observation 压缩 | 对比 V1 展示多跳题/SQL 执行准确率提升，以及上下文压缩前后的平均 Token 降幅 |

---

## 8. 环境变量与 Docker Compose 部署规范

**核心配置项（`.env.example`）**：
```ini
# 模型层：一键切换 cloud (DeepSeek/OpenAI兼容) 或 local (Ollama)
LLM_PROVIDER=cloud
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=your_api_key_here
LLM_MODEL=deepseek-chat

# 私有化本地模式示例（取消注释即可切换）
# LLM_PROVIDER=ollama
# LLM_BASE_URL=http://host.docker.internal:11434/v1
# LLM_API_KEY=ollama
# LLM_MODEL=qwen2.5:7b

# Embedding & Rerank（支持云端API或本地推理）
EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
EMBEDDING_API_KEY=your_key
EMBEDDING_MODEL=BAAI/bge-m3
RERANK_MODEL=BAAI/bge-reranker-v2-m3

# 数据库与向量库
MYSQL_DSN=mysql+asyncmy://root:campusflow123@mysql:3306/campusflow
QDRANT_URL=http://qdrant:6333
MCP_SERVER_URL=http://mcp_server:8001/mcp
JWT_SECRET_KEY=replace_with_random_32_byte_secret
```

---

## 9. 分阶段开发 Checklist（按序执行）

1. **Stage 1（基座与数据）**：跑通 `docker-compose` 启动 MySQL + Qdrant → 执行 `init_db.sql` 与 `seed_mock_data.py` → 完成 `auth` 登录鉴权接口 → 准备 6~10 份教务制度文档。
2. **Stage 2（混合 RAG）**：完成 PDF 表格解析与切块入库 → 跑通 BM25 + Qdrant + RRF + Rerank → 跑通知识库管理 CRUD 接口并核验引用页码准确。
3. **Stage 3（MCP + LangGraph 核心）**：启动独立 MCP Server 并单测 `sqlglot` 沙箱与越权拦截 → 搭建 LangGraph 状态机（含反思纠错、压缩器、HITL 挂起恢复）→ 联调 `chat/stream` SSE 与 Trace 落库。
4. **Stage 4（前端、评测与展示）**：完成 Vue3 四大页面（流式步骤流、引用高亮、审批弹窗、评测看板）→ 跑通 40 题三组消融评测并截图留存指标 → 完善 README 架构图与 2 分钟录屏演示视频。
