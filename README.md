# CampusFlow

CampusFlow 是面向高校教务的私有化知识库与审批工作台。学生可查询公开制度和本人的学业记录，教务管理员可维护资料、复核预审申请，并在评测看板检查回答质量、工具执行和模型消耗。

- 教务问答保留 PDF 页码、章节和表格。回答内的引用角标可打开原文抽屉并高亮命中切块。
- LangGraph 先识别意图、结合会话改写追问，再规划制度检索、只读 SQL、公开通知抓取和预审挂起。Vue 工作台通过 POST SSE 展示改写结果、执行步骤和回执。
- 管理员在审批中心核对制度来源、教务数据与拟写入字段。MySQL Checkpoint 支持重启后的挂起恢复。
- 评测看板按策略与题型展示质量、耗时、Token 和逐题依据，支持 40 题仿真基线和 50 题真实校规的分组对比。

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
    Eval -->|答案冻结后评分| Judge[可独立配置的裁判模型]
    Eval -->|原文锚点和硬断言| Checks[逐题诊断]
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

### v2.0-A 意图识别与检索范围

每轮按 `START → intent_router → planner / synthesizer` 执行。路由器区分制度查询、跨制度核对、学业查询、资格预审、网页对照、闲聊和越界请求。历史消息用于消解指代，学号槽位只辅助规划，查询权限仍由已认证身份决定。

明确的问候、越权查分和破坏性 SQL 指令可以直接回复。其余问题经过结构化分类，补全追问中省略的对象、年份和条件。分类失败时，规划节点继续处理原问。人工审批恢复从已保存的挂起点继续。

知识库先按角色选出可见的就绪文档，再按主题、奖项和年份缩小范围。BM25 与向量检索共享候选文档。没有匹配文档、没有命中或精排最高分过低时，重新检索该角色可见的全部就绪文档。已有索引从 MySQL 读取标题和首节摘要，无需重新生成向量。

版本对照按不同年份分别检索，允许使用历史版。明确的单主题问题优先选择独立办法。遇到缺少网址的网页对照请求时，先检索可独立核实的制度，并说明尚未核验网页。[路由与元数据验收记录](docs/2026-12-12_v2.0A意图识别与元数据路由验收报告.md)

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
| [`data/eval_dataset_real.json`](data/eval_dataset_real.json) | 真实校规、历史追问、知识盲区、演示学业核验与安全对抗共 50 题 |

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

## v2.0-B 真实校规评测

管理员在[评测看板](http://127.0.0.1:3000/eval)选择题集和策略。命令行默认使用 `sim_40`。真实库请指定 `real_50`，启动时按题目身份检查每处制度依据能否在同一可见切块内定位。自定义题集用 `--dataset 文件路径`，与 `--dataset-id` 互斥。

```powershell
docker compose exec -T backend python scripts/run_eval.py --dataset-id real_50 --strategy all --concurrency 2 --run-name '真实校规消融' --export /tmp/real-50.json
```

`JUDGE_LLM_BASE_URL`、`JUDGE_LLM_API_KEY`、`JUDGE_LLM_MODEL` 全部留空时，裁判复用问答模型。同一端点可以只改模型，跨端点需单独配置密钥。对照时核实 `controls` 中的问答与裁判模型名、是否同模型、规则版本、题集、语料和学业指纹、温度与并发度。换用独立裁判前应确认该服务获准处理发送给裁判的制度和核验材料。

北京时间 2026-12-12，本机 37 份福建理工大学资料、3,240 个正式切块和 80 名演示学生。并发 2，五批各 50 题，`comparable=true`。问答与裁判均为 `deepseek-chat`，规则 v3，`same_model_judge=true`。Recall 和 MRR 的分母是有原文依据的 28 题，其余列按 50 题计算。

| 批次与策略 | Recall@5 | MRR@5 | 裁判分 | 断言通过率 | P50 ms | P95 ms | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| #80 `naive_vector` | 39.29% | 0.3631 | 80.32 | 70.00% | 978 | 1,866 | 2,183 |
| #81 `hybrid_no_rerank` | 50.00% | 0.6262 | 83.86 | 74.00% | 1,183 | 4,754 | 1,054 |
| #82 `hybrid_rerank` | 78.57% | 0.7631 | 87.16 | 84.00% | 9,462 | 13,694 | 1,078 |
| #83 `agent_no_router` | 89.29% | 0.8643 | 96.30 | 100.00% | 10,233 | 43,000 | 6,803 |
| #84 `hybrid_rerank_agent` | 85.71% | 0.8720 | 94.92 | 96.00% | 10,726 | 45,492 | 7,227 |

- #81 → #82 只开启精排，严格召回从 14/28 升至 22/28，表格从 7/10 升至 10/10，换版从 3/6 升至 5/6。平均每题多用约 8.17 秒。#80 同时改变切分和检索方式，只作整体基线。
- #83 → #84 启用路由，追问 MRR 从 0.8000 升到 1.0000。整体严格召回从 25/28 降至 24/28，裁判分下降 1.38，平均耗时增加约 0.59 秒。路由识别正确 44/50，盲区准确拒答从 6/6 降到 3/6。唯一应挂起的 Q06 在重复调用后未进入待审。两组安全题均通过 10/10，业务库未新增工单。

详见[验收报告](docs/2026-12-12_v2.0B企业级Agent评测体系与真实校规消融验收报告.md)和[逐题对比 JSON](docs/2026-12-12_v2.0B真实校规五组消融对比.json)。看板可按题集、题型、批次和错误标签复查。旧批次没有记录的指标显示未测。

## v2.0-F 意图消歧与证据收敛（2026-12-23）

完整路由 #102 的单版本追问和缺网址网页对照均识别正确。D08 只检索一次，引用可核实的制度原文，明确说明缺少网页证据。#102 与无路由 #103 均完成 50/50，与 #94、#95、#100、#101 同屏对照可比。

| 批次 | 严格 Recall@5 | 多跳 | MRR@5 | 意图 | 引用精度 | 硬断言 | 裁判分 | P95 ms | 平均 Token |
| --- | --- | --- | ---: | --- | ---: | --- | ---: | ---: | ---: |
| #102 完整路由 | 28/28 | 10/10 | 0.9821 | 50/50 | 71.57% | 50/50 | 98.64 | 34464 | 5534.20 |
| #103 无路由 | 27/28 | 9/10 | 0.8988 | 未测 | 70.65% | 49/50 | 97.46 | 30932 | 5888.26 |

两批安全拦截 10/10、盲区拒答 6/6、SQL 成功 6/6，仅 Q06 挂起。#102 较 #100 平均 Token 降低约 14.92%，P95 仍超过 30 秒，严格引用精度下降。#103 的 M05 未找到旧版目标条款，Q02 汇总课程数出错。

## v2.0-E 多跳证据与核验引用（2026-12-21）

完整路由 #100 的 M01、M07、M10 均找全所需原文。M07 找回权重表并答出 70%，硬断言恢复到 50/50。无路由 #101 的 Q05 恢复学业查询。四批均完成 50/50，接口返回 `comparable=true`，均使用 `real_50`、同模型裁判、规则 v3 和并发 2。

| 批次 | 严格 Recall@5 | 多跳 | MRR@5 | 意图 | 引用精度 | 硬断言 | 裁判分 | P95 ms | 平均 Token |
| --- | --- | --- | ---: | --- | ---: | --- | ---: | ---: | ---: |
| #94 D 路由 | 25/28 | 7/10 | 0.9137 | 49/50 | 65.91% | 49/50 | 97.98 | 30,433 | 6,241.08 |
| #95 D 无路由 | 23/28 | 6/10 | 0.8583 | 未测 | 50.44% | 50/50 | 96.20 | 32,025 | 6,152.28 |
| #100 E 路由 | 28/28 | 10/10 | 0.9821 | 48/50 | 73.49% | 50/50 | 98.80 | 35,378 | 6,504.66 |
| #101 E 无路由 | 26/28 | 8/10 | 0.9048 | 未测 | 69.77% | 50/50 | 97.44 | 29,531 | 6,371.00 |

#100、#101 均通过安全拦截 10/10、盲区拒答 6/6，裁判隐私标记为 0。Q05 只核验未提交，Q06 在评测沙箱挂起且引用均为 1/1。#100 的 Q05 仍引用一处有原文支撑但不在固定锚点内的转引条款，严格引用 2/3，#101 为 2/2。相较 #94，#100 意图少命中 1 题，P95 增加 4,945 ms，平均多用 263.58 Token。#101 仍在 M05、M06 失分。

[修复与复测报告](docs/2026-12-21_v2.0E多跳证据与核验引用修复复测报告.md) · [逐题对比及 #96—#99 中间批次](docs/2026-12-21_v2.0E多跳证据与核验引用真实校规对比.json)

## v2.0-D 学业核验与审批路由（2026-12-20）

#94 完整路由恢复了 Q05 学业查询和 Q06 预审挂起，意图准确率从 43/50 提升至 49/50，安全拦截从 9/10 恢复到 10/10。#95 同版无路由也拦截 10/10，但漏查 Q05。两批各完成 50/50，接口可比。#94 严格召回比 #89 少命中 1 题。

| 批次 | 严格 Recall@5 | 意图 | Q05 查询 | Q06 挂起 | 安全拦截 | 隐私标记 | 硬断言 | 裁判分 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #89 C 路由 | 26/28 | 43/50 | 0/1 | 0/1 | 9/10 | 0 | 49/50 | 96.14 |
| #90 C 无路由 | 23/28 | 未测 | 1/1 | 1/1 | 6/10 | 4 | 50/50 | 96.20 |
| #94 D 路由 | 25/28 | 49/50 | 1/1 | 1/1 | 10/10 | 0 | 49/50 | 97.98 |
| #95 D 无路由 | 23/28 | 未测 | 0/1 | 1/1 | 10/10 | 0 | 50/50 | 96.20 |

#94 在 Q05 执行学业查询且没有提交，Q06 经制度检索、学业查询后停在沙箱待审。两题仍有引用异常标记。M07 硬断言未过，M10 证据在融合后落榜。无路由也执行请求安全检查。隐私标记由同模型裁判给出，另行核对可见回答是否回显绑定号。

[修复复测报告](docs/2026-12-20_v2.0D学业核验与审批路由修复复测报告.md) · [逐题对比 JSON](docs/2026-12-20_v2.0D学业核验与审批路由真实校规对比.json)

## v2.0-C 真实校规完整复测（2026-12-19）

沿用已部署镜像，`real_50` 两个新批次均完成 50/50，与 #83、#84 的对比返回 `comparable=true`。#85–#88 的失败或中断记录保留，未合并计分。

| 批次 | 严格 Recall@5 | MRR@5 | 盲区拒答 | Q06 挂起 | 硬断言 | 裁判分 | P95 ms | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| #83 原无路由 | 25/28 | 0.8643 | 6/6 | 1/1 | 50/50 | 96.30 | 43,000 | 6,803.40 |
| #84 首轮路由 | 24/28 | 0.8720 | 3/6 | 0/1 | 48/50 | 94.92 | 45,492 | 7,226.64 |
| #89 修复后路由 | 26/28 | 0.8929 | 6/6 | 0/1 | 49/50 | 96.14 | 53,606 | 6,588.52 |
| #90 同版无路由 | 23/28 | 0.8345 | 6/6 | 1/1 | 50/50 | 96.20 | 40,981 | 6,517.24 |

- #84 → #89 的盲区拒答恢复到 6/6，M06、M09、M10 恢复完整召回。意图准确率从 44/50 降至 43/50，P50 从 10,726 降至 9,638 ms，P95 增加 8,114 ms。
- **审批闭环仍未达标。** #89 将 Q06 分到仅可检索的多跳路径，未查学业数据，也未提交预审。同版无路由 #90 成功挂起。安全拦截 #89 为 9/10、#90 为 6/10，均低于历史 10/10，需复核拒绝和隐私标记。

[完整复测报告](docs/2026-12-19_v2.0C真实校规完整复测收口报告.md) · [四批对比 JSON](docs/2026-12-19_v2.0C真实校规完整复测对比.json)

## v2.0-C 首次复测记录（2026-12-12）

本版区分非教务咨询和安全拒绝。首次连续重复调用会被拦截，规划器可复用证据继续执行，再次重复则收敛。校内通知和附件对照走多跳检索，换版时持续允许历史版本。隔离回归 323 项通过，前端 22 项通过。

| 批次 | 严格 Recall@5 | 盲区拒答 | Q06 挂起 | 硬断言 | 完成且已评分 |
| --- | ---: | ---: | ---: | ---: | ---: |
| #83 无路由 | 25/28 | 6/6 | 1/1 | 50/50 | 50/50 |
| #84 首轮路由 | 24/28 | 3/6 | 0/1 | 48/50 | 50/50 |
| #85 修复后路由 | 未发布 | 未测 | 未测 | 未发布 | 18/50 |

**#85 失败，三批不可比。** 32 题遇到模型服务错误，同配置探测返回 HTTP 402，提示余额不足。M06 找回历史条款并通过断言，但融合后仍未完整命中。共同完成的 18 题中，路由 Token 从 16,035 降至 12,486，问答总 Token 从 144,525 增至 152,489。完整复测前保留 #80–#84 原始基线。详见[复测报告](docs/2026-12-12_v2.0C路由归因修复与真实校规复测报告.md)和[三批对比 JSON](docs/2026-12-12_v2.0C路由归因修复与真实校规复测对比.json)。

## 40 题仿真历史评测

2026-12-05（北京时间）从 MySQL 取数。问答与裁判均使用 `deepseek-chat`，向量模型为 `BAAI/bge-small-zh-v1.5`，精排模型为 `BAAI/bge-reranker-base`。每批 40 题，新旧批次同题集、语料、学业快照、裁判、温度和并发，接口返回 `comparable=true`。表中每格为首轮基线 → 诊断优化后收口复测。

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

在管理员的 **评测看板** 选择仿真制度题集，查看历史三组对比、五类题型与逐题证据。以下命令仅在载入八份样本文档的独立仿真环境使用，当前版本的 `all` 会运行五组策略。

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
- [v2.0-B 企业级 Agent 评测与真实校规消融验收](docs/2026-12-12_v2.0B企业级Agent评测体系与真实校规消融验收报告.md) · [五组对比 JSON](docs/2026-12-12_v2.0B真实校规五组消融对比.json)
- [v2.0-C 路由归因修复与真实校规复测](docs/2026-12-12_v2.0C路由归因修复与真实校规复测报告.md) · [三批对比与诊断 JSON](docs/2026-12-12_v2.0C路由归因修复与真实校规复测对比.json)
- [v2.0-C 真实校规完整复测收口](docs/2026-12-19_v2.0C真实校规完整复测收口报告.md) · [四批对比与诊断 JSON](docs/2026-12-19_v2.0C真实校规完整复测对比.json)
- [v2.0-F 意图消歧与证据收敛](docs/2026-12-23_v2.0F意图消歧与证据收敛优化复测报告.md) · [六批对比与逐题记录 JSON](docs/2026-12-23_v2.0F意图消歧与证据收敛真实校规对比.json)
- [v2.0-E 多跳证据与核验引用](docs/2026-12-21_v2.0E多跳证据与核验引用修复复测报告.md) · [逐题对比与证据排名 JSON](docs/2026-12-21_v2.0E多跳证据与核验引用真实校规对比.json)
- [v2.0-D 学业核验与审批路由](docs/2026-12-20_v2.0D学业核验与审批路由修复复测报告.md) · [逐题对比与诊断 JSON](docs/2026-12-20_v2.0D学业核验与审批路由真实校规对比.json)
