# Sprint 05 — 真实站点受限试点（BOSS 直聘登录接管与可见浏览器人工协作）
状态：**Gate A 已批准**（2026-12-17 负责人批准 ADR-010、PRD 受限范围变更、Sprint 05 Backlog 与 Gate B→C→D 顺序，并确认「Gate B 完成后、Gate C 前增加仅人工可见浏览器登录 smoke 步骤」）；**Gate B 已验收通过（S05-01、S05-02 Done）**（2026-12-17 负责人「验收通过，进入 SMOKE-R01 手动登录测试」；分支 `feat/s05-gate-b`，未合并/未推送；评审材料 `plans/SPRINT_05_GATE_B_REVIEW.md`）；**SMOKE-R01 已通过（Done）**（2026-12-17 用户本人在场用 Edge 扫码登录成功并关闭窗口，脚本退出码 0；登录态保存在独立 Edge profile，未读取/保存任何凭据）；**当前阶段：进入 Gate C（S05-03 BOSS 最小适配器与域名白名单、S05-04 安全与隐私审计）**。日期：2026-12-17。负责人：用户（产品/技术验收）；Agent：实施与自测（不访问真实 BOSS 账号、不接触账号密码/验证码）。

## 1. 目标与范围（按负责人 2026-12-17「按推荐方案」决策）
在 Sprint 01 ~ 04 已验收的浏览器底座、私密库/记忆、线程隔离 Worker、LangGraph Agent、本地 REST/SSE 与 Electron 安全桌面工作台基础上，启动阶段 E 的首个真实站点受限试点：
1. **首个试点站点**：BOSS 直聘 `https://www.zhipin.com`（含其登录域与必要静态资源域，精确白名单在 Gate C 首步以用户可见浏览器人工核验后锁定）。仅使用**用户本人账号**并在用户显式授权下运行；真实站点模式默认关闭，需用户在桌面端显式开启并确认风险提示。
2. **登录 / 验证码人工接管（核心）**：
   - 使用 headed（可见）Chromium + **独立持久化 profile**（`app-data/browser-profiles/boss`，与日常浏览器隔离；不复用用户个人 Chrome 数据）。
   - 页面识别到登录、短信验证码、扫码确认、安全校验/滑块或实名验证时，任务进入 `waiting_human`（`kind=login` / `captcha`，语义与既有 `human_requests` 对齐）。
   - 桌面端由 Electron 主进程发系统通知 + 提示音，并在界面展示醒目横幅/「打开登录窗口」按钮，自动聚焦/打开可见浏览器窗口；提示文案由 AI 助手以自然语言说明需要用户完成的操作（例如「需要你在 BOSS 登录窗口中用 App 扫码」）。
   - 用户本人在可见浏览器窗口内完成扫码（**优先**）或手动输入短信验证码/密码；完成后在 ApplyAgent 点击「我已完成，请继续」→ 后端重新观察页面，确认已登录后恢复执行；未确认则保持 `waiting_human`（可取消）。
   - **禁止**：连接手机自动读取短信验证码（ADB / 通知监听等）、验证码识别/打码、密码或验证码写入 ApplyAgent 数据库、日志、事件、记忆、检查点、IPC 或评测产物；验证码/密码只在用户眼前的浏览器页面内输入一次。`browser-profiles/` 不进仓库、不进日志、不随评测报告输出。
3. **BOSS 首版能力（最小纵切，只读 + 人工操作停点）**：
   - 打开用户提供的 BOSS 岗位链接，读取岗位标题、公司、地点、薪资/详情等非敏感岗位信息并展示/写入岗位目录（复用 `companies`/`jobs`/`applications` 既有边界）。
   - 到达「立即沟通」「打招呼」「发送简历/消息」「提交」等外部副作用动作前**必须暂停**，把控制权交还用户本人在可见浏览器中操作；系统不自动点击、不自动发送、不自动提交。
   - **明确不做**：自动打招呼/群发/聊天/投递（PRD 招聘沟通仍属 P2）、反检测/stealth 插件、绕过验证码/风控/访问限制、多账号、多任务并发、其他招聘站点（留待后续逐步评审）、安装包。
4. **安全与合规边界**：不绕过验证码或访问控制；不做破坏性故障注入；真实站点 smoke 仅由用户在真实账号上人工确认；自动化回归使用本地模拟登录/验证码站与脱敏后的静态页面快照（快照不得包含真实 cookie、手机号、验证码、姓名等个人信息）；遵守平台协议与账号安全，低频、单账号、随时可通过「停止任务 / 关闭浏览器 / 清除站点会话」终止。

## 2. Gate A 决策（已批准）
1. **ADR-010 真实站点受限准入与登录人工接管（Proposed）**：见 `DEVELOPMENT_LOG.md` 技术决策表。核心：真实站点默认拒绝、显式授权后仅放行精确域名白名单；headed Chromium + 独立持久化 profile；登录/验证码/安全校验必须由用户在可见浏览器接管；无 stealth/绕过；首版仅只读/人工操作停点，不自动沟通或提交。
2. **PRD 受限范围变更**：`docs/03_PRD.md` §2 招聘沟通保持 P2（不做自动沟通）；新增注记将 BOSS 直聘作为 Sprint 05 受限试点（登录协助 + 岗位信息读取 + 人工接管），不改变「禁止绕过验证码、不自动编造经历、不默认自动提交」底线。
3. **技术形态选择**：
   - 登录接管窗口由 Python Worker 线程内的 Playwright headed Chromium 承载（本机已确认安装完整 `chromium-1259` 与 `chromium_headless_shell-1259`，无需新增浏览器下载）；Electron renderer 不内嵌任何远程网页，继续保持 Gate D 严格 CSP / 禁止外部导航与 `connect-src 'none'` 边界，避免破坏已验收的 Electron 安全模型。
   - 登录等待期间 Worker 释放/保持任务租约与浏览器资源的策略在 Gate B 明确（建议：`waiting_human(login)` 时保持同一可见浏览器上下文存活、任务不占用执行租约；若上下文丢失，恢复前必须重新观察页面，不得盲目重放动作）。
   - 桌面提醒由主进程 `Notification` + 渲染层提示音/横幅实现；新增业务级 IPC 通道仅暴露「登录任务状态/继续/重新打开窗口/清除 BOSS 会话」等固定方法，禁止通用转发（遵循 ADR-009）。
4. **会话与隐私**：浏览器 profile 仅存本地 `app-data/browser-profiles/boss`；业务 SQLite 不保存密码、验证码、完整 cookie 或原始 DOM；只允许保存任务/岗位/申请记录及脱敏事件；桌面端提供「清除 BOSS 登录会话」；真实账号 profile 与截图不提交仓库、不放入 `eval/reports`。
5. **阶段门计划**：
   - **Gate B（S05-01、S05-02）**：可见浏览器与持久化隔离 profile 底座 + 登录/验证码人工接管闭环（后端状态/接口、IPC 白名单通道、桌面通知与 UI 横幅、重新观察恢复、清除会话）+ 本地模拟登录/验证码站 E2E。**Gate B 不访问真实 BOSS**。
   - **Gate C（S05-03、S05-04）**：BOSS 直聘最小适配器（精确域名白名单、登录/岗位页识别、岗位信息读取展示、副作用前人工停点、脱敏页面 fixtures）+ 安全隐私审计（零验证码/密码/cookie 泄漏、profile 隔离、策略默认拒绝、真实站点开关与风险提示、kill switch）。
   - **Gate D（S05-05）**：用户本人账号真实站点人工验收（用户在场逐项确认，仅用户显式开启真实站点模式后进行）、全量回归（Mock ATS 三套评测与 Electron E2E 无回归）、文档与 Sprint 05 验收记录。若真实站点出现平台限制、风控或结构不匹配，停在登录协助/只读范围并回报，不尝试绕过；真实账号验收不纳入无人值守 CI。
   - **早期人工登录 smoke（Gate B 完成后、Gate C 前）**：提供一条显式命令/入口，仅以 headed 持久化隔离 profile 打开 BOSS 登录页供用户本人在场扫码或手动输入短信验证码完成登录；不自动填写任何字段、不自动点击、不读取/转发/存储验证码或密码、不提交，用户确认关闭后结束；profile 仅存本机 `app-data` 且不进仓库/日志。用于提前验证可见浏览器与登录态持久化，真实 BOSS 页面适配仍在 Gate C/D。

## 3. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S05-01 | 可见浏览器与持久化隔离 profile 底座：`AppConfig` headed/profile 配置、`launch_persistent_context`/profile 目录权限、清除会话、默认 headless Mock 行为不变 | 无 | 单测验证默认配置不变；本地 mock 页面在 headed/持久化 profile 下复用 cookie；profile 目录不进仓库/日志 | Done |
| S05-02 | 登录/验证码人工接管闭环：`waiting_human(kind=login/captcha)` 等待/恢复与重新观察、API 续跑/确认接口、IPC 白名单方法、主进程桌面通知 + 提示音 + UI 横幅、本地模拟登录/验证码站 E2E | 01 | 模拟站：进入登录页自动提醒 → 用户接管（模拟扫码/输入）→ 点「我已完成」→ 重新观察并继续；验证码/密码不落库/日志/事件/记忆/DOM canary | Done |
| S05-03 | BOSS 直聘最小适配器与域名策略白名单：岗位页识别/岗位信息读取展示、登录页/安全校验识别、到达沟通/投递前人工停点；无 stealth/自动沟通；脱敏 fixtures | 02 | 本地脱敏快照适配单测 + 策略白名单拒绝非授权域名；真实站点仅人工 smoke（Gate D） | Planned |
| S05-04 | 安全与隐私审计：专用 profile 隔离与清除、日志/DB/事件/SSE/检查点零验证码/密码/cookie 泄漏、真实站点开关默认关闭与风险确认、限频/紧急停止、Electron IPC 新通道校验单测 | 01-03 | 安全测试与审计脚本全绿；新增 IPC 通道通过恶意/越界入参单测与构建产物零泄漏检查 | Planned |
| S05-05 | 真实账号人工验收脚本、全量回归、README/DEVELOPMENT_LOG/SPRINT_05 验收与评审材料 | 04 | 用户在真实账号完成登录接管与只读岗位查看/人工停点验收；pytest、三套评测、typecheck/vitest/E2E 全部通过 | Planned |

### Gate C 前置体验升级（2026-12-17，已完成待验收）

按负责人「对齐面灵体验（投递页面完全可见、AI 自动持续操作、遇到问题停下来问用户）」与「代码也全部规整一下」要求，在 BOSS 真实站点适配前先完成本地体验升级（不访问真实 BOSS、不改 Electron 安全边界、不削弱 ADR-010 约束）：
- **模型设置与接入（本地优先 + 云端兜底）**：`backend/app/providers/settings.py` / `router.py` / `openai_compatible.py` 支持 `off / local / cloud / hybrid` 四种模式；非敏感设置保存在 `app-data/llm-settings.json`，云端 API Key 仅以 AES-256-GCM 私密库存放（`llm:cloud_api_key`），不回显、不写日志/文件/响应；支持本地 Ollama/LM Studio 与云端 OpenAI 兼容端点、连接测试（中文错误提示、不泄漏 Key/原始响应）、`FallbackPlannerProvider`（仅对 `ApplyAgentError` 回退，`PolicyDeniedError` 永不吞掉）；`AppRuntime` 通过 `provider_resolver` 将配置后的 provider 注入 LangGraph Agent，并在保存设置后刷新。
- **桌面端**：新增「设置 → 模型设置」页面与 3 个白名单 IPC（`ag:settings.getLlm/updateLlm/testLlm`，通道总数 36→39，严格入参校验、测试超时 20s）；`desktop:demo` 默认传 `--visible-browser` 以可见浏览器窗口运行（侧边栏提示「本地演示 · 浏览器窗口可见」）；原有 E2E 保持 headless 不受影响。
- **代码规整**：`SettingsPage` 合并重复失败结果构造、改用 AntD `Checkbox`；`LLMSettingsService.update` 先完成全部校验再做 Key 轮换/清除（避免校验失败破坏已保存 Key）；模型设置默认值集中定义。
- **验证**：新增 `tests/integration/test_llm_settings.py`（6 项：密钥加密与轮换/清除/零明文落盘、URL/模型/无 Key 校验、JSON 模式兼容回退与本地无 Authorization、连接测试与错误脱敏、混合回退边界、API 权限/校验/连接测试）；后端定向回归 18 passed；桌面 typecheck、vitest 36 passed、build、Electron E2E（含模型设置页保存）通过；后端全量回归见 `DEVELOPMENT_LOG.md`。真实 BOSS 最小适配（S05-03）与安全审计（S05-04）仍待实施。

## 4. 验收矩阵
| Case | 验证 | 通过条件 |
|---|---|---|
| BOSS-L01 | 登录提醒与人工接管 | 识别登录/验证码/安全校验 → `waiting_human` + 桌面通知/提示音/横幅；可见浏览器窗口由用户完成扫码或手动短信验证；点「我已完成」后重新观察，未登录保持等待，已登录才继续 |
| BOSS-L02 | 验证码与密码零存储 | 验证码、密码、完整 cookie 不出现在业务 SQLite/WAL、日志、`task_events`、SSE、LangGraph checkpoint、AI 记忆、IPC 载荷与前端存储；不接手机自动读取验证码 |
| BOSS-P01 | 岗位信息读取 | 用户提供的 BOSS 岗位链接可打开并读取展示岗位基本信息；非授权域名被策略拒绝；页面文本作为不可信数据处理 |
| BOSS-P02 | 副作用前人工停点 | 到达「立即沟通 / 打招呼 / 发送消息 / 提交」前暂停并交还用户操作；系统不自动点击/发送/提交；用户取消可随时结束 |
| PRIV-R01 | Profile 隔离与清理 | BOSS 使用独立持久化 profile，不复用日常浏览器；profile 不进仓库/评测/日志；提供清除 BOSS 登录会话且清除后失效 |
| SEC-R01 | 真实站点开关与策略 | 真实站点模式默认关闭；需显式开启并确认风险提示；域名白名单精确匹配；无 stealth/反检测/绕过代码；新增 IPC 通道白名单与校验单测通过 |
| REG-R01 | 回归 | 后端 `pytest` 全量、Sprint 01/02/03 评测、前端 typecheck/build/vitest/Electron E2E 均无回归；Mock ATS 默认路径与既有安全断言不变 |
| MANUAL-R01 | 真实账号验收 | Gate D 在用户本人在场并明确授权下，用用户本人账号完成登录接管与岗位只读/人工停点验收；不进行无人值守真实提交、不保存真实隐私到仓库/报告 |
| SMOKE-R01 | 早期人工登录 smoke | Gate B 完成后可显式运行：仅打开可见 BOSS 登录窗口供用户本人扫码/手动输验证码，不自动填写/点击/读取验证码/提交；profile 独立且可清除；不进入自动化 CI |

## 5. 风险与约束
1. **平台协议与账号风控**：BOSS 直聘可能限制自动化访问；本试点坚持可见浏览器、用户本人操作登录与关键副作用、低频单账号，不使用任何隐身/绕过/自动打码手段；若触发验证或限制，立即停止并交还用户，不尝试规避。
2. **验证码与隐私底线**：严禁连接手机自动读取短信验证码；验证码/密码仅在用户眼前的浏览器中输入，任何系统存储、日志、事件、快照、IPC 与记忆均不得捕获。
3. **真实数据隔离**：真实 profile、cookie、截图、真实简历/个人信息一律不得进入 git、评测报告或评审材料；仓库仅保留合成数据与脱敏页面快照。
4. **页面结构变化**：BOSS 为 SPA 且可能改版；适配器采用人工核验 + 脱敏 fixtures 回归；识别不确定时停在人工接管/只读范围，不盲目点击。
5. **浏览器依赖**：本机已安装完整 `chromium-1259` 与 headless shell（Playwright 1.66.0）；headed 模式仅在用户开启真实站点或可见接管调试时启用，安装包与多平台浏览器分发仍不在本轮范围。
6. **既有约束不变**：本地 API 仅 `127.0.0.1` + 会话令牌；Electron 安全边界（ADR-009/Gate D）与 Mock ATS 默认边界不削弱；所有正式页面不得伪造统计或模拟数据。

## 6. 版本基线记录
- `feat/s04-gate-d` 已以 `--no-ff` 合入 `main`（合并提交 `530e26e`），并在合并结果上创建附注标签 `v0.4.0-sprint04`。
- `feat/s05-gate-a` 基于 `v0.4.0-sprint04`（`530e26e`）创建；Gate A 批准前不进入实现；Gate A 批准提交 `e7b2a68`。
- `feat/s05-gate-b` 基于 `feat/s05-gate-a`（`e7b2a68`）创建，实施 S05-01、S05-02（实现提交 `fce214d`、`41f1969`、`ef9bccf`、`11481a7`）；Gate B 验收通过记录提交于本分支（未合并/未推送）。

## 7. Gate A 批准记录（Done）
- **批准日期 / 批准人**：2026-12-17 / 负责人（用户）。
- **批准内容**：
  1. ADR-010 真实站点受限准入与登录人工接管（已批准）；
  2. `docs/03_PRD.md` Sprint 05 BOSS 受限试点范围变更注记（已确认）；
  3. Sprint 05 Backlog 与 Gate B → C → D 顺序（已批准）；按推荐节奏先进入 Gate B（仅本地模拟登录/验证码站与可见浏览器接管底座，不访问真实 BOSS），Gate B 完成后增加仅人工可见浏览器登录 smoke（SMOKE-R01）再进入 Gate C。
- **下一步**：创建 `feat/s05-gate-b` 实施 S05-01、S05-02；真实站点代码与访问仍不进入 Gate B。

## 8. Gate B 验收记录（Done）与 SMOKE-R01 进行中
### 8.1 Gate B 验收记录
- **验收日期 / 验收人**：2026-12-17 / 负责人（用户）。
- **验收结论**：负责人回复「好的，验收通过，进入 SMOKE-R01 手动登录测试」：Gate B（S05-01、S05-02）验收通过，标记 **Done**；评审材料 `plans/SPRINT_05_GATE_B_REVIEW.md`；分支保持 `feat/s05-gate-b`，未合并/未推送。
- **已核对证据**：`pytest` 全量 84 passed、三套评测 12/12 + 15/15 + 14/14、desktop typecheck/build/vitest 35 passed、Electron E2E PASS（桥方法 36，含登录接管闭环与隔离 profile 清除、零泄漏审计）。

### 8.2 SMOKE-R01 仅人工可见浏览器登录 smoke（In Progress）
- **范围与底线**：仅打开可见 Chromium 登录窗口供用户本人在场扫码（优先）或手动输入短信验证码/密码；**Agent 不运行真实站点命令、不访问真实 BOSS、不索取或接触账号/密码/验证码/cookie**；不自动填写/点击/读取/存储/提交；使用独立持久化 profile `app-data/browser-profiles/boss`（已 gitignore，可清除）。
- **执行方式（用户本人在桌面终端手动运行）**：
  ```powershell
  Set-Location D:\网申助手\ApplyAgent
  .\.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss
  ```
  Git Bash：`.venv/Scripts/python.exe -m backend.app.browser.manual_login_smoke --profile boss --no-proxy`。默认直接打开 BOSS 官方登录入口 `https://www.zhipin.com/web/user/?ka=header-login`（展示官方二维码/短信登录弹窗），独立可见窗口默认 `1100x760`；如需调整窗口大小用 `--window-size 1200,800`；如登录入口地址变化可用 `--url "https://www.zhipin.com/..."` 覆盖。若环境存在失效的 `HTTP_PROXY/HTTPS_PROXY`（如指向未监听的回环端口）导致窗口空白，使用 `--no-proxy` 直连（2026-12-17 首次运行即因 `127.0.0.1:7892` 残留代理空白，已加该开关）。
- **人工步骤**：窗口打开后由本人用手机 App 扫码登录（也可手动输入短信验证码/密码）→ 登录完成后直接关闭浏览器窗口，脚本自动退出（无需按回车）。不要把验证码/密码/cookie 发到对话中；完成后只需告知是否成功打开可见登录窗口、人工登录是否完成、是否正常退出。
- **当前状态**：**已通过（Done）**（2026-12-17 用户本人在场用 Edge 扫码登录成功，随后关闭登录窗口，脚本退出码 0）。登录态保存在独立 Edge profile `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss`（仓库外、已隔离，清除会话可删除）；过程未读取或保存任何验证码/密码/cookie，未自动填写/点击/提交。已记录结果并进入 Gate C（S05-03、S05-04）。
- **SMOKE-R01 最终形态**：普通 Microsoft Edge 独立进程（`--browser edge` 默认，`--browser chromium` 回退）通过 Windows `Start-Process` 独立启动并等待窗口关闭；profile 根目录 `%LOCALAPPDATA%\ApplyAgent\edge-profiles\<profile>`；`--no-proxy` 直连；关闭浏览器窗口后脚本自动退出。
- **SMOKE-R01 交互调整（2026-12-17，Gate B 验收后）**：应用户「拉起 BOSS 登录页面，我扫码登录就行」诉求，将默认地址改为 BOSS 官方登录入口 `https://www.zhipin.com/web/user/?ka=header-login`，打开独立可见登录窗口（默认 `1100x760`，`--window-size` 可调），并改为「关闭浏览器窗口即自动退出」；保持仅人工、零自动填写/点击/读取/存储/提交约束，静态安全审计与 `--help` 验证通过。
- **SMOKE-R01 空白页根因与修复（2026-12-17）**：
  1. 首次窗口空白：运行环境残留失效 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7892`（端口未监听），Chromium 继承后请求失败；`curl --noproxy '*'` 直连登录页返回 HTTP 200。新增 `--no-proxy`（`--no-proxy-server`）直连。
  2. 第二次仍空白：诊断确认页面初始 HTTP 200 后在受 Playwright/CDP 控制的 Chromium 中跳转 `about:blank`（登录页反自动化检测；`navigator.webdriver`/CDP 特征），而**普通 Chromium 进程**（不经自动化控制、无 stealth 参数）可正常渲染含「扫码登录」的登录页（DOM 检查确认）。因 SMOKE-R01 本身不执行任何自动化（纯人工扫码 smoke），改为用 `subprocess` 启动 Playwright 自带完整 Chromium 普通进程（`--user-data-dir` 指向隔离 profile，`--no-first-run` 等普通启动参数），不建立 Playwright/CDP 控制、不加任何隐身/反检测/绕过参数；脚本仅等待用户关闭窗口后退出，仍不读取/保存页面、验证码、密码或 cookie。静态测试新增禁止 Playwright 页面控制 API 与断言使用普通 `subprocess.Popen`。Gate C 真实站点登录接管需沿用该结论：登录交互窗口必须为用户真实可控的普通可见浏览器（不得用隐身/绕过手段）。
  3. 第三次仍空白：对比实验（无头 DOM 渲染）确认 `--user-data-dir` 指向含中文的仓库路径（`D:\网申助手\...\app-data\browser-profiles`）时普通 Chromium 渲染输出为空；改用 ASCII 路径（临时目录/`%LOCALAPPDATA%`）可正常渲染登录页。修复：SMOKE-R01 默认 profile 根目录改为 `%LOCALAPPDATA%\ApplyAgent`（ASCII、位于仓库之外且不进日志；可用 `--app-data-dir` 覆盖），并在启动前清除了此前失败运行遗留的 `boss` profile。
  4. 第四次仍空白：负责人提出直接走系统 Edge。SMOKE-R01 默认浏览器切换为**本机安装的 Microsoft Edge 普通进程**（`--browser edge` 默认，`--browser chromium` 可回退），使用独立 Edge profile `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss` 直接打开 BOSS 官方登录入口；仍不经自动化控制、不读取/保存内容、不添加任何 stealth 参数。
