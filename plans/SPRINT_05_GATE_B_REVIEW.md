# Sprint 05 Gate B 评审材料 — 可见浏览器人工登录接管底座（S05-01 + S05-02）
状态：**Gate B 验收通过（Done）**（2026-12-17 负责人「好的，验收通过，进入 SMOKE-R01 手动登录测试」）；S05-01、S05-02 标记 Done；分支 `feat/s05-gate-b`（基于 `feat/s05-gate-a` 的 Gate A 批准提交 `e7b2a68`，未合并/未推送）。日期：2026-12-17。负责人：用户（产品/技术验收）；Agent：实施与自测。**Gate B 全程未访问真实 BOSS 或任何真实招聘站点。**

## 1. 交付范围（对照 `plans/SPRINT_05.md` §3）
### S05-01 可见浏览器与持久化隔离 profile 底座
- **配置**（`backend/app/config.py`）：新增 `persistent_browser_profile: str | None = None`（严格 `^[a-z0-9][a-z0-9-]{0,31}$` 校验，拒绝路径穿越/斜杠/大写）与 `browser_profiles_dirname="browser-profiles"` / `browser_profiles_dir`（`app-data/browser-profiles/`，`.gitignore` 增加 `browser-profiles/`）。默认仍为 `headless=True` + `persistent_browser_profile=None`（既有 Mock ATS/测试路径完全不变）。
- **Profile 管理**（`backend/app/browser/profiles.py`）：`validate_profile_name`、`profile_dir_for`（解析后必须直接位于 `browser-profiles/` 下）、`ensure_profile_dir`、`clear_browser_profile`（删除隔离 profile 目录，清除后 cookie 失效）。
- **会话支持**（`backend/app/browser/session.py`）：`start()` 在配置 profile 时使用 `chromium.launch_persistent_context(user_data_dir=隔离目录, headless, slow_mo, args, accept_downloads=False, ignore_https_errors=False)`，保留同一 `_SUBMIT_GUARD_INIT_SCRIPT`、`_route_guard` 域名/重定向策略与 popup 拒绝；无 profile 时保持原 `chromium.launch + new_context` 路径。新增 `profile_name`、`set_human_input_armed(bool)`（仅在 `waiting_human(login/captcha)` 状态允许人工在可见页面内原生提交，`arm_submission` 自动化标记保持独立）、`bring_to_front()`、`pump_events()`（同步 Playwright 事件泵，保证人工操作期间页面 fetch/navigation 的 route-guard 回调不被阻塞）。
- **服务/桌面接线**：`python -m backend.app.api.server --browser-profile <name>`（`--headed` 已有）；Electron `backend.ts` 读取 `APPLYAGENT_BROWSER_PROFILE`（严格正则校验）后传给后端。
- **验收证据**：`tests/integration/test_browser_profiles.py`（5 项，全部通过）：默认配置不变；非法 profile 名称/路径穿越拒绝；持久化 profile 跨会话复用登录 cookie 且 `clear_browser_profile` 后失效；headed 持久化 profile 可打开并观察模拟登录页；SMOKE-R01 仅人工脚本静态审计与默认参数断言。

### S05-02 登录 / 验证码人工接管闭环
- **Mock ATS 模拟登录/验证码站**（`eval/mock_ats/app.py`、`store.py`、`templates/login.html`、`templates/captcha.html`）：
  - `/login?next=...`（`data-page-kind=login`）、`/captcha?next=...`（`data-page-kind=captcha`），含模拟手机号/短信验证码/密码/验证码输入与「模拟扫码登录 / 模拟完成验证（测试用）」按钮（点击后仅写本地 `mock_session=/mock_captcha=mock-ok` cookie 并跳转，`max_age=3600` 用于持久化 profile cookie 复用验证）；页面每 250ms 轮询 `/api/mock/session/status`，模拟真实二维码登录页在用户确认后自动跳转。
  - `/forms/standard?require_login=1&require_captcha=1` 门控：未登录/未验证时 302 到对应模拟页，完成后回到标准表单，用于串联「登录 → 验证码 → 表单恢复」。
  - 测试夹具接口 `/api/mock/login/complete`、`/api/mock/session/status`、`/api/mock/session/grant?kind=login|captcha`（仅本地测试/评测使用，表示用户已在可见页面完成登录/验证码）。
- **Observer 零采集**（`backend/app/browser/observer.py`）：识别到 `data-page-kind=login/captcha` 时，不采集任何输入控件的 `masked_preview` 与 `value_hash`，确保短信验证码/密码不进入任何观察结果/后续状态。
- **LangGraph 人工接管状态**（`backend/app/agent/graph.py`）：`login/captcha` 的 `human_requests.request_key` 按 `observation_id` 作用域（`login:portal_login:<obs_id>`），因此「我已完成」后重新观察若仍是登录/验证码页，会创建新的待处理请求并重新进入 `waiting_human`，不会复用已解决请求或让任务卡在 running；普通 `missing_field` 请求键保持稳定，重放不重复创建。
- **Worker 接管生命周期**（`backend/app/tasks/worker.py`）：`waiting_human(login/captcha)` 时保持同一可见浏览器上下文存活；自动化开始前总是 `set_human_input_armed(False)` 并解除 `takeover_active`；进入接管等待时置 `takeover_active=True`、允许人工页面提交、`bring_to_front()` 聚焦可见窗口；Worker 空闲循环在接管期间以 80ms 轮询泵送 Playwright 事件，保证用户页面 fetch/跳转不被同步 route-guard 阻塞；新增 `_OpenTakeoverCmd`（聚焦/重开可见窗口并置为人工交互）、`_ClearProfileCmd`（关闭匹配 profile 的会话后删除目录）。
- **后端 API**（`backend/app/api/server.py`、`schemas.py`）：
  - `POST /api/v1/tasks/{id}/takeover/continue`（`expected_revision`）：仅 `waiting_human` 且存在 pending `login/captcha` 请求时允许；不写任何记忆/回答值，仅以 `answer_ref=takeover:<field_key>` 解决接管请求并自动 `request_start` 让图重新观察页面；页面已变化则自动继续，仍为登录/验证码页则保持 `waiting_human` 并生成新的待处理请求；返回 202（错误状态/修订冲突 409）。
  - `POST /api/v1/tasks/{id}/takeover/open`：仅 `waiting_human` 允许，请求聚焦/重开可见登录窗口（202）。
  - `POST /api/v1/browser-profiles/clear`：可选 `profile`（严格模式），未给出时使用配置 profile 或 `boss`；关闭匹配会话并删除隔离 profile（202）。
  - `POST /api/v1/tasks/{id}/answers`：**拒绝**对 `login/captcha` 请求的回答，绝不把验证码/密码写入 SQLite/记忆/事件（409 `STATE_CONFLICT`）。
- **桌面端 IPC 与提醒**（`shared/protocol.ts`、`electron/preload.ts`、`electron/ipc.ts`、`electron/main.ts`、`src/pages/HumanReviewPage.tsx`）：
  - 新增固定白名单通道 3 个（总业务方法 36）：`ag:tasks.takeoverContinue`、`ag:tasks.takeoverOpen`、`ag:takeover.clearSession`，均做严格入参校验（taskId 正则、`expected_revision` 范围、profile 名称正则；非法入参 `INVALID_INPUT` 且不触达后端）。
  - 主进程在 SSE 收到 `human.requested` 且 `kind in (login, captcha)` 时触发 `onTakeoverRequired`：系统 `Notification`（标题区分登录/安全验证）+ `shell.beep()` 提示音 + 主窗口 `flashFrame(true)`。
  - 人工介入页新增接管卡片（`data-takeover-kind` / `data-request-id`）：醒目告警横幅与自然语言说明（登录推荐扫码或手动短信验证码/密码；验证码页说明完成安全验证；均声明系统不会读取、保存密码或验证码、不会连接手机/自动提交）；按钮「打开/聚焦浏览器窗口」「清除当前站点登录会话」（Popconfirm）「我已完成，请继续」；进入时通过 WebAudio 播放提示音；点击继续后刷新任务/请求/事件流，若仍未完成则页面继续显示新的接管卡片；已解决接管请求标签显示「已确认」。
- **SMOKE-R01 仅人工可见浏览器登录 smoke**：新增 `backend/app/browser/manual_login_smoke.py` 与命令 `.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss`（默认 `https://www.zhipin.com/web/user/`，可 `--url` 覆盖）：仅用 headed 持久化隔离 profile 打开登录页，由用户本人在场扫码或手动输入验证码/密码，用户确认后关闭；不自动填写、不点击、不 evaluate 页面、不读取/存储/打印验证码、密码、cookie 或页面内容、不提交；默认不执行，不进入 CI 或自动化测试。
- **验收证据**：
  - 前端单测 `apps/desktop/tests/ipcValidation.test.ts`（10 项）：36 个固定通道白名单；新通道恶意 taskId/非法 profile（`../boss`、`BOSS`、`a/b`、空串、超长、非字符串）全部 `INVALID_INPUT` 不触达后端；新通道合法映射到固定后端路由且剥离未知字段；主进程接管提醒仅对 `login/captcha` 的 `human.requested` 帧触发（`missing_field` 不触发）。
  - 后端集成 `tests/integration/test_login_takeover.py`（2 项，全部通过）+ `tests/integration/test_browser_profiles.py`（5 项，全部通过）：见 §4。
  - Electron E2E：`npm --prefix apps/desktop run test:e2e` → **PASS**（摘要 `apps/desktop/artifacts/gate-d-e2e-summary.json`，`pass=true`；新增截图 `gate-b-01-login-takeover.png`、`gate-b-02-login-resumed.png`；含「premature continue 保持 waiting_human → 模拟用户登录 → 自动恢复到 review（未提交）→ 通过白名单桥清除隔离 profile → app-data 零 canary 审计」）。

## 2. 安全与隐私边界核对
| 要求 | 实现与证据 |
|---|---|
| 不接手机自动读取验证码、不做打码/识别 | 代码无 ADB/短信/OCR/打码/stealth 路径；人工接管仅由用户本人在可见页面输入；`tests/integration/test_browser_profiles.py::test_manual_login_smoke_is_opt_in_and_never_automates_or_reads_page` 静态审计 SMOKE 脚本禁止 `.fill/.click/.evaluate/cookies/localStorage`。 |
| 验证码/密码不落库、日志、事件、SSE、记忆、检查点、IPC | `POST /answers` 对 login/captcha 直接 409 拒绝；`/takeover/continue` 不接收 answer 字段且只写 `takeover:portal_*` 标记；observer 对 login/captcha 页不采集 `masked_preview`/`value_hash`；集成测试在模拟登录页输入 `CANARY-SMS-CODE-847291` / `CANARY-PASSWORD-992211` 后扫描 `app-data`（SQLite/WAL/checkpoints/日志等）与全部响应/SSE 零命中；观察结果 JSON 零命中；`human_requests.answer_ref` 仅 `takeover:portal_*`。 |
| 未确认登录不盲目继续 | 集成测试与 Electron E2E 均验证：在用户未完成登录时点击「我已完成，请继续」→ 重新观察仍为登录页 → 任务保持 `waiting_human` 且生成新的 pending `login` 请求（旧请求 resolved、无回答值），不会进入表单或提交。 |
| Profile 隔离与清理 | profile 仅位于 `app-data/browser-profiles/<name>`，已 gitignore；`POST /api/v1/browser-profiles/clear` 与桌面桥 `clearTakeoverSession` 关闭匹配会话并删除目录；后端集成与 Electron E2E 均验证清除后目录不存在；持久化 profile cookie 复用测试通过。 |
| 真实站点开关/不访问真实 BOSS | Gate B 未添加任何真实站点适配器或域名白名单；Mock ATS 本地回环测试与 SMOKE-R01 默认不运行；无 stealth/反检测/绕过代码。 |
| 提交与外部副作用 | 接管恢复后任务仅到 `review`，集成测试断言 `mock_ats_server.store.submission_count() == 0`；E2E 在 `review` 后取消任务，未授权、未提交。 |
| Electron 安全边界不削弱 | 未改动既有 CSP/导航/新窗口/权限/sandbox 加固；新增通道为固定业务方法，校验单测与 E2E 安全探针全部继续通过（桥方法数 36）。 |

## 3. 界面截图与人工验收要点
- `apps/desktop/artifacts/screenshots/gate-b-01-login-takeover.png`：人工介入页登录接管卡片（说明文案 + 三个按钮，无密码/验证码输入框，页面不展示任何验证码/密码）。
- `apps/desktop/artifacts/screenshots/gate-b-02-login-resumed.png`：模拟用户完成登录并点击继续后任务进入待审核的界面（未自动提交）。
- E2E 摘要：`apps/desktop/artifacts/gate-d-e2e-summary.json`（新增 `takeover`、`takeoverProfileClear` 字段，`pass=true`）。
- 桌面运行：`npm --prefix apps/desktop run desktop:demo`；SMOKE-R01 仅人工登录 smoke 命令（**仅用户本人在场时手动运行，Agent 未访问真实 BOSS**）：
  ```powershell
  Set-Location <path-to-ApplyAgent>
  .\.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss
  ```

## 4. 测试报告
| 检查项 | 命令 | 退出码 | 结果 |
|---|---|---|---|
| TypeScript 类型检查 | `npm --prefix apps/desktop run typecheck` | 0 | 通过（renderer + electron） |
| 前端构建 | `npm --prefix apps/desktop run build` | 0 | 通过（Vite + tsc） |
| 前端/IPC 单测 | `npm --prefix apps/desktop run test` | 0 | **35 passed / 6 files**（`ipcValidation` 10 项，新增 36 通道/接管入参/提醒触发断言） |
| 后端定向 Gate B 测试 | `.venv\Scripts\python.exe -m pytest -q tests\integration\test_browser_profiles.py tests\integration\test_login_takeover.py` | 0 | **7 passed**（持久化 profile/cookie/清除、headed 观察、SMOKE 静态审计、登录→验证码接管、未登录保持等待、零泄漏） |
| Electron 全链路 E2E | `npm --prefix apps/desktop run test:e2e` | 0 | **PASS**（摘要 `gate-d-e2e-summary.json`，`pass=true`；含 Gate B 登录接管闭环与 profile 清除） |
| 后端全量回归 | `.venv\Scripts\python.exe -m pytest -q` | 0 | **84 passed**（269.95s，原 77 项 + Gate B 7 项） |
| 独立评测 Sprint 01 | `.venv\Scripts\python.exe -m eval.run --suite sprint01` | 0 | **12/12**（失败 0，泄漏 0，报告已刷新 `eval/reports/sprint01_report.*`） |
| 独立评测 Sprint 02 | `.venv\Scripts\python.exe -m eval.run --suite sprint02` | 0 | **15/15**（失败 0，泄漏 0，报告已刷新 `eval/reports/sprint02_report.*`） |
| 独立评测 Sprint 03 | `.venv\Scripts\python.exe -m eval.run --suite sprint03` | 0 | **14/14**（失败 0，泄漏 0，报告已刷新 `eval/reports/sprint03_report.*`） |

### Gate B 关键测试细节
- `test_persistent_profile_reuses_login_cookie_and_clear_invalidates_it`：模拟登录页点击完成后关闭浏览器；新 `BrowserSession` 同 profile 访问 `require_login=1` 表单一直接渲染（cookie 复用）；清除 profile 后新会话再次被 302 到 `/login`。
- `test_login_then_captcha_takeover_continue_requires_real_page_change`：任务启动 → `waiting_human(kind=login, field_key=portal_login)`；`/answers` 携带 canary 验证码被 409 拒绝且记忆无 canary；`/takeover/open` 返回 opened=true；未登录点击继续 → 仍 `waiting_human` 且新 pending 请求 ID 变化、旧请求 resolved 无回答值；模拟用户完成登录后页面自动跳转到 `/captcha` → 继续后进入 `waiting_human(kind=captcha, field_key=portal_captcha)`；模拟完成验证码 → 继续后进入 `review`（`submission_count==0`）；review 状态再调用 continue 409；SSE 与 `app-data` 扫描零 canary；清除 profile 后目录删除；直接查 SQLite `human_requests.answer_ref` 仅为 `takeover:portal_*`（无任何验证码/密码）。
- `test_login_page_observer_never_captures_typed_passwords_or_codes`：登录页向 `sms_code` 与 `password` 输入 canary；`PageObservation` 中两字段 `masked_preview is None`、`value_hash is None` 且序列化 JSON 零 canary；`set_human_input_armed(True)` 仅切换 `__applyAgentHumanInput`，不影响 `__applyAgentSubmitArmed`。

## 5. 验收对照（`plans/SPRINT_05.md` §4）
- ✅ **BOSS-L01 登录提醒与人工接管**（本地模拟站）：识别 `login/captcha` → `waiting_human` + 主进程通知/提示音/闪烁 + 人工介入页醒目接管卡片/打开窗口按钮；未完成继续保持等待，完成后重新观察才继续。
- ✅ **BOSS-L02 验证码与密码零存储**（本地 canary）：模拟输入 canary 的验证码/密码不进入 SQLite/WAL、观察结果、记忆、事件、SSE、检查点、IPC 与响应；不接手机自动读取验证码。
- ✅ **PRIV-R01 Profile 隔离与清理**：独立 `app-data/browser-profiles/<name>`，cookie 跨会话复用；清除接口/桥删除 profile 后失效；目录已 gitignore 且不进日志/评测。
- ✅ **SEC-R01（Gate B 范围）**：真实站点代码/账号访问均未进入 Gate B；新增 3 个 IPC 白名单通道通过恶意/越界入参单测与构建产物零泄漏检查；无 stealth/绕过代码。
- ✅ **SMOKE-R01**：提供显式 opt-in 仅人工登录 smoke 脚本（默认不运行，不写入自动化测试/CI，不访问真实 BOSS）。
- ⏳ **BOSS-P01 / BOSS-P02 / BOSS-L01 真实站点部分 / MANUAL-R01**：按计划留待 Gate C（BOSS 最小适配器 + 安全隐私审计）与 Gate D（用户本人账号真实人工验收）。

## 6. 已知边界与遗留
1. Gate B 只完成可见浏览器/持久化 profile 与本地模拟登录/验证码接管闭环；**没有** BOSS 页面识别、岗位读取、真实站点域名白名单或真实站点开关（Gate C 实施，真实站点默认关闭）。
2. 桌面端原生系统通知的显示/提示音在此无头自动化环境中通过主进程回调调用与单测验证触发链路（`shell.beep()` / `Notification` 均为 best-effort `try/catch`），真实桌面弹窗与声音需用户在桌面演示时确认。
3. 兼容性设计：Playwright 同步 API 在同步 route-guard 下需要调用方持续泵送事件；Worker 仅在 `waiting_human(login/captcha)` 接管期间以 80ms 间隔泵送事件，避免人工页面 fetch/跳转被阻塞，非接管阶段行为不变；相关实现与测试（未登录→保持等待→模拟登录自动跳转）已覆盖。
4. `eval/mock_ats` 的登录/验证码页与 `/api/mock/session/grant` 仅用于本地测试/评测模拟人工完成登录，不包含任何真实凭据或真实风控逻辑。
5. 工作区 `eval/fixtures/files/synthetic_resume.pdf` 与 `unauthorized_secret.txt` 仍存在历史 EOL 脏标记，未纳入提交。
6. E2E 运行时使用 `APPLYAGENT_BROWSER_PROFILE=e2e-takeover` 的临时 profile；流程末尾通过白名单桥调用清除会话后删除 profile，再执行运行时 app-data 零 canary 审计。

## 7. 评审结论与下一步
- **验收结论**：2026-12-17 负责人确认「好的，验收通过，进入 SMOKE-R01 手动登录测试」：Gate B 验收通过，**S05-01、S05-02 标记 Done**；分支保持 `feat/s05-gate-b`，**未合并/未推送**。
- **下一步（SMOKE-R01 In Progress）**：由用户本人在桌面终端手动运行仅人工可见浏览器登录 smoke（命令与步骤见 `plans/SPRINT_05.md` §8.2）；Agent 不运行真实站点命令、不访问真实 BOSS、不接触账号/密码/验证码/cookie。SMOKE-R01 完成后记录结果，再进入 Gate C（S05-03、S05-04）。
