# 项目 Agent 工作约定

本文件用于规范参与《CampusFlow —— 私有化高校教务 Multi-Agent 知识库与审批工作台》开发、维护、测试、评测、文档整理与代码审查的 AI Coding Agent 及开发成员。

目标是确保项目在分阶段迭代与工程交付过程中，始终保持架构分层清晰、代码可读性高、注释恰当、状态机与安全沙箱可靠、评测与测试结果真实可核查，以及前后端接口、MCP 工具契约与设计文档完全对齐。

> 用户在当前任务中的明确指令优先于本文件的一般工程约定；若当前要求与安全边界、凭据保护或实际环境限制冲突，应先指出问题并采取安全方案处理。

---

## 一、判断与沟通原则

1. 先核对问题或需求是否存在错误前提、逻辑遗漏或与上游文档矛盾之处，不盲从、不迎合。
2. 严格区分**已观察到的事实**、**合理推断**与**主观建议**。
3. 涉及文件名、符号名、接口路径、SSE 事件名、MCP 工具名、数据库表与字段、验收标准（`AC-1` ~ `AC-6`）及评测指标数字时，必须核对当前源码与 `docs/` 基线文档，不得凭记忆编造。
4. 发现设计或改动存在越权、SQL 注入、SSRF、模型静默写库、死循环、脱敏或兼容性风险时，应直接指出并说明依据与替代方案。
5. 未运行的测试不得写为已通过，未实际执行的消融评测不得编造或估算指标；不确定的内容必须明确标记为待验证。
6. 全程使用**简体中文**沟通、编写文档注释及提交说明（保留必要的英文技术术语与代码标识符）。

对于复杂开发或联调任务，开始修改前先简要说明：

- 当前已经确认的代码与环境现状；
- 计划实施的改动与涉及模块；
- 主要风险点与对应的验证方式。

任务完成后如实报告实际改动、已执行的检查与通过情况、未验证范围及已知风险，不使用“绝对安全”“已全面验证”等无依据措辞。

---

## 二、开始修改前的检查与修改范围红线

### 2.1 修改前必查

开始任何代码或配置修改前，至少核对以下内容：

- 相关模块的现有目录结构、职责边界与调用链；
- 基线需求与架构设计文档 [docs/requirements_analysis.md](./docs/requirements_analysis.md) 与 [docs/development_design.md](./docs/development_design.md)（以及 `docs/` 下后续新增的阶段记录或详细设计文档），核对 REST API 路径、SSE 事件契约、MCP 工具 Schema、11 张 MySQL 表字段、RBAC 权限矩阵与 LangGraph 状态机定义，严禁凭记忆猜写；
- 已有公共模块（如 `backend/app/core/config.py`、`security.py`、`llm_client.py`、`mcp_server/security.py` 及前端 `api/`、`stores/`），避免重复造轮子；
- 当前 Git 分支、最近提交历史（`git log` 确认已完成阶段）、工作区未提交改动、暂存区状态与远端差异。

### 2.2 修改范围红线

- 优先只修改完成当前目标所必需的文件，禁止顺手重构无关模块。
- 禁止因为旧代码排版不一致而批量格式化整个项目或无关文件。
- 禁止擅自覆盖或删除用户的未提交改动。
- 禁止擅自变更已冻结的 REST API 路径、SSE 事件类型（`session_init` / `plan` / `tool_start` / `tool_end` / `reflect` / `hitl_required` / `token` / `citations` / `done`）、MCP 四个核心工具名称与安全语义、11 张表核心字段语义及 `AC-1` ~ `AC-6` 验收口径；如确需调整，必须先说明影响面并同步评估前后端与文档。
- 禁止删除或修改 `docs/requirements_analysis.md` 与 `docs/development_design.md` 中已定稿的架构结论，除非任务明确要求修订开发基线文档。

### 2.3 分阶段执行与收口核对硬约束

1. **严禁越阶段开发**：严格按照 [docs/requirements_analysis.md](./docs/requirements_analysis.md)（第 6 节）与 [docs/development_design.md](./docs/development_design.md)（第 9 节）的四阶段路线推进（**Stage 1 基座与数据 → Stage 2 混合 RAG → Stage 3 MCP + LangGraph 核心 → Stage 4 前端、评测与打包交付**）。除非用户明确指令合并阶段，否则不得在当前阶段提前实现后续阶段的业务模块，确保每个里程碑边界清晰、可独立验证。
2. **安全与契约门禁化**：涉及认证鉴权、混合 RAG、MCP 安全沙箱、LangGraph 状态机与前后端契约的阶段，必须编写并运行可执行测试守住基线（包括 RBAC 与学生行级数据隔离测试、`sqlglot` AST 只读沙箱与越权/注入拦截测试、SSRF 内网阻断测试、HITL 挂起恢复与防静默落库测试、前端 `vue-tsc` 类型契约校验）。
3. **阶段收口逐项核对**：每阶段完成、汇报与提交前，必须逐条对照该阶段的交付清单与必测项输出“已完成 / 已验证 / 未验证与已知偏差”核对结果；若该阶段已完整交付，应在汇报后同步在 `docs/` 中落盘阶段验收记录或更新路线状态（注明完成日期与提交 SHA）。

---

## 三、平台架构与分层隔离原则

本项目技术栈为 **Python 3.11 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 (async) + MySQL 8.0 + Qdrant + `rank_bm25` / `jieba` + LangGraph + MCP 官方 Python SDK + `sqlglot`** 与 **Vue 3 + TypeScript + Vite + Pinia + Element Plus + ECharts + `@microsoft/fetch-event-source`**，通过 **Docker Compose** 一键编排部署，支持云端 OpenAI 兼容 API（如 DeepSeek / SiliconFlow）与本地 Ollama 私有化模型一键切换。

### 3.1 五项核心工程基线

1. **高危写操作强制 HITL 挂起（Human-in-the-Loop）**：所有写业务库操作（如 `submit_approval_ticket`）严禁模型静默落库；必须由 LangGraph `HitlGate` 触发 `interrupt()` 写入 `pending_hitl` 工单并将断点状态序列化持久化至 `agent_sessions.checkpoint_json`，即使服务重启也可在 `teacher_admin` 审批后无损恢复执行（批准则落库流转为 `approved`，驳回则将意见注入状态机修订结论）。
2. **双层权限隔离与 SQL AST 只读沙箱**：
   - 功能级 RBAC：知识库上传/抓取/删除、HITL 审批决议、评测触发与对比等管理接口必须经 `require_admin` 守卫强拦截；
   - 文档级与行级隔离：RAG 检索前必须按 `user_role` 预过滤 `visibility`（`student` 仅见 `public`）；`query_student_academic_sql` 必须经 `sqlglot` AST 校验（仅放行单条 `SELECT`、表白名单限定 `biz_students / biz_scores / biz_innovation_credits`、禁危险函数与多语句、强制附加 `LIMIT 50` 且查询超时 `3s`），`student` 角色强校验仅可查询本人绑定的 `user_student_no`。
3. **SSRF 网页抓取防护**：`fetch_university_notice` 仅允许 `http/https` 协议，必须解析目标 IP 并拦截所有内网与保留网段（`127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16` 及对应 IPv6 私有地址），超时 `8s`、正文截断至 `4000` 字。
4. **结构化表格保留与严格引用溯源**：`rag/parser.py` 与 `rag/chunker.py` 必须保留 PDF 章节层级与完整 Markdown 表格结构（`block_type="table"`，超大表按行分组并重复保留表头）；混合检索（`jieba` + `BM25Okapi` Top-20、Qdrant 向量 Top-20、RRF 融合 Top-15、Cross-Encoder Rerank Top-5）必须携带 `chunk_id`、`doc_title`、`page_no`、`snippet` 供最终回答输出可点击内联引用角标。
5. **状态机防失控与模型私有化解耦**：LangGraph 状态机严格受 `max_steps=8`、连续 2 次相同 `(tool_name, normalized_args)` 哈希死循环熔断、SQL 报错反思重试最多 `2` 次、单轮 Observation 超过 `2000` 字符（或累计超 `6000` tokens）自动摘要压缩保护；超时与重试基线为 LLM `45s`、MCP 工具 `10s`、MySQL 只读查询 `3s`、外部网络瞬时失败指数退避最多重试 `2` 次；所有模型调用通过 `AsyncOpenAI` 兼容层收口，保证 `.env` 一键切换云端与本地 Ollama。

### 3.2 后端与独立 MCP 服务职责边界

- `backend/app/core/`：配置中心 `config.py`、JWT/bcrypt/RBAC 守卫 `security.py`、统一 LLM/Embedding/Rerank 与重试客户端 `llm_client.py`。
- `backend/app/db/`：异步数据库连接与会话管理 `session.py`、11 张表的 SQLAlchemy 2.0 ORM 定义 `models.py`。
- `backend/app/rag/`：多格式结构化解析 `parser.py`、章节与表格感知切分 `chunker.py`、混合检索与精排 `retriever.py`、索引写入与删除联动 `indexer.py`。
- `backend/app/agent/`：显式状态定义 `state.py`、LangGraph 有向图编排 `graph.py`、上下文压缩器 `compressor.py`、MySQL Checkpoint 适配器 `checkpoint.py`、全链路耗时与 Token 异步埋点 `tracer.py`。
- `backend/app/eval/`：异步并发评测引擎 `runner.py`、`Recall@K` / SQL 执行准确率 / Tool 准确率 / 越权拦截率 / LLM-as-a-Judge 指标计算 `metrics.py`。
- `backend/app/api/v1/`：薄路由层（`auth.py`、`kb.py`、`chat.py`、`tickets.py`、`observability.py`），只负责鉴权依赖注入、Pydantic 入参校验、统一响应与 SSE 推流。
- `mcp_server/`：独立 MCP 工具服务（`server.py`、`security.py` 及 `tools/` 下 4 个工具：`kb_tool.py`、`sql_tool.py`、`web_tool.py`、`ticket_tool.py`）。

> **架构隔离硬红线（Code Review 必查）**：
> 1. **路由层保持薄**：`backend/app/api/v1/*` 严禁直接编写复杂 RAG 检索算法、原始 SQL 拼接、Agent 推理循环或长段 Prompt，必须委托给 `rag/`、`agent/`、`eval/` 或独立服务层。
> 2. **工具执行与安全沙箱收口**：Agent 执行只读 SQL 查询、教务网页抓取与工单写入必须统一经由 MCP 工具协议与 `mcp_server/security.py` 校验，严禁在 LangGraph 节点中绕过 `sqlglot` / SSRF / HITL 护栏直接访问数据库或外部 URL。
> 3. **模型接入统一收口**：所有业务推理、上下文压缩与评测打分对 LLM / Embedding / Rerank 的调用必须经由统一 OpenAI 兼容适配层，严禁在业务模块硬编码厂商专属 SDK 或模型地址，确保云端 API 与本地 Ollama 无缝切换。
> 4. **知识库删除三端一致**：删除文档时必须同步清理 MySQL（`kb_documents` / `kb_chunks`）、Qdrant 向量点与 BM25 检索索引，避免残留脏切片或引发越权引用。

### 3.3 前端职责分层（`frontend/src/`）

- `api/`：Axios 请求封装（统一注入 `Authorization: Bearer <token>` 与业务错误处理）以及基于 `@microsoft/fetch-event-source` 的带鉴权 POST SSE 流式客户端。
- `stores/`：`auth`、`chat`、`ticket` 三个职责单一的 Pinia 状态库。
- `views/`：`LoginView.vue`、`ChatWorkspace.vue`、`KnowledgeBase.vue`、`ApprovalCenter.vue`、`EvalDashboard.vue` 五个路由视图及基于角色的路由守卫。
- `components/`：`TraceTimeline.vue`（推理与工具步骤时间轴）、`CitationDrawer.vue`（引用原文定位高亮抽屉）、`HitlConfirmCard.vue`（审批确认卡片）等可复用展示组件。

---

## 四、防止代码复杂度失控

开发时主动识别并避免以下反模式：

- 绕过 `sqlglot` AST 解析，仅依赖字符串匹配或脆弱正则拦截 SQL 注入与越权查询；
- 在 LangGraph 状态机外用多个松散布尔标志拼接循环，代替显式图节点、边条件与 `AgentState` 流转；
- 忽略 `max_steps`、重复工具哈希熔断或 Observation 上下文压缩，导致 Agent 死循环或上下文爆炸；
- 在不同工具、路由或评测脚本中重复编写一套 JWT 校验、LLM 重试、SSRF 拦截或错误包装逻辑；
- 通过不断堆叠特判补丁掩盖 Prompt 输出格式、SSE 事件契约或状态定义不清；
- 捕获异常后空 `except: pass` 静默忽略，或把越权拦截、SQL 报错与工具失败伪装成成功返回；
- 为了追求“代码行数少”把复杂业务校验挤成一行，或机械拆成大量无复用价值的一两行碎函数；
- 为假想的未来需求预先设计过度复杂的抽象框架（如引入未规划的 Redis、外部消息队列或多余微服务）。

新增抽象类或公共组件前，先核查：现有域内是否已有对应能力、是否可通过清晰接口扩展、新抽象是否真正降低认知负担且有明确测试场景。

---

## 五、代码风格与注释规范（高可读性与适度注释）

### 5.1 排版与结构风格

1. **多行展开优先，拒绝拥挤**：
   - 函数、方法定义或调用包含 **3 个及以上参数**，或单行接近行宽上限时，每个参数独立占一行，闭合括号与起始行或缩进规则对齐；
   - 复杂字典/对象字面量、多字段 Pydantic / ORM 初始化、链式调用与长条件表达式按逻辑层次换行；
   - 保持合理缩进与空格（Python 统一 **4 空格**，遵循 PEP 8 与完整类型注解；TypeScript / Vue / CSS 统一 **2 空格**；赋值、运算符与逗号周围空格规范一致）。
2. **逻辑分段留白，保持呼吸感**：
   - 同一函数内不同处理阶段（如：前置参数与权限校验 -> 安全沙箱/状态检查 -> 核心检索或业务演算 -> 持久化/Trace 埋点封装 -> 异常处理与返回）之间使用空行明确分隔。
3. **卫语句优先，浅层嵌套**：
   - 前置校验不通过时，优先通过卫语句（Guard Clause）提前 `return` 或抛出结构化业务异常，避免多层 `if/else` 嵌套。
4. **单行宽度与语句约束**：
   - 建议单行控制在 100 字符以内（必要时不超过 120 字符）；严禁将多条逻辑语句挤在同一行；使用表意清晰的英文标识符。

### 5.2 适当的中文注释规范

1. **文档注释（Docstring / TSDoc）**：
   - 所有公共类、核心服务函数、MCP 工具函数、LangGraph 节点函数、SQLAlchemy 模型、Pinia Store 与复杂 Composable 必须具备简洁的中文文档注释，说明模块职责、前置权限/状态约束及核心副作用。
2. **行内关键注释（解释“为什么”，而非重复“做什么”）**：
   - 在以下非直观业务与安全约束处**必须**补充中文行内注释：
     - `sqlglot` AST 只读校验、表白名单、学生行级学号隔离与 `LIMIT 50` 改写边界；
     - SSRF 协议校验与 DNS 解析后的内网 IP 阻断边界；
     - PDF 表格区域识别、Markdown 表格转换与超大表格重复表头切分逻辑；
     - 权限预过滤（`visibility`）以及 BM25/Qdrant RRF 融合与 Rerank 截断边界；
     - LangGraph `interrupt()` 挂起恢复、MySQL Checkpoint 序列化与死循环哈希熔断逻辑；
     - Observation 超过 2000 字符/Token 预算的摘要裁剪策略与 SSE 推流断连处理。
   - **禁止废话注释**：禁止编写诸如 `# 设置状态为 running`、`# 遍历切块列表` 等仅复述代码字面意思的注释。

### 5.3 异常处理

- 业务可预期的拒绝（认证失败、越权拦截、SQL 沙箱拒绝、SSRF 拒绝、工单状态冲突、文档格式不支持）统一抛出结构化业务异常并返回明确状态码与可读中文提示，禁止使用笼统的 `Exception("error")` 或向客户端泄露堆栈与数据库内部细节。
- LLM 请求、MCP 调用、文档异步解析与批量评测任务必须捕获异常并按约定超时和退避策略处理，同时在 `agent_traces.error_detail` 或 `kb_documents.error_message` 留存排障上下文。

---

## 六、安全、隐私与敏感信息边界

1. **凭据与密钥**：严禁在源码、测试夹具、运行日志、开发文档或 Git 提交中写入真实 `LLM_API_KEY`、`EMBEDDING_API_KEY`、数据库真实密码、`JWT_SECRET_KEY`、服务器 IP/SSH 密钥或第三方 Token。仅允许提交只含占位符的 `.env.example`。
2. **日志脱敏与数据隐私**：HTTP/SSE 与工具调用日志必须对 `Authorization` Header、JWT Token 及模型 API Key 掩码；严禁打印用户明文密码；普通学生越权查询他人数据时，可在服务端记录审计日志，但返回内容严禁泄露其他学生的成绩、创新学分或违纪详情。
3. **输入安全与防 XSS**：SQL 查询一律经 `sqlglot` AST 沙箱校验，外部网页抓取一律经 SSRF 防护校验；前端严禁将未经安全净化的模型输出、文档片段或外部网页内容直接交给 `v-html` 渲染，必须采用安全文本插值或严格禁用原始 HTML 执行的 Markdown 渲染方案。
4. **危险操作禁令**：未经当前任务明确授权，不得执行删除数据库或 Docker Volume、`git reset --hard`、`git push --force`、修改生产环境变量或关闭未确认容器等高危操作。

---

## 七、开发文档管理与命名规范

### 7.1 目录与保留文件规则

- 项目根目录的 Markdown 说明文件限于 `AGENTS.md` 与 `README.md`（如有），此类根目录说明文件**不添加日期前缀**，也不搬入 `docs/`。
- 已有的开发基线文档 [docs/requirements_analysis.md](./docs/requirements_analysis.md) 与 [docs/development_design.md](./docs/development_design.md) 保持原有文件名与交叉引用稳定，不因整理而随意重命名。
- **所有新增的**项目说明、设计补充、操作指南、阶段验收报告、测试报告、联调日志与消融评测分析等开发文档，**必须统一存放于项目根目录的 `docs/` 下，严禁散落在项目根目录或 `backend/`、`mcp_server/`、`frontend/`、`scripts/` 等业务代码目录中**（默认采用 Markdown `.md` 格式以与现有基线文档和 Git 仓库协作保持一致；若任务明确要求产出 Word `.docx` 文档，亦遵循同等目录与日期命名规则）。

### 7.2 新增文档中文日期命名规范

- **标准命名格式**：`docs/YYYY-MM-DD_中文内容摘要.md`
  - 例如：`docs/2026-12-01_阶段一基座与数据准备验收报告.md`、`docs/2026-12-05_混合RAG检索与引用溯源联调记录.md`、`docs/2026-12-16_40题消融评测结果分析报告.md`。
- 若同一天就同一主题需保留多份独立报告快照，可追加时分秒区分：`docs/YYYY-MM-DD_HH-mm-ss_中文内容摘要.md`。
- 日期统一取正文实际写入完成时的 **北京时间（`Asia/Shanghai`）**，不得使用预估日期或记忆时间。
- 实质更新同一份规范/设计文档时，用本次更新完成时的北京时间替换旧日期前缀（除非任务要求保留历史归档快照）。
- 仅整理目录或修复链接时，保留原文档日期后缀与历史结论，不篡改既有验证事实。
- 新增或重命名 `docs/` 文档后，如项目维护了文档索引或 `README.md` 文档导航，必须同步更新并校验所有相对链接可解析。

### 7.3 获取北京时间参考命令（PowerShell）

```powershell
$cstZone = [TimeZoneInfo]::FindSystemTimeZoneById('China Standard Time')
$docDate = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $cstZone).ToString('yyyy-MM-dd')
$docTimestamp = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $cstZone).ToString('yyyy-MM-dd_HH-mm-ss')
```

---

## 八、Git 与 GitHub 仓库及阶段性提交规范

### 8.1 仓库初始化与 `.gitignore` 约束

- 在正式开始编写前后端业务代码前，初始化本地 Git 仓库并在用户的 GitHub 账号下新建/关联项目远程仓库（默认主分支 `main`）。
- 提交前必须配置完备的 `.gitignore`，确保不将以下内容纳入版本控制：
  - Python 虚拟环境与缓存产物（`.venv/`、`venv/`、`__pycache__/`、`*.pyc`、`.pytest_cache/`、`.mypy_cache/`、`.ruff_cache/`）；
  - 前端依赖与构建产物（`frontend/node_modules/`、`frontend/dist/`）；
  - 环境密钥文件（`.env`、`.env.local`、`.env.*.local`）、IDE 本地配置与运行日志（`*.log`）；
  - 容器持久化卷数据、上传临时文件及 Office 临时锁文件（`mysql_data/`、`qdrant_storage/`、`data/uploads/`、`~$*.docx`、`~$*.xlsx`）。

### 8.2 阶段性提交说明格式（强制）

每次阶段性提交（Commit）必须严格遵守以下格式：

1. **提交首行格式**：**`M.D 中文修改内容`**
   - `M` 和 `D` 使用实际提交时间转换后的 **北京时间（`Asia/Shanghai`）** 月与日，**不补零、不加年份**；
   - 日期与中文说明之间保留 **1 个半角空格**；
   - 示例：
     - `11.30 新增项目AGENTS工作约定`
     - `12.1 初始化全栈目录骨架、MySQL建表脚本与模拟数据生成器`
     - `12.2 实现JWT与RBAC认证接口及首批仿真教务制度文档`
     - `12.6 实现PDF表格保留解析与BM25和Qdrant混合检索`
     - `12.11 实现MCP安全沙箱与LangGraph审批挂起恢复状态机`
2. **禁止英文前缀与整句英文标题**：严禁使用 `feat:`、`fix:`、`docs:`、`chore:` 等英文类型前缀或整句英文 Commit 标题；必要的专业名词、类名或协议字段（如 `FastAPI`、`LangGraph`、`MCP`、`SSE`、`Qdrant`、`JWT`）可保留英文。
3. **提交正文（可选）**：若需补充修改范围、测试结果或未验证限制，空一行后使用简体中文分点描述，禁止将未执行的测试写成已通过。
4. **同日多次提交**：同一天的多次阶段性提交均使用当日 `M.D` 前缀，通过清晰准确的中文描述区分每次提交的独立功能或修复内容。

### 8.3 提交前检查与推送汇报

- 提交前逐项核对：`git status`、`git diff`、暂存区文件列表、无敏感凭据/运行数据、无虚拟环境与构建产物、新增文档均在 `docs/` 且链接有效、对应模块测试已运行。
- 未经授权不得执行 `git push --force` 或改写已推送到远端的提交历史。
- 推送完成后，按以下格式清晰汇报实际结果：

```text
已提交并推送：<M.D 中文修改内容>
提交 SHA：<实际完整 40 位 SHA>
目标分支：origin/main
验证：<实际执行的构建/测试命令及真实结果，注明尚未验证范围>
```

---

## 九、测试与验收红线

1. 优先验证外部可观察行为与边界异常（RBAC 权限拦截、学生行级数据隔离、`sqlglot` 非 `SELECT` 与注入阻断、SSRF 内网阻断、PDF 表格解析完整性与页码溯源、LangGraph 死循环熔断与 SQL 自纠错重试上限、HITL 跨重启断点续跑、超时降级），而非只测表面字段读写。
2. 明确区分 **单元测试**、**Mock 测试**、**集成测试（真实 MySQL / Qdrant / MCP Server）**、**端到端业务验收（`AC-1` ~ `AC-6`）** 与 **40 题三组消融评测（V0 / V1 / V2）**，严禁以 Mock 通过冒充真实联调通过，严禁编造评测数据。
3. 如使用确定性测试夹具或 Mock 模型响应复现反思纠错、越权拦截与 HITL 挂起恢复路径，必须严格限定在自动化测试或显式测试开关内，生产与默认演示配置严禁启用 Mock 旁路。
4. 测试结束后确认已清理临时测试数据、临时上传文件或开启的调试开关，不污染 80 名模拟学生数据、演示账号与知识库正式索引。

---

## 十、前端 UI 设计与交互规范

1. **清晰专业与可解释性并重**：遵循高校教务与企业级 AI 工作台视觉语言，重点呈现「推理链路透明」「引用原文可核查」「审批依据结构化」「评测指标直观对比」，拒绝过度炫光渐变与无意义装饰元素。
2. **核心交互契约与角色一致性**：
   - `ChatWorkspace.vue` 必须清晰承载流式推理步骤时间轴（`TraceTimeline.vue`）、点击角标联动定位与高亮原文页码的抽屉（`CitationDrawer.vue`），以及展示核验依据与拟写入字段的审批确认卡片（`HitlConfirmCard.vue`）；
   - 导航菜单与路由守卫按 `student` / `teacher_admin` 角色动态控制，并与后端接口守卫保持一致；
   - 兼顾桌面端主场景与窄屏自适应，确保复杂表格、SQL/Trace 摘要与引用抽屉不发生错位或不可用遮挡。
3. **克制动效与可访问性**：常规微交互时长控制在 `150~250ms`，优先使用 `opacity` 与 `transform`，尊重 `prefers-reduced-motion`；所有核心状态（文档解析中/就绪/失败、工具调用成功/报错、工单待审批/已通过/已驳回、越权拦截）不得仅靠颜色区分，必须搭配清晰中文文字标签或矢量图标。
4. **专业图标体系**：使用统一线性矢量图标库（如 Element Plus Icons / Lucide），禁止在正式操作按钮中使用 emoji 替代专业 UI 图标。
5. **交互服从服务端权威与安全防线**：所有步骤耗时、Token 统计、引用来源、工单状态及 HITL 恢复流程均以后端 SSE 事件与持久化接口返回为准；不得因 UI 快捷交互跳过人工审批确认或绕过权限守卫；展示文本与原文摘录时严格防 XSS。
