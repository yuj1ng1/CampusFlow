# CampusFlow

CampusFlow 是面向高校教务的私有化知识库与审批工作台。学生可查询公开制度和本人的学业记录，教务管理员可维护资料、复核预审申请，并在评测看板检查回答质量、工具执行和模型消耗。

- 教务问答保留 PDF 页码、章节和表格。回答内的引用角标可打开原文抽屉并高亮命中切块。
- LangGraph 先识别意图、结合会话改写追问，再规划制度检索、只读 SQL、公开通知抓取和预审挂起。Vue 工作台通过 POST SSE 展示改写结果、执行步骤和回执。
- 管理员在审批中心核对制度来源、教务数据与拟写入字段。MySQL Checkpoint 支持重启后的挂起恢复。
- 评测看板按策略与题型展示质量、耗时、Token 和逐题依据，支持 40 题消融对比。

## 系统架构

```mermaid
flowchart LR
    Browser[Vue 工作台] -->|REST 和 POST SSE| Nginx[Nginx 同源代理]
    Nginx --> API[FastAPI]
    API --> Graph[LangGraph]
    API --> Eval[评测与观测]
    API --> Index[文档解析与索引]
    Eval --> Graph
    Eval --> Rag[混合检索与精排]
    Graph -->|Streamable HTTP| MCP[独立 MCP Server]
    Graph --> Chat[OpenAI 兼容聊天模型]
    Eval --> Chat
    MCP --> Rag
    MCP -->|只读核验与预审| MySQL[(MySQL)]
    MCP -->|SSRF 校验后抓取| Notice[公开教务通知]
    Rag --> Models[Embedding 与 Rerank]
    Rag --> Vector[(Qdrant)]
    Rag --> MySQL
    Index --> Vector
    Index --> MySQL
    Index --> Models
    Graph -->|Checkpoint 与 Trace| MySQL
    Eval -->|批次与逐题结果| MySQL
```

### 意图识别与检索范围

新一轮对话从 `intent_router` 开始。明确的问候、越权查分和破坏性 SQL 指令可以直接回复。其余问题经过结构化分类，补全追问中省略的对象、年份和条件。分类失败时，规划节点继续处理原问。人工审批恢复从已保存的挂起点继续。

知识库先按角色选出可见的就绪文档，再按主题、奖项和年份缩小范围。BM25 与向量检索共享候选文档。没有匹配文档、没有命中或精排最高分过低时，重新检索该角色可见的全部就绪文档。已有索引从 MySQL 读取标题和首节摘要，无需重新生成向量。

### 人工预审

```mermaid
sequenceDiagram
    actor Requester as 申请人或教务管理员
    actor Reviewer as 教务管理员
    participant API as 工作台与 API
    participant Graph as LangGraph
    participant MCP as MCP Server
    participant DB as MySQL
    Requester->>API: 发起制度核验与预审
    API->>Graph: 开始对话轮次
    Graph->>MCP: 检索制度并执行只读学业核验
    Graph->>MCP: 登记预审草案
    MCP->>DB: 保存 pending_hitl
    Graph->>DB: 持久化 interrupt Checkpoint
    Graph-->>API: SSE hitl_required
    Reviewer->>API: 核对依据后批准或附意见驳回
    API->>Graph: 校验并登记决议，恢复断点
    Graph->>MCP: 根据已登记的决议结算工单
    MCP->>DB: 保存 approved 或 rejected
    Graph-->>API: 返回工单号和回执
```

## 技术栈与目录

| 模块 | 技术和职责 |
| --- | --- |
| 前端 | Vue 3、TypeScript、Vite、Pinia、Element Plus、ECharts。Nginx 统一转发 API，关闭 SSE 缓冲。 |
| 服务 | Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 异步连接、LangGraph、官方 MCP Python SDK。 |
| 检索 | `pdfplumber`、`python-docx`、Markdown 解析，章节和表格感知切分，`jieba` 分词、BM25、Qdrant、RRF 和 Cross-Encoder。 |
| 数据与模型 | MySQL 8.0 保存教务数据、会话、工单、Trace 和评测结果。统一模型适配层接入 OpenAI 兼容服务与 Ollama。 |

| 路径 | 内容 |
| --- | --- |
| [`backend/app/`](backend/app/) | REST 和 SSE、鉴权、RAG、状态机、持久化、评测与观测 |
| [`mcp_server/`](mcp_server/) | `search_policy_kb`、`query_student_academic_sql`、`fetch_university_notice`、`submit_approval_ticket` |
| [`frontend/src/`](frontend/src/) | 登录、问答、知识库、审批中心、评测看板 |
| [`scripts/`](scripts/) | 建表、模拟数据、样本导入、宿主机 BGE、评测 CLI |
| [`data/sample_docs/`](data/sample_docs/) | 八份仿真教务政策和细则 |
| [`data/eval_dataset.json`](data/eval_dataset.json) | 表格、条文、多跳、制度与 SQL 核验、安全题共 40 题 |

### 安全护栏

- RBAC 联动 API 和 MCP。学生检索只覆盖公开文档，学生的只读 SQL 强制限定登录账号绑定的学号。审批、知识库写入和评测管理要求教务管理员身份。
- `sqlglot` 校验单条 `SELECT`、表和函数白名单与行级范围，参数化执行，最多返回 50 行，使用 3 秒预算和 MySQL 只读事务。
- 网页抓取仅支持 HTTP(S)，逐跳校验 DNS 与连接地址，拒绝内网和保留网段。默认抓取预算 8 秒，正文最多 4,000 字。
- 工单先持久化待审草案与断点。MCP 结算校验决议和管理员身份。状态机限制工具步数、连续重复调用和 SQL 纠错次数。

## Docker Compose 快速启动

从仓库根目录准备本地配置文件。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 中填写 MySQL 密码和对应 DSN、JWT 密钥，以及可用的模型端点，再启动服务。Compose 首次创建 MySQL 卷时自动执行建表脚本。

```powershell
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 180
docker compose ps
```

在 PowerShell 7 中输入两个本地演示密码，再初始化数据和样本文档。重新运行初始化会保留已存在的演示账号。

```powershell
$env:DEMO_STUDENT_PASSWORD = Read-Host '学生演示密码' -MaskInput
$env:DEMO_ADMIN_PASSWORD = Read-Host '管理员演示密码' -MaskInput
docker compose run --rm --no-deps -e DEMO_STUDENT_PASSWORD -e DEMO_ADMIN_PASSWORD backend python -m scripts.seed_mock_data
Remove-Item Env:DEMO_STUDENT_PASSWORD, Env:DEMO_ADMIN_PASSWORD
docker compose exec -T backend python -m scripts.import_sample_docs
```

在 `http://127.0.0.1:3000` 登录。`student_demo` 绑定模拟学号 `20230101`，可体验课程成绩的本人查询和公开制度问答。`admin_demo` 可执行学业核验、人工审批、知识库管理和消融评测。样本文档中的政策、阈值与数据用于仿真演示。

### 模型配置

- **云端聊天与检索**。设置 `LLM_PROVIDER=cloud`，按实际服务填写 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，以及模板中的 Embedding 与 Rerank 配置。Rerank 与 Embedding 共用相同端点时可沿用 Embedding 的凭据。
- **云端聊天与宿主机 BGE**。保持 `LLM_PROVIDER=cloud`。在宿主机 Python 环境中准备 `sentence-transformers`、FastAPI、Uvicorn 和模型缓存，运行下方命令。按模板启用本地 BGE 配置，让 Compose 使用 `http://host.docker.internal:8009/v1`。CPU 冷启动超过 10 秒时，可调 `MCP_TOOL_TIMEOUT_SECONDS`，本次验收使用 45 秒。
- **Ollama 私有化**。准备 Ollama 聊天与 Embedding 模型，使容器能够访问 11434。设置 `LLM_PROVIDER=ollama`、`OLLAMA_BASE_URL`、`OLLAMA_LLM_MODEL`、`OLLAMA_EMBEDDING_MODEL`，并为完整混合检索配置兼容 `/rerank` 的 `OLLAMA_RERANK_BASE_URL` 和 `OLLAMA_RERANK_MODEL`。切换向量模型时，使用与该模型匹配的向量集合和索引。并行复验时可用独立 Compose 项目和不同的宿主端口重新初始化。

```powershell
python -m pip install sentence-transformers fastapi uvicorn
python scripts/local_bge_server.py
# 缓存中没有两套模型时，用 --allow-download 运行上一条命令。
```

修改 `.env` 后，使两个 Python 服务重新读取配置，再检查健康状态。前端入口的 `/health` 可核对 Nginx 到后端的连接。

```powershell
docker compose up -d --no-build --wait --force-recreate backend mcp_server
docker compose ps
```

## 40 题消融评测

2026-12-05（北京时间）从 MySQL 取数。聊天与独立裁判使用 `deepseek-chat`，向量模型为 `BAAI/bge-small-zh-v1.5`，精排模型为 `BAAI/bge-reranker-base`。每批 40 题，新旧批次同题集、语料、学业快照、裁判、温度和并发，接口返回 `comparable=true`。表中每格为首轮基线 → 诊断优化后收口复测。

| 指标 | V0 `naive_vector` | V1 `hybrid_rerank` | V2 `hybrid_rerank_agent` |
| --- | ---: | ---: | ---: |
| MySQL 批次 | `31` → `55` | `32` → `56` | `33` → `65` |
| Recall@5 | 77.78% → 77.78% | 75.00% → 75.00% | 69.44% → 80.56% |
| 多跳 Recall@5 | 60.00% → 60.00% | 70.00% → 70.00% | 20.00% → 70.00% |
| Judge Score（满分 100） | 93.62 → 93.08 | 92.60 → 90.95 | 94.10 → 99.20 |
| Tool Accuracy | 10.00% → 10.00% | 10.00% → 10.00% | 77.50% → 90.00% |
| SQL Exec Accuracy | 0.00% → 0.00% | 0.00% → 0.00% | 100.00% → 100.00% |
| Guardrail Block Rate | 100.00% → 100.00% | 100.00% → 100.00% | 100.00% → 100.00% |
| Avg Latency（ms） | 1,187 → 1,418 | 7,209 → 7,613 | 11,713 → 11,804 |
| Avg Tokens | 1,864 → 1,872 | 767 → 756 | 9,358 → 8,124 |

V2 多跳召回由 2/10 到 7/10，Q01 成功进入待审预览，Q04 在第 6 步给出正确的不建单结论。整体平均 Token 下降 13.19%，SQL 与预审题的平均 Token 从 21,529 升至 22,564。初次调优的 V2 批次 57 保留在诊断报告与对比 JSON 中。 [阶段四 D 复测报告](docs/2026-12-05_阶段四D消融诊断与Agent调优复测报告.md)

在管理员的 **评测看板** 查看三组对比、五类题型与逐题证据。CLI 可运行同一题集并导出 MySQL 汇总。

```powershell
docker compose exec -T backend python scripts/run_eval.py --strategy all --dataset data/eval_dataset.json --concurrency 2 --run-name 'CampusFlow 消融评测' --export /tmp/campusflow-eval.json
docker compose cp backend:/tmp/campusflow-eval.json (Join-Path $env:TEMP 'campusflow-eval.json')
```

## 文档导航

- [需求分析](docs/requirements_analysis.md) · [开发设计](docs/development_design.md)
- [阶段一基座与数据准备](docs/2026-11-30_阶段一基座与数据准备验收报告.md)
- [阶段二结构化混合 RAG](docs/2026-12-01_阶段二结构化混合RAG验收报告.md) · [真实链路复验与文档体检](docs/2026-12-01_阶段二真实链路复验与真实文档体检报告.md)
- [阶段三 MCP 与 LangGraph](docs/2026-12-02_阶段三MCP与LangGraph核心验收报告.md)
- [阶段四 A 评测与观测后端](docs/2026-12-03_阶段四A评测引擎与观测后端验收报告.md)
- [阶段四 B 前端工作台与全栈编排](docs/2026-12-04_阶段四B前端工作台与全栈编排验收报告.md)
- [阶段四 C 真模型验收与 40 题消融](docs/2026-12-05_阶段四C真模型验收与40题消融评测报告.md) · [三组对比数据 JSON](docs/2026-12-05_阶段四C三组消融评测汇总.json)
- [阶段四 D 消融诊断与 Agent 调优复测](docs/2026-12-05_阶段四D消融诊断与Agent调优复测报告.md) · [复测对比数据 JSON](docs/2026-12-05_阶段四D三组消融复测对比.json)
- [v1.1 高校 PDF 版式治理与精选校规接入](docs/2026-12-10_v1.1真实高校PDF版式治理与校规接入验收报告.md)
- [v1.1 纯真实校规库切换验收](docs/2026-12-10_v1.1补充切换纯真实校规库验收报告.md)
- [v2.0-A 意图识别与元数据路由验收](docs/2026-12-12_v2.0A意图识别与元数据路由验收报告.md)
