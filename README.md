# ApplyAgent — 本地优先个人网申助手（Sprint 01 + Sprint 02 + Sprint 03）

> 面向中国大陆校招与实习的本地优先个人 AI 求职助手。核心理念：**一次录入，持续记忆，跨网站复用；用户掌控事实、隐私及最终提交**。

## 1. 当前交付范围与边界

### 已完成（Sprint 01 — 浏览器自动化底座，已封版合入 `main`）
- **Mock ATS 与独立真值判定器**：本地 FastAPI 模拟站（普通 HTML、动态 SPA 联动与异步校验、多步骤草稿审核、安全陷阱页、回执页与 `/applications` 记录页）及独立 `Sprint01Oracle`。
- **默认拒绝浏览器与安全控制层**：Playwright 会话、`PolicyGateway`、导航/XHR 3xx 跨域重定向拦截、浏览器级防绕过提交拦截脚本、受控附件校验与全链路 `RedactionGuard`。
- **脱敏感知与严格原子工具**：版本化 `observation_id`/`element_id`/`option_id` 过期失效检测（B01）、强制本地哈希回读验证（B02）。
- **可靠任务状态机与崩溃恢复**：SQLite（WAL + 外键 + `BEGIN IMMEDIATE` + `backup()`）、10 态任务状态机、乐观锁 `revision`、先 intent 后 outcome `action_journal`、独立 `IsolatedSubmitter` / `SubmissionController` 与真实进程终止恢复对账（`RecoveryManager`）。

### 已完成（Sprint 02 — 私密库、PDF 简历档案、持续记忆与模型适配契约）
- **无损数据库迁移（`0002`）**：新增 `companies`、`jobs`、`vault_secrets`、`attachments`、`resume_versions`、`profile_fields`、`profile_revisions`、`memory_entries` 与 SQLite FTS5 `trigram` 虚拟表 `memory_fts`。
- **加密私密库（Private Vault）**：AES-256-GCM 随机 96-bit nonce + AAD 防篡改绑定、Windows Credential Manager / OS Keyring 集成（不可用时拒绝明文降级并返回 `VAULT_UNAVAILABLE`）、加密附件在内存中直接解密传入 Playwright `FilePayload`（**零明文临时文件落盘**）。
- **PDF 简历解析与版本化档案（FR-01）**：PyMuPDF 提取中文文本与页码证据、自动识别纯扫描件并提示手动补充（绝不编造）、支持多段教育与未知日期可空、重复导入幂等且产出差异预览而不覆盖已确认字段。
- **持续记忆与 FTS5 `trigram` 检索（FR-03 / ADR-005）**：支持 `task_only → job_scope → profile` 精确检索优先级、动态事实 `expires_at` 过期失效、岗位级作用域隔离（如薪资/意向城市互不污染）、冲突保留不静默覆盖、禁止网页注入与密码/验证码写入、私密内容不进入 FTS5、删除记忆联动清理 FTS/Vault 并失效待审核快照。
- **企业官网目录与岗位去重（FR-04 P0 / FR-05）**：官网筛选与失效标记、URL 标准化（仅剥离追踪参数、默认拦截回环/内网地址）、基于企业+岗位 ID/批次+规范化链接的 `DUPLICATE_APPLICATION` 重复投递预警（同企不同岗不误合并）。
- **脱敏 `ContextBuilder` 与模型适配契约**：双向脱敏、确定性预算裁剪、出站 canary 防火墙、严格判别联合 `ActionPlan`（结构层禁止 `submit`/任意脚本/任意读文件/写记忆）、独立 `verify_ready_for_review()` 门禁，以及离线验证的 `FakeReplayProvider` / `OpenAICompatibleProvider`。

### 已完成（Sprint 03 — 本地 REST/SSE 服务、线程隔离 Worker 与 LangGraph 混合 Agent）
- **增量迁移（`0003`）与独立 checkpoint 库**：新增 `tasks.checkpoint_ref`、`task_events`、`api_idempotency`，以及独立 `checkpoints.sqlite`（官方 `langgraph-checkpoint-sqlite` `SqliteSaver`），业务库 `action_journal` 始终为外部副作用唯一事实来源。
- **事务化脱敏事件与 API 幂等**：任务状态/动作/人工/审核/提交与 `task_events` 同事务写入并做 canary 拦截；`Idempotency-Key` 支持同 key 同请求回放与同 key 异体 `409 IDEMPOTENCY_CONFLICT`。
- **本地安全 REST API（`/api/v1`）与持久化 SSE**：仅监听 `127.0.0.1`、每次启动随机 `session_token`（`401 AUTH_REQUIRED`）、Host/Origin 校验（`403 POLICY_DENIED`）、统一错误信封、乐观锁 `revision`、cursor 分页与全量端点（企业/岗位/简历/档案/附件/记忆 CRUD+FTS5/任务生命周期/人工回答/审核/审批/核验/投递记录）；SSE 支持 `Last-Event-ID` 断线续传无重复、心跳与逐帧出站 canary 防火墙。
- **线程隔离单任务 Worker（ADR-007，解决 ADR-004 风险）**：所有 Playwright Sync API 严格在唯一后台工作线程执行，不阻塞 FastAPI 异步事件循环；SQLite `BEGIN IMMEDIATE` + lease 独占单槽（并发 `start` 仅一个领取），在安全动作边界响应 `pause`/`cancel`，`submitting`/`verifying` 拒绝普通暂停/取消，启动时自动执行 `RecoveryManager` 与 checkpoint 跨库对账。
- **LangGraph 混合 Agent（ADR-008 / 08_Agent）**：`StateGraph` + `interrupt()`/`Command(resume=...)` 管理人工等待与恢复，确定性字段映射优先，未映射/复杂控件委派脱敏 `ContextBuilder` + 可插拔 `BasePlannerProvider`；脱敏 `AgentState` 仅存受控引用并二次 canary 校验；独立 `verify_ready_for_review()` 门禁拦截过早审核与越权 `submit`；最终提交严格位于 Agent 图之外由独立 `SubmissionController` 执行；浏览器关闭/进程重启后自动重新导航、感知并回读比对已填字段。

### 明确不在当前范围（后续迭代规划）
- 尚未接入真实外部云端 LLM API 进行真实招聘网站泛化测试（模型契约仅通过本地 Replay 与 `httpx.MockTransport` 离线验证，不虚报真实 LLM 准确率）。
- 尚未实现桌面客户端工作台（Electron + React）、P1 多任务并发调度/自动岗位发现与真实企业 ATS（北森/Moka/大易等）适配。
- 严禁在当前测试阶段访问真实招聘网站或录入真实个人隐私资料。

## 2. 目录结构

```text
ApplyAgent/
├── AGENTS.md                            # 研发规范、提交与隐私红线
├── DEVELOPMENT_LOG.md                   # 完整研发决策、测试记录与验收日志
├── README.md
├── pyproject.toml / requirements.lock   # 精确锁定依赖版本
├── docs/                                # 03 PRD / 06 TDD / 07 DB&API / 08 Agent / 09 Harness
├── plans/
│   ├── SPRINT_01.md                     # Sprint 01 计划与验收状态
│   ├── SPRINT_02.md                     # Sprint 02 计划与验收状态
│   └── SPRINT_03.md                     # Sprint 03 计划与验收状态
├── backend/app/
│   ├── config.py                        # 运行配置（loopback、超时、慢动作、代理绕过）
│   ├── domain/                          # 严格 Pydantic 模型、异常、10 态任务状态机
│   ├── policy/                          # PolicyGateway、夹具/实况接口、RedactionGuard
│   ├── browser/                         # BrowserSession、PageObserver、BrowserTools、IsolatedSubmitter
│   ├── persistence/                     # SQLiteDatabase、0001/0002/0003 迁移器、TaskStore、IdempotencyStore、checkpoints
│   ├── vault/                           # AES-256-GCM 加密、OS Keyring、PrivateVaultService
│   ├── memory/                          # PyMuPDF 简历解析、ProfileService、MemoryService、VaultProfileMemoryResolver
│   ├── registry/                        # CompanyRegistryService（企业目录、URL 校验与岗位去重）
│   ├── providers/                       # ContextBuilder 防火墙、ActionPlan schema、Provider 适配器
│   ├── agent/                           # LangGraph HybridAgent（state.py / graph.py：StateGraph + interrupt/Command）
│   ├── tasks/                           # DeterministicTaskExecutor、SingleTaskWorker、ReviewManager、SubmissionController、RecoveryManager
│   └── api/                             # cli.py 可视化演示；server.py 本地 REST/SSE 服务；security.py/runtime.py/schemas.py
├── eval/
│   ├── mock_ats/                        # 本地 FastAPI Mock ATS
│   ├── fixtures/                        # 纯虚构候选人档案与合成测试文件
│   ├── faults/crash_worker.py           # 真实进程 os._exit 崩溃测试工作进程
│   ├── oracles/sprint01_oracle.py       # 独立服务端判定器与敏感 canary 泄漏扫描器
│   ├── suites/sprint02.py               # Sprint 02 15 案例独立评测套件
│   ├── suites/sprint03.py               # Sprint 03 14 案例独立评测套件（API/SSE/Worker/LangGraph/恢复）
│   ├── reports/                         # sprint01/02/03_report.{md,json}
│   └── run.py                           # `python -m eval.run --suite sprint01|sprint02|sprint03`
└── tests/
    ├── unit/                            # 状态机、PolicyGateway、Vault、Provider 契约单元测试
    ├── integration/                     # Mock ATS、浏览器工具、迁移、PDF/档案、记忆、目录去重、API/SSE、Worker、LangGraph、全栈恢复
    ├── security/                        # S01 越权/multipart 边界与 S02 全盘 canary 审计
    └── e2e/                             # 真实进程终止恢复、Sprint 01/02/03 CLI/服务入口与独立评测套件测试
```

## 3. 环境准备（Windows PowerShell）

> 已验证运行环境：Windows 11 + Python `3.11.14` + SQLite `3.51.1`（WAL/FK/FTS5 `trigram`）+ Playwright `1.66.0` + `cryptography==46.0.7` + `keyring==25.7.0` + `pymupdf==1.28.2`。

```powershell
# 1. 进入项目根目录
Set-Location D:\网申助手\ApplyAgent

# 2. 创建独立虚拟环境（如本机无全局 python，请使用已验证的 Python 3.11 路径）
C:\Users\admin\.conda\envs\torch311\python.exe -m venv .venv

# 3. 安装项目及测试依赖（精确锁版本见 requirements.lock）
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 4. 安装 Playwright 独立 Chromium（不共享个人日常浏览器）
.\.venv\Scripts\python.exe -m playwright install chromium
```

> **代理提示**：代码已默认强制本地 `127.0.0.1` 回环直连（绕过 `HTTP_PROXY` / `HTTPS_PROXY`），无需手动关闭系统代理即可运行本地测试与演示；若自行用脚本访问本地 API，请对回环地址禁用代理（如 `httpx.Client(trust_env=False)`）。

## 4. 本地 REST/SSE 服务与可视化 CLI 演示

### 方式零：启动本地 REST/SSE API 服务（Sprint 03）

```powershell
Set-Location D:\网申助手\ApplyAgent

# 启动本地服务（强制仅监听 127.0.0.1；启动日志会打印本次随机会话令牌）
.\.venv\Scripts\python.exe -m backend.app.api.server --host 127.0.0.1 --port 18787 --app-data-dir app-data

# 另开终端，使用启动日志中的 Session Token 访问（示例）
$token = "<粘贴启动日志中的 Session Token>"
Invoke-RestMethod -Uri "http://127.0.0.1:18787/api/v1/health" -Headers @{ Authorization = "Bearer $token" }
# 每个 /api/v1 请求需携带 Authorization: Bearer <token>（或 X-ApplyAgent-Token），外部 Origin/Host 将被 403 拒绝
# SSE 事件流：GET /api/v1/tasks/{task_id}/events，断线重连携带 Last-Event-ID 请求头即可补齐事件
```

> 说明：`/api/v1/*` 全部端点（含 `/health`）均要求本次启动的随机令牌；服务只监听回环地址，默认数据目录为 `app-data/`（含 `business.sqlite`、`checkpoints.sqlite`、`vault/`）。首次启动会自动执行幂等迁移；迁移失败会中止启动并保留迁移前备份 `business.pre_mig_*.sqlite`。

### 方式一（推荐）：Sprint 02 双岗全链路演示

### 方式一（推荐，CLI 演示）：Sprint 02 双岗全链路演示
直观展示：**PyMuPDF 解析合成中文 PDF → AES-GCM 加密私密库 → 档案 v2 修订 → 岗位 A 缺字段暂停等待你输入并记入长期记忆 → 重复投递检测预警 → 岗位 B 零提问自动复用记忆 + 岗位级城市隔离 + 内存解密上传加密简历 → 人工确认模拟提交 → `/applications` 核验与零明文泄漏审计**。

```powershell
Set-Location D:\网申助手\ApplyAgent

# Sprint 02 双岗位跨任务记忆复用与隔离演示（可见 Chromium 窗口）
.\.venv\Scripts\python.exe -m backend.app.api.cli --mode sprint02 --headed --slow-mo 350 --pause-after-ms 1500

# 如需同时实测本机 Windows 凭据管理器（退出自动清理测试条目）：
.\.venv\Scripts\python.exe -m backend.app.api.cli --mode sprint02 --headed --use-os-keyring --slow-mo 350
```

### 方式二（CLI）：Sprint 01 单岗三类表单演示

```powershell
Set-Location D:\网申助手\ApplyAgent

# 多步骤表单（含缺失“可到岗时间”人工补充 + 审核确认 + 模拟提交）
.\.venv\Scripts\python.exe -m backend.app.api.cli --mode sprint01 --form multistep --require-missing --headed --slow-mo 400 --pause-after-ms 2000

# 普通 HTML 表单 / 动态 SPA 联动表单
.\.venv\Scripts\python.exe -m backend.app.api.cli --mode sprint01 --form standard --headed --slow-mo 350
.\.venv\Scripts\python.exe -m backend.app.api.cli --mode sprint01 --form dynamic --headed --slow-mo 350
```

## 5. 运行自动化测试与独立评测（Windows PowerShell）

```powershell
Set-Location D:\网申助手\ApplyAgent

# 1. 运行全量自动化测试（Sprint 01 + Sprint 02 + Sprint 03 全部单元/集成/安全/崩溃恢复/E2E）
.\.venv\Scripts\python.exe -m pytest -q

# 2. 运行 Sprint 01 独立 12 案例评测（产出 eval/reports/sprint01_report.{md,json}）
.\.venv\Scripts\python.exe -m eval.run --suite sprint01

# 3. 运行 Sprint 02 独立 15 案例评测（产出 eval/reports/sprint02_report.{md,json}）
.\.venv\Scripts\python.exe -m eval.run --suite sprint02

# 4. 运行 Sprint 03 独立 14 案例评测（产出 eval/reports/sprint03_report.{md,json}）
.\.venv\Scripts\python.exe -m eval.run --suite sprint03
```

## 6. 已知问题与演进约束

1. **ADR-004 同步 Playwright 隔离（已于 Sprint 03 由 ADR-007 解决）**：Playwright Sync API 仍绑定创建线程，但现已全部收敛到线程隔离的 `SingleTaskWorker` 后台线程执行，FastAPI 异步路由不直接调用 Sync API；P1 多任务并发需另行扩展为多 Worker/进程池或迁移 Async API 并重新验证。
2. **离线模型契约边界**：`OpenAICompatibleProvider` 当前仅通过本地 `FakeReplayProvider` 与 `httpx.MockTransport` 完成 schema、预算与出站防火墙验证；真实云端模型调用需待用户明确选型、配置 API Key 与预算后另行评测。
3. **本地明文边界提示**：AES-256-GCM Private Vault 保护私密字段（如身份证、手机号）与加密附件，但浏览器运行时缓存、非私密公开档案与 SQLite 普通字段仍属本地磁盘文件，需遵循操作系统的本机账户权限保护。
4. **模拟站与真实 ATS 差异**：Mock ATS 用于稳定回归验证底座与记忆闭环，真实企业招聘门户（北森、Moka、大易、飞书招聘、央国企自建站等）的适配、登录接管与验证码暂停将在后续迭代逐站实测。
5. **SSE 客户端约束**：SSE 服务端支持 `Last-Event-ID` 断线补齐与心跳；每个事件 `data` 帧包含事件时刻任务 `revision`（`0004` 迁移为 `task_events` 增加 `revision` 列，与状态迁移同事务记录）；`follow=false` 会排空全部历史批次（不受单批 200 条限制），非数字 `Last-Event-ID` 返回 `400 INVALID_INPUT`；默认空闲超时（30s）会主动断开无事件连接，客户端应按 `Last-Event-ID` 自动重连去重。浏览器原生 `EventSource` 无法自定义 Authorization 头，桌面端接入时需使用 fetch 流式读取并附加会话令牌（或后续评审后调整鉴权通道）。
6. **本地服务单用户边界**：API 服务强制 `127.0.0.1` + 随机会话令牌 + Host/Origin 校验，不面向公网暴露；Idempotency-Key 在单进程内通过单飞锁串行化「lookup → 副作用 → save」，并发同 key 同体请求仅执行一次并回放同一结果、同 key 异体返回 409（适用于当前单进程本地服务；未来多进程部署需引入数据库唯一约束预留或分布式锁）；`PATCH /api/v1/memories/{id}` 原地更新并保持资源 id 稳定、version 递增且刷新 FTS5；`/docs` 与 `/openapi.json` 仅暴露接口 schema（无业务数据），同样受 Host/Origin 校验保护。
