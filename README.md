# ApplyAgent — 本地优先个人网申助手（Sprint 01 ~ 04 已交付；Sprint 05 Gate B 已验收、SMOKE-R01 手动登录 smoke 已通过，进入 Gate C）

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
- **PDF 简历解析与版本化档案（FR-01）**：PyMuPDF 提取中文文本与页码证据、自动识别纯扫描件并提示手动补充（绝不编造）、支持多段教育与未知日期可空、解析常见个人信息/学习形式/兴趣爱好及多段教育、实习工作、项目、获奖经历；重复导入幂等且产出差异预览而不覆盖已确认字段。
- **持续记忆与 FTS5 `trigram` 检索（FR-03 / ADR-005）**：支持 `task_only → job_scope → profile` 精确检索优先级、动态事实 `expires_at` 过期失效、岗位级作用域隔离（如薪资/意向城市互不污染）、冲突保留不静默覆盖、禁止网页注入与密码/验证码写入、私密内容不进入 FTS5、删除记忆联动清理 FTS/Vault 并失效待审核快照。
- **企业官网目录与岗位去重（FR-04 P0 / FR-05）**：官网筛选与失效标记、URL 标准化（仅剥离追踪参数、默认拦截回环/内网地址）、基于企业+岗位 ID/批次+规范化链接的 `DUPLICATE_APPLICATION` 重复投递预警（同企不同岗不误合并）。
- **脱敏 `ContextBuilder` 与模型适配契约**：双向脱敏、确定性预算裁剪、出站 canary 防火墙、严格判别联合 `ActionPlan`（结构层禁止 `submit`/任意脚本/任意读文件/写记忆）、独立 `verify_ready_for_review()` 门禁，以及离线验证的 `FakeReplayProvider` / `OpenAICompatibleProvider`。

### 已完成（Sprint 03 — 本地 REST/SSE 服务、线程隔离 Worker 与 LangGraph 混合 Agent）
- **增量迁移（`0003`）与独立 checkpoint 库**：新增 `tasks.checkpoint_ref`、`task_events`、`api_idempotency`，以及独立 `checkpoints.sqlite`（官方 `langgraph-checkpoint-sqlite` `SqliteSaver`），业务库 `action_journal` 始终为外部副作用唯一事实来源。
- **事务化脱敏事件与 API 幂等**：任务状态/动作/人工/审核/提交与 `task_events` 同事务写入并做 canary 拦截；`Idempotency-Key` 支持同 key 同请求回放与同 key 异体 `409 IDEMPOTENCY_CONFLICT`。
- **本地安全 REST API（`/api/v1`）与持久化 SSE**：仅监听 `127.0.0.1`、每次启动随机 `session_token`（`401 AUTH_REQUIRED`）、Host/Origin 校验（`403 POLICY_DENIED`）、统一错误信封、乐观锁 `revision`、cursor 分页与全量端点（企业/岗位/简历/档案/附件/记忆 CRUD+FTS5/任务生命周期/人工回答/审核/审批/核验/投递记录）；SSE 支持 `Last-Event-ID` 断线续传无重复、心跳与逐帧出站 canary 防火墙。
- **线程隔离单任务 Worker（ADR-007，解决 ADR-004 风险）**：所有 Playwright Sync API 严格在唯一后台工作线程执行，不阻塞 FastAPI 异步事件循环；SQLite `BEGIN IMMEDIATE` + lease 独占单槽（并发 `start` 仅一个领取），在安全动作边界响应 `pause`/`cancel`，`submitting`/`verifying` 拒绝普通暂停/取消，启动时自动执行 `RecoveryManager` 与 checkpoint 跨库对账。
- **LangGraph 混合 Agent（ADR-008 / 08_Agent）**：`StateGraph` + `interrupt()`/`Command(resume=...)` 管理人工等待与恢复，确定性字段映射优先，未映射/复杂控件委派脱敏 `ContextBuilder` + 可插拔 `BasePlannerProvider`；脱敏 `AgentState` 仅存受控引用并二次 canary 校验；独立 `verify_ready_for_review()` 门禁拦截过早审核与越权 `submit`；最终提交严格位于 Agent 图之外由独立 `SubmissionController` 执行；浏览器关闭/进程重启后自动重新导航、感知并回读比对已填字段。

### 已完成（Sprint 04 Gate B — 本地桌面工作台骨架、Electron 主进程代理桥与投递任务中心）
- **桌面工程 `apps/desktop/`（Electron 40 + React 18 + TypeScript 5.9 + Vite 7 + Ant Design 5 + TanStack Query 5）**：依赖版本精确锁定于 `package-lock.json`；一条命令启动完整桌面应用，Electron 主进程自动拉起本地 FastAPI（随机回环端口、解析随机会话令牌并仅保存在主进程内存）、`/api/v1/health` 就绪探测，退出时清理后端与 Mock ATS 子进程树。
- **ADR-009 主进程代理桥与安全边界**：preload 仅暴露明确的业务级白名单方法（Sprint 04 Gate B 为 33 个；Sprint 05 Gate B 新增人工接管 3 个固定通道后为 36 个，无任意 HTTP/通用 IPC 转发），所有入参在主进程严格校验后映射到固定路由；renderer 通过自定义 `app://applyagent` 协议加载，启用 `contextIsolation + sandbox + 禁用 Node integration + 严格 CSP（connect-src 'none'）+ 禁新窗口/外部导航/权限请求`，不持有会话令牌、不直接访问本地网络。
- **主进程 SSE 转发器**：持有带鉴权的 SSE 连接，支持 `Last-Event-ID` 重连、事件 id 去重、终态探测（任务结束后自动停止重连）、非重试错误立即终止；渲染层共享单个任务事件流并按事件版本驱动查询刷新。
- **桌面界面（三栏 AI 原生布局）**：左侧功能导航、中间业务工作区、右侧「任务协作」面板（实时事件、待处理请求与状态提示，均可折叠）。已交付**求职工作台**（真实后端数据的待处理事项/指标/准备清单/最近任务与投递）与**投递任务中心**（真实列表筛选、游标分页、创建任务弹窗、本地 Mock ATS 快捷填充、重复投递 409 提示与跳转已有任务、`Idempotency-Key` 重试复用、任务详情、基于乐观锁的控制按钮与 409 刷新提示、SSE 实时事件时间线、人工请求只读视图、脱敏审核快照只读视图）。
- **后端配套**：新增 `GET /api/v1/resumes` 脱敏简历版本列表（供桌面选择简历版本）；新增 `python -m eval.mock_ats` 独立本地 Mock ATS 入口供桌面演示模式使用。
- **测试**：前端/桥接逻辑 vitest 17 passed；真实 Electron + 本地 FastAPI + Mock ATS 的端到端脚本 `npm run test:e2e` 通过（GUI 创建任务→开始执行→等待人工→重复投递拦截→子进程清理→CSP/令牌隔离断言），并产出实际界面截图。

### 已完成（Sprint 04 Gate C — 完整桌面业务页面与全链路 GUI 闭环）
- **人工介入与投递审核**：待处理任务列表（待人工/待审核/待核验）；逐项回答表单（`remember_scope` 显式选择仅本次/当前岗位/长期保存、敏感级别、幂等键防重复、409 刷新提示），全部回答后自动重新排队并继续执行；脱敏审核清单（目标企业/岗位、页面路径、版本摘要、字段脱敏回读、服务端回显摘要、附件、原始脱敏 JSON）；必须勾选核对后「确认授权提交」，明确提示「授权已接受 ≠ 提交成功」；审核快照已失效/已过期/已授权状态提示并隐藏/禁用授权按钮；提交结果待核验提供「只读核验（不会重复提交）」入口。
- **我的简历与个人档案**：PDF 简历上传（经主进程 multipart 转发，支持解析状态与待确认字段），重复导入差异预览；逐项确认与「全部确认」批量确认；个人档案按分组直接内联填写（基本信息/联系方式/求职偏好）与多段卡片（教育经历、实习/工作经历、项目/科研经历、获奖情况、家庭成员），支持添加/编辑/删除与一次「保存全部修改」；简历解析确认后的多段经历自动出现在对应卡片；新增「其他附件」上传（成绩单/证书/作品集/其他，PDF/PNG/JPG/TXT，单个 ≤5MB，加密保存在本机，可查看元数据与删除）；多段教育/实习/项目/获奖/家庭成员资料与分类附件已接入自动填表（按页面分节标题与重复标签顺序匹配，见 `backend/app/memory/profile_entries.py`）；保留乐观锁 `expected_revision` 与 409 版本冲突提示；敏感项加密保存不回显。
- **AI 记忆**：每次投递中你在人工补充里回答的信息默认自动记入长期记忆并在后续投递复用（可勾选「仅用于本次投递，不要记住」）；FTS5 关键词搜索、分类/状态筛选、游标分页；支持原地编辑/删除（Popconfirm）与手动补充；同作用域冲突写入生成「冲突待确认」条目，支持「接受新值 / 保留旧值」显式处理；私密/机密值仅显示脱敏占位。
- **企业岗位与投递记录**：企业目录搜索/类别/行业/有效性筛选、新增企业、查看该企业岗位；岗位列表按企业过滤与手动导入岗位；投递记录结果筛选、回执与脱敏凭证展开、跳转对应任务。
- **全链路 GUI E2E（`npm run test:e2e`）**：真实 Electron + 本地 FastAPI + Mock ATS 完成「上传合成 PDF 简历→全部确认→档案修订含 409 版本冲突→创建多步任务→Agent 执行等待人工（28 条事件）→人工回答选择长期保存并自动续跑→审核清单→勾选授权→提交成功→投递记录→记忆 FTS 检索/CRUD/冲突处理→第二任务直接进入待审核且 0 人工请求（记忆真实复用）→审核快照失效提示→取消任务→企业岗位→重复投递拦截」，并断言页面 DOM 零 canary、CSP/IPC/子进程清理与布局无溢出。

### 已完成（Sprint 04 Gate D — Electron 安全加固、自动化与安全回归、交付验收）
- **Electron 安全加固（S04-06）**：新增 `electron/security.ts` 统一策略；`app://applyagent` 协议仅允许 GET、精确 host、拒绝编码点/反斜杠/NUL/隐藏段与目录穿越，并以 `realpath` 校验真实文件位于构建目录内；响应附带严格 CSP 与 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Cross-Origin-Opener-Policy: same-origin`、`Cross-Origin-Resource-Policy: same-origin`；所有 WebContents 统一拒绝新窗口、外部/文件/跨域导航与重定向、禁止 webview 挂载；会话层拒绝全部权限请求/检查/设备权限，并通过 `webRequest.onBeforeRequest` 阻止 renderer 发起任何 `http(s)/ws(s)/file` 请求；`webPreferences` 保持 `sandbox + contextIsolation + nodeIntegration=false + webSecurity=true`，默认关闭 devTools（仅未打包构建且显式 `APPLYAGENT_DEVTOOLS=1` 时开启），禁用 `navigateOnDragDrop / experimentalFeatures / plugins / enableWebSQL`；IPC 边界补充 revision 上限、空 patch、严格布尔、非法文件名、上传字节上限与 SSE 游标上限校验，并新增安全策略与 IPC 恶意/越界/超大入参单测。
- **自动化与安全回归（S04-07）**：`npm run test:e2e` 扩展真实 Electron 全链路断言：主进程 `webPreferences`、`app://` 协议与响应头（越界路径 403/404、错误 host 403）、renderer 行为探针（CSP 阻止内联脚本与 fetch、`window.open` 拒绝、远程/file/anchor 导航拦截、权限 denied、无 Node 全局且 preload 桥对象冻结）、重复点击幂等（GUI 双击仅创建 1 个任务、同幂等键并发/重放返回同一任务、同 key 异体 409 `IDEMPOTENCY_CONFLICT`）、Mock ATS 响应丢失故障注入（`APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS`：提交已落库但响应丢失 → `verifying`，授权/重提入口消失，等待 2.5s 后仍为 `verifying` 且落库数=1 → 点击「只读核验」→ `succeeded` 且落库数仍为 1 并生成 `verified_success` 投递记录）、DOM/本地存储/cookie、构建产物与运行数据零 canary 审计、主进程日志令牌脱敏审计、子进程清理与端口释放。
- **文档与交付（S04-08）**：同步 README、DEVELOPMENT_LOG、`plans/SPRINT_04.md` 与 `plans/SPRINT_04_GATE_D_REVIEW.md`；本轮仍不产出安装包（保留后续评估说明）。

### 已完成（Sprint 05 Gate B — 可见浏览器人工登录接管底座，已验收 S05-01/S05-02 Done）
- **可见浏览器与独立持久化 profile（S05-01）**：`AppConfig` 新增 `persistent_browser_profile`（严格小写名称校验，拒绝路径穿越）与 `browser_profiles_dir`（`app-data/browser-profiles/<name>`，已 gitignore，不进仓库/评测/日志）；`BrowserSession` 支持 `launch_persistent_context` 与 headed Chromium（默认仍为 headless + 临时上下文，Mock ATS/既有测试行为不变）；本机模拟登录页可复用持久化 cookie，`clear_browser_profile()` 删除独立 profile 后登录态失效。
- **登录 / 验证码人工接管闭环（S05-02）**：
  - 后端：识别 `data-page-kind=login/captcha` 进入 `waiting_human(kind=login/captcha)`；登录/验证码页永不采集输入值的预览或哈希；等待期间保持同一可见上下文存活、允许人工在页面内完成登录（仅此状态解除浏览器级提交拦截并让页面网络事件持续处理），其余自动化阶段保持提交拦截。新增 `POST /api/v1/tasks/{id}/takeover/continue`（不写入任何回答/记忆值，重新观察页面：仍未登录则创建新的待处理请求并保持 `waiting_human`，页面已变化才继续执行）、`POST /api/v1/tasks/{id}/takeover/open`（聚焦/重开可见窗口）、`POST /api/v1/browser-profiles/clear`（关闭对应会话并删除隔离 profile）；`POST /answers` 对 login/captcha 请求一律拒绝（验证码/密码绝不落库）。
  - 桌面端：新增 3 个白名单 IPC 通道（`ag:tasks.takeoverContinue`、`ag:tasks.takeoverOpen`、`ag:takeover.clearSession`）及严格入参校验；主进程在收到 `human.requested(kind=login/captcha)` 时发系统通知 + 提示音 `shell.beep()` + 任务栏闪烁；人工介入页展示醒目接管卡片（自然语言说明由 AI 助手生成、扫码优先/手动短信提示、不会读取保存密码或验证码）、「打开/聚焦浏览器窗口」「我已完成，请继续」「清除当前站点登录会话」按钮与提示音；`GET /api/v1/tasks/{id}/requests` 继续展示待处理接管请求。
  - 本地模拟站：`eval/mock_ats` 新增 `/login`、`/captcha`、`/api/mock/login/complete`、`/api/mock/session/status`、`/api/mock/session/grant`（测试夹具）与 `require_login/require_captcha` 门控，用于回归登录 → 验证码 → 恢复的完整闭环。
  - **SMOKE-R01（仅人工登录 smoke）**：新增 `.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss`：以**普通 Microsoft Edge 进程**（默认，`--browser chromium` 可回退；不经 Playwright/CDP 控制，无任何自动化或隐身参数）打开独立持久化 profile 的 BOSS 官方登录入口 `https://www.zhipin.com/web/user/?ka=header-login`（可见窗口默认 `1100x760`，`--window-size` 可调，`--url` 可覆盖，失效环境代理时加 `--no-proxy`；profile 默认位于 ASCII 路径 `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss`，位于仓库外），由用户本人在窗口内扫码或手动输入短信验证码/密码，关闭浏览器窗口后自动退出；不自动填写、不点击、不读取页面/验证码/cookie、不提交；不属于自动化 CI，**Gate B 不访问真实 BOSS**。

### 明确不在当前范围（后续迭代规划）
- 尚未接入真实外部云端 LLM API 进行真实招聘网站泛化测试（模型契约仅通过本地 Replay 与 `httpx.MockTransport` 离线验证，不虚报真实 LLM 准确率）。
- 本轮不产出 Windows 安装包/自动更新；Electron 仅以一条命令从本地工程启动。真实企业 ATS 适配与 BOSS 直聘最小适配器留待 Sprint 05 Gate C/D：以 BOSS 直聘为首个受限试点（ADR-010 已批准），仅做可见浏览器人工登录接管（扫码优先、手动短信验证码，禁止接手机自动读码）与岗位信息读取/人工操作停点，不自动打招呼/发送/提交，详见 `plans/SPRINT_05.md`。
- 尚未实现 P1 多任务并发调度/自动岗位发现与真实企业 ATS（北森/Moka/大易等）适配。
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
│   ├── SPRINT_03.md                     # Sprint 03 计划与验收状态
│   ├── SPRINT_04.md                     # Sprint 04 计划、决策与验收矩阵
│   ├── SPRINT_04_GATE_B_REVIEW.md       # Sprint 04 Gate B 评审材料（测试报告/截图/待评审项）
│   ├── SPRINT_04_GATE_C_REVIEW.md       # Sprint 04 Gate C 评审材料（全链路 GUI 闭环/测试报告/截图）
│   └── SPRINT_04_GATE_D_REVIEW.md       # Sprint 04 Gate D 评审材料（安全加固/故障注入/幂等/审计/测试报告）
├── apps/desktop/                        # Sprint 04 桌面工作台（Electron 主进程代理桥 + React + TS）
│   ├── electron/                        # main / preload（白名单 IPC）/ backend 进程托管 / SSE 管理器 / 校验
│   ├── shared/                          # 主进程与渲染层共享协议类型、SSE 增量解析器
│   ├── src/                             # React 三栏工作台（工作台/任务/人工审核/简历档案/记忆/企业岗位/投递记录/协作面板）
│   ├── tests/                           # vitest 单元测试（SSE 重连、事件去重、幂等键、IPC 校验）
│   ├── scripts/e2e-electron.mjs         # 真实 Electron + 本地后端 + Mock ATS 全链路 GUI 端到端验证与截图
│   └── artifacts/                       # 本地运行产物（截图、E2E 摘要，已 gitignore）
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

> 已验证运行环境：Windows 11 + Python `3.11.14` + SQLite `3.51.1`（WAL/FK/FTS5 `trigram`）+ Playwright `1.66.0` + `cryptography==46.0.7` + `keyring==25.7.0` + `pymupdf==1.28.2`；桌面端 Node `v24.14.0` / npm `11.9.0` + Electron `40.10.6` + React `18.3.1` + Vite `7.3.8` + TypeScript `5.9.3` + Ant Design `5.29.3` + TanStack Query `5.108.7` + Vitest `3.2.7`（版本精确锁定见 `apps/desktop/package.json` 与 `package-lock.json`）。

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

# 5. 安装桌面端依赖（Electron + React + Vite 等，版本由 lockfile 锁定）
# 若本机 HTTP_PROXY/HTTPS_PROXY 指向未运行的代理，请先在当前窗口临时清空后再执行：
# $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""
npm --prefix apps\desktop install
```

> **代理提示**：代码已默认强制本地 `127.0.0.1` 回环直连（绕过 `HTTP_PROXY` / `HTTPS_PROXY`），无需手动关闭系统代理即可运行本地测试与演示；若自行用脚本访问本地 API，请对回环地址禁用代理（如 `httpx.Client(trust_env=False)`）。

## 4. 桌面应用、本地 REST/SSE 服务与可视化 CLI 演示

### 方式零之前：启动桌面应用（Sprint 04 Gate D，推荐体验完整工作台）

```powershell
Set-Location D:\网申助手\ApplyAgent

# 一条命令启动完整桌面应用：自动构建并拉起本地后端（随机回环端口 + 会话令牌仅保存在主进程）
npm --prefix apps\desktop run desktop

# 本地 Mock ATS 演示模式：额外拉起本地模拟招聘站，允许回环 URL 以演示完整任务流程
npm --prefix apps\desktop run desktop:demo
```

> 说明：桌面端通过 Electron 主进程代理桥访问本地后端，渲染层不持有令牌、不直接访问网络；在 `desktop:demo` 模式下，创建任务弹窗会显示本地 Mock ATS 地址与「标准表单 / 动态联动表单 / 多步草稿表单」快捷填充按钮（仍写入真实后端并走真实 Agent 执行），且默认以**浏览器窗口可见**方式运行（`--visible-browser`，侧边栏显示「本地演示 · 浏览器窗口可见」），可直接看到 Agent 操作页面。完整体验路径：我的简历上传并确认（多段教育/项目/实习等自动进入个人档案卡片）→ 个人档案修订 → 创建多步任务并开始执行 → 人工介入与审核补充信息（回答自动记入 AI 记忆）→ 核对脱敏审核清单并勾选确认授权 → 查看提交结果与投递记录 → 在 AI 记忆查看自动记录并创建第二个任务验证不再重复询问。**桌面端依赖已锁定在 `apps/desktop/package-lock.json`；如本机 `HTTP_PROXY/HTTPS_PROXY` 指向未运行的代理，安装依赖时请仅在命令级清空代理变量（不要改全局配置）。**
>
> **模型设置（本地 / 云端 / 混合）**：侧边栏「设置 → 模型设置」可选择未启用、本地模型（Ollama / LM Studio，默认 `http://127.0.0.1:11434/v1`、模型 `qwen3.5:9b`）、云端 API（OpenAI 兼容，默认千问 `https://dashscope.aliyuncs.com/compatible-mode/v1`、模型 `qwen-plus`）或本地优先 + 云端兜底；支持一键测试连接。云端 API Key 通过设置页输入（不进入日志/任务记录/页面回显），使用本机 AES-256-GCM 私密库加密保存；非回环地址强制 HTTPS，出站仅发送脱敏后的页面观察与资料引用。未启用或模型不可用时，任务仍走既有固定规则与人工补充路径。
>
> **真实站点（任意 HTTPS 链接）**：`npm --prefix apps\desktop run desktop:real` 以真实站点模式启动。创建任务时可粘贴任意 `https://` 招聘网站链接，并勾选确认已获得该网站授权；授权过的网站记录在「模型设置 → 已授权网站」，可随时撤销，撤销后再次创建任务需重新确认。真实站点模式下页面可按普通浏览器加载该站点自身的公共 HTTPS 子资源（仍禁止内网/回环地址，程序化导航仍仅限任务已批准链接）；登录/验证码继续由本人在可见浏览器接管，提交继续逐任务人工审核授权且绝不自动提交。配置「云端 API」后，AI 会对固定规则未覆盖的字段做语义映射、匹配下拉选项、逐步翻页，并为主观开放题草拟参考答案；草稿进入人工收件箱，必须由用户核对/修改确认后才会填入表单并自动记入 AI 记忆，私密/机密值仅发送引用不发送原文。
>
> **AI 助手（面灵式常驻右侧 Agent 对话）**：桌面端右侧固定常驻「AI 助手」面板（可收起，Codex/WorkBuddy 风格），在任意页面都可用；打开/聚焦某个投递任务后，面板会将该任务的对话与该任务的 Agent 实时动作（如「正在打开招聘页面」「正在填写 姓名」「已填写 姓名」「需要你补充：可到岗时间」「等待你审核确认」）按时间线持续显示，一边操作一边汇报，并可直接在右侧对话框询问「现在在干嘛？」或补充要求；对话按任务归档并注入该任务的当前状态、待处理请求与最近动作。真实站点模式（`desktop:real`）下，Playwright 控制的每个投递网页右侧也会注入同款 AI 助手浮层（Shadow DOM 隔离，不影响网页样式/表单识别，可收起），同样实时显示 Agent 动作并支持与 AI 对话。未聚焦任务时右侧面板作为全局 AI 对话使用；侧边栏「总览 → AI 助手」仍保留完整对话历史页面（迁移 0007 支持任务级对话）。AI 会结合本机已确认个人资料、AI 记忆与最近任务摘要回答（私密/机密字段仅发送掩码，不发送原文）；需先在「模型设置」启用云端 API（推荐）或本地/混合模型；对话仅提供建议，不会自动修改资料/记忆或提交申请，登录/验证码/提交始终由本人确认。
>
> **对话内人工请求闭环**：待你处理的请求会直接以卡片出现在右侧对话面板和投递网页浮层中：登录、图形验证码或安全校验由本人在可见网页中完成后点击「我已完成」；短信验证码可直接在对话输入框输入（由你本人提供，仅用于本次页面填写并尝试点击登录/验证按钮，不保存到记忆、日志或聊天历史；图形/滑块验证码仍需本人完成）；缺失字段和开放题可直接在对话中填写或使用 AI 草稿后提交并继续，默认自动记入 AI 记忆（可勾选仅本次不记住）。
>
> **安全边界（Gate D 加固）**：renderer 由 `app://applyagent` 协议加载并带严格 CSP（`script-src 'self'`、`connect-src 'none'`、`frame-src 'none'`、`frame-ancestors 'none'`），主进程拒绝新窗口、外部/文件导航、权限请求与非 `app://` 请求；devTools 默认关闭（仅未打包构建设置 `APPLYAGENT_DEVTOOLS=1` 时才开启）。演示故障注入仅用于本地 E2E：`APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS=<draft_id>` 会让 Mock ATS 在提交落库后丢弃响应，用于验证 `verifying` 只读核验且绝不自动重提。
>
> **演示脚本（`desktop:demo` 本地 Mock ATS，全程不访问真实招聘网站）**：
> 1. 「我的简历」上传合成 PDF 简历 → 核对解析字段 → 点击「全部确认」。
> 2. 「个人档案」查看简历解析后自动填好的基本资料与教育经历/实习工作/项目/获奖卡片 → 修订任意公开字段验证版本递增（可另开会话触发 409 版本冲突提示）。
> 3. 「投递任务中心」→「新建投递任务」→ 点击「多步草稿表单」→ 选择刚上传的简历版本 → 创建并「开始执行」。
> 4. 任务进入「待人工」后打开「人工介入与投递审核」→ 填写 `available_date` → 提交回答（默认自动记入 AI 记忆并自动续跑）。
> 5. 在脱敏审核清单核对字段/附件/摘要 → 勾选「我已核对以上申请信息」→「确认授权提交」→ 等待提交结果核验成功。
> 6. 「投递记录」查看 `verified_success` 与回执；「AI 记忆」检索刚自动记录的「可到岗时间」，体验编辑/删除、手动添加与同键冲突「保留旧值」。
> 7. 新建第二个同类型任务并开始执行 → 直接进入待审核且无人工请求，验证记忆跨任务复用。
> 8. （可选）在待审核时修改记忆或档案 → 审核快照失效、授权按钮隐藏；或对同一链接再次创建任务验证重复投递提示。
>
> 复现 Gate D / Gate B 自动化验证：`npm --prefix apps/desktop run typecheck` → `build` → `test`（36 项）→ `test:e2e`（真实 Electron + 本地后端 + Mock ATS，摘要写入 `apps/desktop/artifacts/gate-d-e2e-summary.json`，含 Gate B 登录接管闭环与模型设置页保存链路）。Gate B 仅人工登录 smoke（不会自动操作页面，不访问自动化测试）：`.\.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss`（默认打开 BOSS 官方登录页，扫码登录后关闭浏览器窗口自动退出；若受环境残留 `HTTP_PROXY` 影响页面空白，追加 `--no-proxy`）。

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

# 5. 桌面端类型检查、单元测试与真实 Electron 端到端验证（需要可交互 Windows 桌面会话）
npm --prefix apps\desktop run typecheck
npm --prefix apps\desktop run test
npm --prefix apps\desktop run test:e2e   # 产出 apps/desktop/artifacts/screenshots/*.png 与 gate-d-e2e-summary.json

# 若本机代理环境变量指向未运行的代理，执行 npm 前请在本终端临时清空（不修改全局配置）：
# $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""
```

## 6. 已知问题与演进约束

1. **ADR-004 同步 Playwright 隔离（已于 Sprint 03 由 ADR-007 解决）**：Playwright Sync API 仍绑定创建线程，但现已全部收敛到线程隔离的 `SingleTaskWorker` 后台线程执行，FastAPI 异步路由不直接调用 Sync API；P1 多任务并发需另行扩展为多 Worker/进程池或迁移 Async API 并重新验证。
2. **模型接入边界**：`OpenAICompatibleProvider` 已接入桌面「模型设置」（本地 Ollama/LM Studio、云端 OpenAI 兼容、本地优先 + 云端兜底、连接测试与加密 Key），配置后会在确定性规则未覆盖的未映射字段、下拉选项匹配与开放题草稿上调用模型，错误时回退固定规则/人工补充；真实站点模式同样启用（建议使用云端 API），AI 草稿仍需用户在人工收件箱确认后才写入表单与 AI 记忆；协议、schema、出站防火墙、回退与零密钥泄漏通过 `httpx.MockTransport` 与本地测试验证。默认模式为「未启用」，需用户自行在本机设置页配置并测试连接；不同真实网站页面结构差异较大，实际准确率仍需逐站实测。
3. **本地明文边界提示**：AES-256-GCM Private Vault 保护私密字段（如身份证、手机号）与加密附件，但浏览器运行时缓存、非私密公开档案与 SQLite 普通字段仍属本地磁盘文件，需遵循操作系统的本机账户权限保护。
4. **模拟站与真实 ATS 差异**：Mock ATS 用于稳定回归验证底座与记忆闭环，真实企业招聘门户（北森、Moka、大易、飞书招聘、央国企自建站等）的适配、登录接管与验证码暂停将在后续迭代逐站实测。
5. **SSE 客户端约束**：SSE 服务端支持 `Last-Event-ID` 断线补齐与心跳；每个事件 `data` 帧包含事件时刻任务 `revision`（`0004` 迁移为 `task_events` 增加 `revision` 列，与状态迁移同事务记录）；`follow=false` 会排空全部历史批次（不受单批 200 条限制），非数字 `Last-Event-ID` 返回 `400 INVALID_INPUT`；默认空闲超时（30s）会主动断开无事件连接，客户端应按 `Last-Event-ID` 自动重连去重。浏览器原生 `EventSource` 无法自定义 Authorization 头，桌面端接入时需使用 fetch 流式读取并附加会话令牌（或后续评审后调整鉴权通道）。
6. **本地服务单用户边界**：API 服务强制 `127.0.0.1` + 随机会话令牌 + Host/Origin 校验，不面向公网暴露；Idempotency-Key 在单进程内通过单飞锁串行化「lookup → 副作用 → save」，并发同 key 同体请求仅执行一次并回放同一结果、同 key 异体返回 409（适用于当前单进程本地服务；未来多进程部署需引入数据库唯一约束预留或分布式锁）；`PATCH /api/v1/memories/{id}` 原地更新并保持资源 id 稳定、version 递增且刷新 FTS5；`/docs` 与 `/openapi.json` 仅暴露接口 schema（无业务数据），同样受 Host/Origin 校验保护。
7. **桌面端通信与令牌隔离（ADR-009）**：renderer 不持有会话令牌、不直接访问 FastAPI；preload 只暴露业务级白名单方法，新增接口必须同步扩展 `shared/protocol.ts`、`electron/ipc.ts`（含严格参数校验）与 `electron/preload.ts`；renderer 由自定义 `app://applyagent` 协议加载并受 `connect-src 'none'` 等严格 CSP 约束，因此不能在普通浏览器中运行（仅由 Electron 启动）。`npm --prefix apps/desktop run test:e2e` 需要可交互 Windows 桌面会话并写入 Electron/Chromium 本地缓存，受限沙箱环境需在普通终端运行。
8. **桌面端依赖与环境**：前端依赖精确锁定在 `apps/desktop/package-lock.json`（Node `v24.14.0` / npm `11.9.0` 已验证；`vitest` 因 4.x 在当前环境无法运行已锁定为 `3.2.7`）；系统环境变量指向未运行的 `127.0.0.1:7892` 代理，仅影响 `npm install` 下载，命令级清空代理即可直连官方源；Electron 主进程调用本地后端时强制忽略代理。
9. **Gate D 桌面端范围与安全**：全部业务页面（求职工作台、投递任务中心、任务详情、人工介入与投递审核、我的简历、个人档案、AI 记忆、企业岗位、投递记录）均已接入真实后端数据，无占位页；人工回答提交后由前端自动调用 `start` 让任务继续执行（后端 API 语义仍保持回答后回到 `queued` 状态，便于独立控制）；`verifying` 只读核验与「绝不自动重提」已由 Mock ATS 响应丢失故障注入的真实 Electron E2E 覆盖；Electron 安全加固与 IPC 入参校验单测已落地。本轮不产出安装包，打包签名/自动更新与真实 ATS 适配留待后续迭代另行评审。
10. **桌面配套接口**：`GET /api/v1/resumes` 返回脱敏简历版本元数据（供创建任务选择简历版本），不含私密字段明文。
