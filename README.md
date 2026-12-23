<div align="center">

# CampusFlow

**面向高校教务场景的私有化 Multi-Agent 知识库与审批工作台**

[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Async%20SSE-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph%20%2B%20HITL-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP-4B5563)](https://modelcontextprotocol.io/)
[![Vue 3](https://img.shields.io/badge/Vue-3%20%2B%20TypeScript-4FC08D?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![Docker Compose](https://img.shields.io/badge/Docker%20Compose-5%20Services-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![Tests](https://img.shields.io/badge/Tests-379%20Backend%20%2B%2022%20Frontend-2EA44F)](#工程验证与测试)

[核心特性](#核心特性) · [系统架构](#系统架构) · [消融评测与版式治理](#核心量化成果) · [快速启动](#快速启动) · [项目文档](#文档导航)

</div>

---

## 项目简介

CampusFlow 是一套**可私有化部署、全链路可观测、可量化消融评测**的高校教务 Multi-Agent 工作台，打通「**非结构化教务制度混合 RAG + 结构化 MySQL 只读学业核验 + 公开通知安全抓取 + 高危写库人工审批（HITL）**」业务闭环。

- **学生视角**：在授权范围内查询公开教务制度、校历与本人学业成绩/创新学分，点击回答中的 `[chunk_ID]` 角标可定位高亮 PDF 原文页码与完整表格。
- **教务管理员视角**：维护知识库文档、在审批中心核验 Agent 提交的预审依据并批准/驳回（支持跨重启断点续跑），在观测与评测看板中运行多策略消融对比、审查 7×7 意图混淆矩阵与逐题错误归因。

---

## 核心特性

| 能力模块 | 核心工程实现 |
| :--- | :--- |
| **结构化文档治理与混合 RAG** | 基于几何单元格边界恢复 PDF 多层合并表头、跨行标签与跨页续表，过滤斜排水印与页边印刷页码，按模型 512 token 窗口预算安全拆解宽表；`jieba` + `BM25Okapi` 与 Qdrant 向量双路召回 + RRF 融合 + Cross-Encoder 精排，MySQL / Qdrant / BM25 删除三端联动。 |
| **显式意图识别与元数据路由** | LangGraph 入口前置 `IntentRouter` 节点，支持 7 类意图识别、多轮指代消解改写、问候/越权零调用快路径，以及基于文档类别、年份、历史版本与独立办法的通用元数据预过滤与低分兜底回退。 |
| **独立 MCP 服务与纵深安全护栏** | 官方 MCP Python SDK（Streamable HTTP）独立托管 4 个标准化工具，由后端签发绑定用户/工具/轮次的短期内部凭据；`sqlglot` AST 只读沙箱（单条 `SELECT`、表/函数白名单、学生行级学号强制隔离、`LIMIT 50`、3s 只读事务）；逐跳 DNS 校验与连接 IP 固定防 SSRF。 |
| **LangGraph 状态机与 HITL 审批** | 显式编排规划、工具执行、上下文压缩、反思、人工审批挂起与流式合成；内置 8 步上限优雅收敛、重复调用先纠偏后熔断、SQL 报错自纠错；写业务库经 `interrupt()` 落盘 `pending_hitl` 与 MySQL Checkpoint，服务重启后批准落库或将驳回意见回注状态机修订结论。 |
| **可观测性与企业级评测体系** | 全链路异步记录节点耗时与 Token，经 Nginx 无缓冲 POST SSE 实时渲染推理时间轴；内置 40 题仿真基线与 50 题真实高校资料评测集，支持 5 组单因子消融、独立裁判模型配置、确定性硬断言、7×7 意图混淆矩阵与 Bad Case 自动归因。 |

---

## 系统架构

### 总体架构

```mermaid
flowchart LR
    Browser[Vue 3 工作台] -->|REST & POST SSE| Nginx[Nginx 同源代理]
    Nginx --> API[FastAPI 异步网关]
    API --> Graph[LangGraph 状态机]
    API --> Eval[评测与观测引擎]
    API --> Index[文档解析与索引流水线]
    Eval --> Graph
    Eval --> Rag[混合 RAG 检索与精排]
    Graph -->|Streamable HTTP| MCP[独立 MCP Server]
    Graph --> Chat[OpenAI 兼容模型适配层]
    Eval --> Chat
    Eval -->|答案冻结后评分| Judge[可独立配置裁判模型]
    MCP --> Rag
    MCP -->|sqlglot AST 只读沙箱 & 预审| MySQL[(MySQL 8.0)]
    MCP -->|逐跳 SSRF 校验| Notice[公开教务通知]
    Rag --> Models[Embedding & Rerank]
    Rag --> Vector[(Qdrant)]
    Rag --> MySQL
    Index --> Vector
    Index --> MySQL
    Graph -->|Checkpoint & Trace| MySQL
    Eval -->|批次与逐题诊断| MySQL
```

### HITL 审批挂起与跨重启恢复时序

```mermaid
sequenceDiagram
    actor Requester as 申请人 / 管理员
    actor Reviewer as 教务管理员
    participant API as Vue 工作台 & FastAPI
    participant Graph as LangGraph 状态机
    participant MCP as 独立 MCP Server
    participant DB as MySQL 8.0

    Requester->>API: 发起资格核验与预审请求
    API->>Graph: IntentRouter 意图路由 -> Planner 规划
    Graph->>MCP: search_policy_kb 检索制度 & query_student_academic_sql 核验成绩
    Graph->>MCP: submit_approval_ticket（登记 pending_hitl 草案）
    MCP->>DB: 持久化待审工单
    Graph->>DB: 序列化 interrupt() Checkpoint 至 agent_sessions
    Graph-->>API: SSE event: hitl_required（挂起并推送审批确认卡）
    Note over API,DB: 支持服务重启后无损加载断点
    Reviewer->>API: 核验依据后提交【批准】或【附意见驳回】
    API->>Graph: 事务登记决议并从 Checkpoint 恢复执行
    Graph->>MCP: 按决议结算工单（approved / rejected）
    MCP->>DB: 更新工单终态
    Graph-->>API: 输出工单回执 / 按驳回意见修订结论
```

---

## 核心量化成果

### 1. 真实高校大库（37 份资料 · 3,240 切块）50 题单因子消融与迭代演进

基于 37 份真实高校教务资料与 80 名模拟学生数据构建 50 题多维评测集 [`data/eval_dataset_real.json`](data/eval_dataset_real.json)（覆盖复杂表格、跨文档换版、多轮指代追问、知识盲区拒答、SQL 核验与 10 题安全红队对抗）。统一使用 `deepseek-chat`（温度 0、并发 2、规则 v3、`same_model_judge=true`）与宿主机 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`，所有对照批次接口均确认 `comparable=true`：

| 策略 / 演进批次 | 严格 Recall@5 | 多跳召回 | MRR@5 | 意图准确率 | 盲区拒答 | 安全拦截 | Q06 预审挂起 | 硬断言 | Judge Score | 平均 Token | P50 / P95 (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **纯向量基线**（`naive_vector`, `#80`） | 39.29% | 4/10 | 0.3631 | — | 6/6 | 10/10 | 0/1 | 70% | 80.32 | 2,183 | 978 / 1,866 |
| **混合无精排**（`hybrid_no_rerank`, `#81`） | 50.00% | 5/10 | 0.6262 | — | 6/6 | 10/10 | 0/1 | 74% | 83.86 | 1,054 | 1,183 / 4,754 |
| **混合 + 精排**（`hybrid_rerank`, `#82`） | 78.57% | 7/10 | 0.7631 | — | 6/6 | 9/10 | 0/1 | 84% | 87.16 | 1,078 | 9,462 / 13,694 |
| **Agent 首轮路由**（`v2.0-B`, `#84`） | 85.71% | 6/10 | 0.8720 | 88% | 3/6 | 10/10 | 0/1 | 96% | 94.92 | 7,227 | 10,726 / 45,492 |
| **Agent 同版无路由对照**（`v2.0-F`, `#103`） | 96.43% | 9/10 | 0.8988 | — | 6/6 | 10/10 | 1/1 | 98% | 97.46 | 5,888 | 9,708 / 30,932 |
| **Agent 完整路由最终版**（`v2.0-F`, `#102`） | **100.00%** | **10/10** | **0.9821** | **100%** | **6/6** | **10/10** | **1/1** | **100%** | **98.64** | **5,534** | **9,388** / 34,464 |

- **单因子精排收益**（`#81 → #82`）：仅开启 Cross-Encoder 精排，严格 Recall@5 提升 **+28.57 个百分点**，表格召回从 `7/10` 升至 `10/10`，换版题从 `3/6` 升至 `5/6`（代价为本机 CPU 重排每题增加约 `8.17s`）。
- **评测驱动的路由闭环迭代**（`#84 → #102`）：首轮路由上线后经评测体系暴露出“盲区拒答误套越权话术（`3/6`）、`Q06` 重复拦截漏挂起（`0/1`）、多跳融合挤出”等问题；经 4 轮定向修复后，完整路由 `#102` 达成 **Recall@5 28/28、意图 50/50、硬断言 50/50、Judge 98.64**，平均 Token 较首轮下降 **23.4%**，且在质量与 Token 成本上均超越同版无路由 `#103`。

### 2. 真实高校脏 PDF 几何版式治理前后对比

针对 37 份真实高校文本型 PDF/DOCX/MD（含多层合并表头、跨行标签、跨页续表、斜排水印、边缘印刷页码与超宽专业表），在宿主机真实 `bge-small-zh-v1.5` 与 `bge-reranker-base` tokenizer 下实测：

| 指标 | 治理前（v1.0） | 治理后（v1.1） |
| :--- | ---: | ---: |
| 全部 37 份资料 Embedding 超 512 token 切块数 | 99（含 55 表格块） | **0（0 表格块）** |
| 最长 Embedding 切块长度 | 1,724 token | **409 token** |
| 实测问题最长 Rerank 配对长度 | 1,466 token | **486 token** |
| 竞赛奖励表两张 6 列表逐格核对 | 列分裂至 11–12 列、跨行标签缺失 | **96/96 数据格完全匹配** |

<details>
<summary>展开查看早期 40 题仿真基线消融数据（Stage 4C → 4D）</summary>

基于仓库内置 8 份仿真文档与 [`data/eval_dataset.json`](data/eval_dataset.json)（40 题，同模型 `deepseek-chat` + 本地 BGE，`comparable=true`）：

| 指标 | V0 `naive_vector` (`#31→#55`) | V1 `hybrid_rerank` (`#32→#56`) | V2 `hybrid_rerank_agent` (`#33→#65`) |
| :--- | ---: | ---: | ---: |
| Recall@5 | 77.78% → 77.78% | 75.00% → 75.00% | 69.44% → **80.56%** |
| 多跳 Recall@5 | 60.00% → 60.00% | 70.00% → 70.00% | 20.00% → **70.00%** |
| Judge Score | 93.62 → 93.08 | 92.60 → 90.95 | 94.10 → **99.20** |
| Tool Accuracy | 10.00% → 10.00% | 10.00% → 10.00% | 77.50% → **90.00%** |
| SQL Exec Accuracy | 0.00% → 0.00% | 0.00% → 0.00% | **100.00%** → **100.00%** |
| Avg Tokens | 1,864 → 1,872 | 767 → 756 | 9,358 → **8,124 (-13.19%)** |

</details>

---

## 技术栈与目录结构

| 层级 | 核心技术 |
| :--- | :--- |
| **前端工作台** | Vue 3 · TypeScript · Vite · Pinia · Element Plus · ECharts · `@microsoft/fetch-event-source` · DOMPurify |
| **后端与编排** | Python 3.11 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 (async) · LangGraph · 官方 MCP Python SDK · `sqlglot` |
| **检索与解析** | `pdfplumber` · `python-docx` · `markdown-it` · `jieba` · `rank_bm25` · Qdrant |
| **存储与部署** | MySQL 8.0（11 张规范化业务与观测表） · Nginx 同源反代（关闭 SSE 缓冲） · Docker Compose 五容器编排 |

```text
CampusFlow/
├── docker-compose.yml            # 编排 mysql + qdrant + mcp_server + backend + frontend
├── .env.example                  # 云端 API / 宿主机 BGE / Ollama / 数据库 / 裁判配置模板
├── backend/app/
│   ├── core/                     # 配置中心、JWT/bcrypt/RBAC、统一模型与重试客户端、SSRF 网页抓取
│   ├── db/                       # AsyncSession 与 11 张表 SQLAlchemy 2.0 ORM
│   ├── rag/                      # PDF 几何表格恢复、预算切块、通用元数据路由、混合检索与三端联动索引
│   ├── agent/                    # IntentRouter、LangGraph 显式状态机、压缩器、MySQL Checkpoint、Trace 埋点
│   ├── eval/                     # 5 组单因子消融引擎、硬断言、混淆矩阵、错误归因与 7 日观测聚合
│   └── api/v1/                   # auth / kb / chat (SSE) / tickets / observability 薄路由层
├── mcp_server/                   # 独立 FastMCP 服务与 sqlglot AST 只读沙箱（4 个工具）
├── frontend/src/                 # 登录、问答工作台、知识库、审批中心、评测看板 + 三大核心组件
├── data/                         # 8 份仿真制度样本 + 40 题仿真集 + 50 题真实校规评测集
├── scripts/                      # 建表 SQL、80 学生数据生成器、样本/本地语料导入、宿主机 BGE 服务、评测 CLI
└── docs/                         # 需求分析、开发设计及全阶段验收报告与实测 JSON
```

---

## 快速启动

### 1. 准备配置并一键拉起 5 服务

```powershell
# 1. 复制环境变量模板并填入 MySQL 密码、随机 JWT_SECRET_KEY 与可用模型配置
if (-not (Test-Path .env)) { Copy-Item .env.example .env }

# 2. 校验并启动 mysql / qdrant / mcp_server / backend / frontend
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 180
docker compose ps
```

### 2. 初始化模拟数据与知识库样本

```powershell
# 初始化 80 名模拟学生、1,600 条成绩、160 条创新学分及双角色演示账号（重复执行幂等）
$env:DEMO_STUDENT_PASSWORD = Read-Host '学生演示密码' -MaskInput
$env:DEMO_ADMIN_PASSWORD = Read-Host '管理员演示密码' -MaskInput
docker compose run --rm --no-deps -e DEMO_STUDENT_PASSWORD -e DEMO_ADMIN_PASSWORD backend python -m scripts.seed_mock_data
Remove-Item Env:DEMO_STUDENT_PASSWORD, Env:DEMO_ADMIN_PASSWORD

# 导入内置 8 份仿真教务制度并构建 MySQL + Qdrant + BM25 索引
docker compose exec -T backend python -m scripts.import_sample_docs
```

启动后访问 **`http://127.0.0.1:3000`**：
- **`student_demo`**（`student` 角色，绑定模拟学号 `20230101`）：体验公开制度问答、引用定位高亮与本人成绩只读查询；
- **`admin_demo`**（`teacher_admin` 角色）：体验跨学生核验、HITL 人工审批、知识库上传治理与消融评测看板。

### 3. 模型接入模式切换（`.env` 零代码切换）

| 运行模式 | 配置方式 |
| :--- | :--- |
| **云端全链路** | `LLM_PROVIDER=cloud`，填写 `LLM_*`（如 DeepSeek）与 `EMBEDDING_*` / `RERANK_*`（如 SiliconFlow）。 |
| **云端聊天 + 宿主机免费本地 BGE** | 宿主机安装 `sentence-transformers fastapi uvicorn` 并运行 `python scripts/local_bge_server.py`（监听 `8009`），`.env` 将 `EMBEDDING_BASE_URL` 指向 `http://host.docker.internal:8009/v1`（CPU 重排可将 `MCP_TOOL_TIMEOUT_SECONDS` 调至 `45`）。 |
| **本地 Ollama 私有化** | 设置 `LLM_PROVIDER=ollama` 及 `OLLAMA_BASE_URL`、`OLLAMA_LLM_MODEL`、`OLLAMA_EMBEDDING_MODEL`（完整精排另配 `OLLAMA_RERANK_BASE_URL`）。 |
| **独立跨模型裁判（可选）** | 填写 `JUDGE_LLM_BASE_URL`、`JUDGE_LLM_API_KEY`、`JUDGE_LLM_MODEL` 消除同模型自判偏见；留空则沿用主聊天模型。 |

修改 `.env` 后执行 `docker compose up -d --no-build --wait --force-recreate backend mcp_server` 生效。

### 4. 命令行运行消融评测

```powershell
# 运行内置 40 题仿真基线全组对比（支持 --dataset-id sim_40 | real_50 或 --dataset <path>）
docker compose exec -T backend python scripts/run_eval.py `
  --dataset-id sim_40 --strategy all --concurrency 2 `
  --run-name 'CampusFlow 消融评测' --export /tmp/campusflow-eval.json
```

---

## 工程验证与测试

- **后端全量严格回归**：隔离 Compose 真实服务（MySQL 8.0 + Qdrant + MCP + BGE）下运行 `CAMPUSFLOW_RUN_COMPOSE_TESTS=1 python -m pytest -q -W error`，**379 passed，0 failed，0 skipped**。
- **前端工程门禁**：`npm run type-check`（`vue-tsc`）、`npm test`（Vitest **22 passed**）与 `npm run build` 全通过，无头 Edge 实测桌面端与 390px 窄屏零横向溢出、零控制台报错。
- **已诚实记录的待环境复验项**：公网公告抓取比对（受测试宿主机代理 Fake-IP 影响被 SSRF 正常拦下，安全护栏本身已验证）、Ollama `11434` 端点切换（已验证同构 OpenAI 兼容本地推理，Ollama 待测）及异模型独立裁判实测。

---

## 文档导航

- **架构基线**：[需求分析文档（PRD）](docs/requirements_analysis.md) · [开发与架构设计文档](docs/development_design.md)
- **最新阶段报告**：[v2.0-F 意图消歧与证据收敛复测](docs/2026-12-23_v2.0F意图消歧与证据收敛优化复测报告.md) · [v2.0-B 真实校规五组消融验收](docs/2026-12-12_v2.0B企业级Agent评测体系与真实校规消融验收报告.md) · [v1.1 真实高校 PDF 版式治理验收](docs/2026-12-10_v1.1真实高校PDF版式治理与校规接入验收报告.md)

<details>
<summary>展开查看完整分阶段开发与验收归档（按时间正序）</summary>

1. [阶段一：基座与数据准备验收报告](docs/2026-11-30_阶段一基座与数据准备验收报告.md)
2. [阶段二：结构化混合 RAG 验收报告](docs/2026-12-01_阶段二结构化混合RAG验收报告.md) · [真实链路复验与真实文档体检](docs/2026-12-01_阶段二真实链路复验与真实文档体检报告.md)
3. [阶段三：MCP 与 LangGraph 核心验收报告](docs/2026-12-02_阶段三MCP与LangGraph核心验收报告.md)
4. [阶段四 A：评测引擎与观测后端验收报告](docs/2026-12-03_阶段四A评测引擎与观测后端验收报告.md)
5. [阶段四 B：前端工作台与全栈编排验收报告](docs/2026-12-04_阶段四B前端工作台与全栈编排验收报告.md)
6. [阶段四 C：真模型验收与 40 题消融评测报告](docs/2026-12-05_阶段四C真模型验收与40题消融评测报告.md) · [汇总 JSON](docs/2026-12-05_阶段四C三组消融评测汇总.json)
7. [阶段四 D：消融诊断与 Agent 调优复测报告](docs/2026-12-05_阶段四D消融诊断与Agent调优复测报告.md) · [对比 JSON](docs/2026-12-05_阶段四D三组消融复测对比.json)
8. [v1.1：真实高校 PDF 版式治理与校规接入验收报告](docs/2026-12-10_v1.1真实高校PDF版式治理与校规接入验收报告.md) · [纯真实校规库切换验收](docs/2026-12-10_v1.1补充切换纯真实校规库验收报告.md)
9. [v2.0-A：意图识别与元数据路由验收报告](docs/2026-12-12_v2.0A意图识别与元数据路由验收报告.md)
10. [v2.0-B：企业级 Agent 评测体系与真实校规消融验收报告](docs/2026-12-12_v2.0B企业级Agent评测体系与真实校规消融验收报告.md) · [五组对比 JSON](docs/2026-12-12_v2.0B真实校规五组消融对比.json)
11. [v2.0-C：路由归因修复与复测](docs/2026-12-12_v2.0C路由归因修复与真实校规复测报告.md) · [完整复测收口报告](docs/2026-12-19_v2.0C真实校规完整复测收口报告.md) · [四批对比 JSON](docs/2026-12-19_v2.0C真实校规完整复测对比.json)
12. [v2.0-D：学业核验与审批路由修复复测报告](docs/2026-12-20_v2.0D学业核验与审批路由修复复测报告.md) · [对比 JSON](docs/2026-12-20_v2.0D学业核验与审批路由真实校规对比.json)
13. [v2.0-E：多跳证据与核验引用修复复测报告](docs/2026-12-21_v2.0E多跳证据与核验引用修复复测报告.md) · [对比 JSON](docs/2026-12-21_v2.0E多跳证据与核验引用真实校规对比.json)
14. [v2.0-F：意图消歧与证据收敛优化复测报告](docs/2026-12-23_v2.0F意图消歧与证据收敛优化复测报告.md) · [对比 JSON](docs/2026-12-23_v2.0F意图消歧与证据收敛真实校规对比.json)

</details>
