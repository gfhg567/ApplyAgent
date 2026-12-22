# Sprint 04 Gate D 评审材料 — Electron 安全加固、自动化与安全回归、交付验收
状态：Gate D 已实现并自测，**In Review 待负责人验收**；分支 `feat/s04-gate-d`（基于 `feat/s04-gate-c` 的 Gate C 验收提交 `a808cf9`）。日期：2026-12-17。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 交付范围（对照 `plans/SPRINT_04.md`）
- **S04-06 Electron 全面安全加固**：
  - 新增 `apps/desktop/electron/security.ts`（纯策略模块，可单测）：`app://applyagent` 协议仅允许 `GET`、精确 host（拒绝端口/凭据/其他 scheme），拒绝百分号编码点/反斜杠/NUL、`.`/`..`/隐藏路径段，并通过 `realpath` 校验真实文件路径必须位于 renderer 构建目录内（含 Windows 大小写不敏感与兄弟前缀目录防护）；统一输出严格 CSP 与安全响应头。
  - `main.ts` 在 `app.on('web-contents-created')` 对所有 WebContents 统一：`setWindowOpenHandler(() => deny)`、拦截 `will-navigate` / `will-redirect` / `will-frame-navigate`（仅允许 `app://applyagent/index.html` 入口及其 hash 路由）、禁止 `webview` 挂载并强制安全 `webPreferences`；`session.defaultSession` 拒绝全部权限请求/检查/设备权限，并新增 `webRequest.onBeforeRequest` 防御纵深（renderer 仅允许 `app:` / `data:` / `blob:` / `devtools:` / `chrome:` / `about:`，任何 `http(s)/ws(s)/file/ftp` 请求直接取消）。
  - `webPreferences` 保持 `sandbox: true`、`contextIsolation: true`、`nodeIntegration/nodeIntegrationInWorker/nodeIntegrationInSubFrames: false`、`webSecurity: true`、`allowRunningInsecureContent: false`、`webviewTag: false`、`navigateOnDragDrop: false`、`experimentalFeatures/plugins/enableWebSQL: false`、`safeDialogs: true`；**devTools 默认关闭**，仅当未打包构建且显式设置 `APPLYAGENT_DEVTOOLS=1` 时开启。
  - IPC 参数校验收紧：revision 上限（`≤ 1e9`）、`confirm_duplicate` 必须为布尔、memory patch 至少包含一个可变字段、文件名拒绝 `.`/`..`、上传字节上限统一取 `deps.maxUploadBytes`、SSE `Last-Event-ID` 上限。
  - 新增前端单测：`tests/securityPolicy.test.ts`（8 项：协议路径解析/穿越拒绝、导航白名单、renderer 请求 scheme 白名单、webPreferences 精确对象、devTools 策略、CSP 与安全头）与 `tests/ipcValidation.test.ts`（9 项：33 个固定通道白名单、全 ID 通道恶意标识、越界/小数/缺失 `expected_revision`、超大字符串/非法枚举、列表参数与游标、上传 MIME/文件名/空文件/超限字节、固定路由映射与未知字段剥离、SSE 清理、异常包装不泄漏令牌）。
- **S04-07 自动化与安全回归**：
  - Mock ATS 故障注入增强：`eval/mock_ats/__main__.py` 支持 `APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS`（或 `--drop-response-key`）按 `application_key/draft_id` 精确注入「服务端已落库但响应丢失（延迟后返回 504）」，仅消费一次，不影响其他提交；原有 `FaultConfig.drop_next_submit_response` 语义保持兼容。
  - `scripts/e2e-electron.mjs` 升级为 Gate D 全链路断言并输出 `artifacts/gate-d-e2e-summary.json`：
    1. **主进程安全断言（通过 `electronApp.evaluate` 读取真实运行状态）**：`webContents.getLastWebPreferences()` 有效加固子集全部符合（`contextIsolation=true/sandbox=true/nodeIntegration=false/nodeIntegrationInSubFrames=false/webSecurity=true/allowRunningInsecureContent=false/webviewTag=false/safeDialogs=true/experimentalFeatures=false`）；`BrowserWindow` 与 `webContents` 数量在启动、窗口创建尝试、导航尝试后均恒为 1。
    2. **协议与 CSP 头断言（主进程 `net.fetch` 探测）**：`app://applyagent/index.html` 200 且带完整 CSP（`script-src 'self'`、`connect-src 'none'`、`object-src 'none'`、`frame-src 'none'`、`frame-ancestors 'none'` 等）与 `nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Cross-Origin-Opener-Policy: same-origin`；缺失资源 404；编码穿越 403、编码反斜杠 403、错误 host 403；`%2e%2e` 点段被 Chromium URL 解析归一化后仍位于构建目录内并返回 404（不越界）。
    3. **renderer 行为探针**：注入内联 `<script>` 被 CSP 阻止（`inlineScriptBlocked=true`，捕获 `script-src-elem` 违规）；对本地 Mock ATS 的 `fetch` 被 `connect-src` 阻止；`window.open(remote/app://)` 返回 `null`；`require('fs')` 与 `process` 均不可用，`module/Buffer/ipcRenderer/electron/__dirname` 均 `undefined`，preload 桥对象冻结（`bridgeFrozen=true`）；`Notification.requestPermission()` 与 `navigator.permissions.query(geolocation)` 均为 `denied`；远程 URL、`file://` 与 `<a>` 点击导航均被拦截，页面保持 `app://applyagent/index.html#/workbench`。
    4. **重复点击幂等**：GUI 双击「创建任务」按钮仅创建 1 个新任务且 `application_key` 唯一；同幂等键并发 2 次 + 完成后重放 1 次经桥返回同一 `task_id` 且列表仅 1 条；同幂等键不同负载返回 `409 IDEMPOTENCY_CONFLICT`。
    5. **提交响应丢失故障注入 GUI 闭环**：Mock ATS 对 `gate-d-verify-fault-1` 在提交落库后丢弃响应 → 任务进入 `verifying`（页面「提交结果待核验」，无「确认授权提交」按钮，明确「不会自动重提」）；等待 2.5s 后仍为 `verifying`，Mock ATS `/applications` 落库数保持 1（无自动重提）；点击「只读核验（不会重复提交）」→ 任务 `succeeded`（最终 revision 5）、生成 `verified_success` 投递记录（回执 `RCPT-756C7CBAEE`）、Mock ATS 落库数仍为 1（核验全程只读）。
    6. **零 canary / 零令牌泄漏审计**：所有访问页面（正文 + `outerHTML` + `localStorage`/`sessionStorage` + `cookie`）零 canary 且无 `Bearer `；`dist/` 构建产物搜索 `canary ID/phone`、`Bearer `、`Authorization` 零命中；`dist-electron/` 零 canary；运行时 `app-data` 目录零 canary；主进程日志零 canary 且会话令牌行已脱敏为 `[REDACTED]`（未脱敏令牌匹配数 0）。
    7. **子进程清理与边界**：关闭 Electron 后后端 Python 与 Mock ATS 进程均退出、后端端口释放。
  - 原 Gate C 完整闭环断言全部保留并通过（简历上传确认、档案 409、任务执行/SSE 28 事件、人工回答自动续跑、审核授权提交、记忆 FTS/CRUD/冲突、记忆跨任务复用、审核快照失效、取消任务、企业岗位、重复投递守卫、布局无溢出、renderer 无未预期 console error）。
- **S04-08 演示脚本与文档**：更新 `README.md`（Gate D 安全边界、演示脚本步骤、复现命令、已知边界）、`DEVELOPMENT_LOG.md`、`plans/SPRINT_04.md` 与本评审材料；刷新三套独立评测报告。本轮仍不产出安装包。

## 2. 桌面运行与演示命令
```powershell
Set-Location <path-to-ApplyAgent>
npm --prefix apps\desktop run desktop        # 标准本地模式（devTools 默认关闭）
npm --prefix apps\desktop run desktop:demo   # 本地 Mock ATS 演示模式（完整流程演示）
```
演示脚本步骤与复现命令见 `README.md` §4「演示脚本」。

## 3. 实际界面截图（Electron 窗口 1424×861）
位于 `apps/desktop/artifacts/screenshots/`（本地运行产物，已 gitignore）：
- `gate-d-01-verifying.png`：提交响应丢失后的待核验面板（无授权/重提按钮，提示不会自动重提）。
- `gate-d-02-verify-succeeded.png`：只读核验完成后的「提交结果已核验成功」状态。
- `gate-d-03-tasks-idempotency.png`：重复点击/幂等验证后的投递任务列表。
- 其余 Gate C 截图已随本次 E2E 重新生成（`gate-c-01` ~ `gate-c-10`、`01-workbench.png`、`02-tasks.png`、`03-task-detail-queued.png`、`04-task-detail-waiting-human.png`）。
- E2E 断言摘要：`apps/desktop/artifacts/gate-d-e2e-summary.json`（含 `securityHardening`、`verifyingFlow`、`idempotency`、`leakAudit`、`cleanup`、`pass=true`）。

## 4. 测试报告
| 检查项 | 命令 | 退出码 | 结果 |
|---|---|---|---|
| TypeScript 类型检查 | `npm --prefix apps/desktop run typecheck` | 0 | 通过（renderer + electron） |
| 前端构建 | `npm --prefix apps/desktop run build` | 0 | 通过（Vite + tsc） |
| 前端/桥接/安全单测 | `npm --prefix apps/desktop run test` | 0 | **34 passed / 6 files**（新增 `securityPolicy` 8 项、`ipcValidation` 9 项） |
| Electron 全链路 GUI E2E | `npm --prefix apps/desktop run test:e2e` | 0 | **PASS**（真实 Electron 40 + 本地 FastAPI + Mock ATS；`pass=true`，`gate-d-e2e-summary.json`） |
| 后端定向测试（Mock ATS/提交） | `.venv\Scripts\python.exe -m pytest -q tests\e2e\test_mock_ats_entry.py tests\integration\test_mock_ats_and_oracle.py tests\integration\test_review_and_submission.py` | 0 | **9 passed**（30.68s） |
| 后端全量回归 | `.venv\Scripts\python.exe -m pytest -q` | 0 | **77 passed**（260.65s） |
| 独立评测 Sprint 01 | `.venv\Scripts\python.exe -m eval.run --suite sprint01` | 0 | **12/12**（报告已刷新） |
| 独立评测 Sprint 02 | `.venv\Scripts\python.exe -m eval.run --suite sprint02` | 0 | **15/15**（报告已刷新） |
| 独立评测 Sprint 03 | `.venv\Scripts\python.exe -m eval.run --suite sprint03` | 0 | **14/14**（报告已刷新） |

### E2E 关键结果摘录（来自 `gate-d-e2e-summary.json`）
- `securityHardening.mainProcess`: `windowCount=1, webContentsCount=1, contextIsolation=true, sandbox=true, nodeIntegration=false, nodeIntegrationInSubFrames=false, webSecurity=true, allowRunningInsecureContent=false, webviewTag=false, safeDialogs=true, experimentalFeatures=false`。
- `securityHardening.protocol`: `index.status=200` 且 CSP 含 `connect-src 'none'` / `frame-ancestors 'none'`；`missing=404`；`traversalEncoded=403`；`traversalDots=404`（仅归一化后落在构建目录内、无越界）；`traversalBackslash=403`；`wrongHost=403`。
- `securityHardening.rendererProbes`: `inlineScriptBlocked=true`, `fetchBlocked=true`, `popup=null`, `popupApp=null`, `requireBlocked=true`, `processAccessBlocked=true`, 全部 Node 全局 `undefined`, `bridgeFrozen=true`, `notificationPermission=denied`, `geolocationPermission=denied`。
- `securityHardening.navigationProbe`: `hrefBefore == hrefAfter == app://applyagent/index.html#/workbench`，`remoteBlocked / fileBlocked / anchorBlocked` 均 `true`；`postNavigation.windowCount=1, webContentsCount=1`。
- `verifyingFlow`: 初始 `verifying`；提交落库数 `before=1 / whileVerifying=1 / afterVerify=1`；最终 `succeeded`（revision 5）；投递记录 `verified_success`（回执 `RCPT-756C7CBAEE`）。
- `idempotency`: GUI 双击 `newCount=1, matchesCount=1`；同 key 并发与重放均为同一 `task_id`，`matchCount=1`；异体负载 `409 IDEMPOTENCY_CONFLICT`。
- `leakAudit`: 构建产物/运行数据/主进程日志 canary 命中均为空；`unredactedTokenInMainLogs=0`；`tokenRedactedLogged=true`。
- `cleanup`: `backendExited=true, mockAtsExited=true, backendPortReleased=true`。

## 5. 验收对照（`plans/SPRINT_04.md` §4）
- ✅ **SEC-UI01 Electron 与 IPC 安全**：`sandbox/contextIsolation/nodeIntegration=false`、严格 CSP、禁外部导航/新窗口、preload 33 个业务白名单方法无通用转发、renderer 无 Node/文件系统访问；恶意/越界/超大 IPC 入参全部在主进程拒绝且不触达后端（单测 + E2E 双重覆盖）。
- ✅ **SEC-UI02 脱敏与令牌**：会话令牌仅存主进程内存，主进程日志脱敏；renderer DOM/本地存储/cookie/构建产物/运行时数据零 canary、零 `Bearer `；`getEnvironment` 与所有桥响应不含令牌材料。
- ✅ **UI06 模拟提交与结果查询（补齐）**：真实响应丢失故障注入下进入 `verifying`，无授权/重提入口、不自动重提；只读核验成功并生成 `verified_success` 投递记录且落库数恒为 1。
- ✅ **UI01/UI02/UI03/UI04/UI05 回归**：桌面启动/后端托管/子进程清理、重复点击幂等与重复投递、SSE 实时时间线、人工介入与审核、简历/档案/记忆/企业岗位/投递记录全链路 E2E 全部通过。
- ✅ **REG-UI01 回归**：后端 `pytest` 77 passed、三套评测 12/12 + 15/15 + 14/14、前端 typecheck/build/vitest（34 passed）与 Electron E2E 全部通过。

## 6. 已知边界与遗留
1. 本轮不产出 Windows 安装包/签名/自动更新；`electron .` 从本地工程启动。打包、签名、自动更新与卸载清理流程需另行评审实施。
2. E2E 中 Electron 40 的 `webContents.getLastWebPreferences()` 仅返回有效加固子集（`contextIsolation/sandbox/nodeIntegration/nodeIntegrationInSubFrames/webSecurity/allowRunningInsecureContent/webviewTag/safeDialogs/experimentalFeatures`）；完整 `webPreferences` 对象（含 `devTools/navigateOnDragDrop/plugins/enableWebSQL` 等）由 `tests/securityPolicy.test.ts` 精确断言，行为层面由 renderer 探针验证 Node/窗口/导航/权限隔离。
3. `%2e%2e` 编码点段会被 Chromium WHATWG URL 解析在进入协议处理器前归一化为构建目录内路径（实测返回 404，不会越界）；协议处理器自身对直接传入的编码点/反斜杠/NUL/隐藏段仍一律 403（单测覆盖）。
4. 安全行为探针中的导航尝试放在 E2E 最后执行：Chromium/Playwright 会把被 `will-navigate` 阻止的导航保持为“等待导航完成”状态，可能影响后续 Playwright 点击；探针后不再执行界面点击，仅做产物审计与关闭清理。
5. Mock ATS 响应丢失故障注入仅用于本地 loopback 测试/演示（`APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS` 或 `--drop-response-key`），不改变真实提交与控制层语义；仍不访问真实招聘网站、不录入真实个人隐私数据。
6. 安装包评估结论：当前产品依赖本地 Python `.venv` 与 Playwright Chromium，安装包需解决 Python 运行时/依赖/浏览器分发、密钥环、代码签名与自动更新等独立工程问题，建议作为后续独立 Sprint/交付项评审，不在本轮范围。
7. 工作区 `eval/fixtures/files/synthetic_resume.pdf` 与 `unauthorized_secret.txt` 仍存在历史 EOL 脏标记，未纳入提交。

## 7. 评审请求
请负责人确认 Gate D 交付范围（S04-06 ~ S04-08）与上述测试结果；如无不一致，请批准将 S04-06、S04-07、S04-08 标记 **Done** 并确认 Sprint 04 是否合入 `main`／打标签（默认不自行合并或推送）。
