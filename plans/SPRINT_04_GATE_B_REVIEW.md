# Sprint 04 Gate B 评审材料 — 桌面工作台骨架、主进程代理桥与投递任务中心
状态：Gate B 已实现并自测，**In Review 待负责人验收**；分支 `feat/s04-gate-b`（基于 `feat/s04-gate-a` 的 `0b239c5`，包含 `v0.3.0-sprint03` 合并基线）。日期：2026-12-16。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 交付范围（对照 `plans/SPRINT_04.md`）
- **S04-01（Gate B 提前项）**：React + TypeScript + Vite + Ant Design 工程骨架；三栏布局（左侧导航 / 中间工作区 / 右侧任务协作面板，可折叠）；统一 API 客户端（错误信封映射、幂等键、乐观锁 `expected_revision`、SSE 重连去重）；**最小 Electron 主进程 + 本地 FastAPI 后端进程托管（随机端口、令牌仅主进程持有、健康就绪、退出清理）+ preload 业务级白名单 IPC（33 个方法，无通用 HTTP/IPC 转发）**。
- **S04-02**：**求职工作台**（真实待处理事项、指标、投递准备、最近任务、最近投递）与**投递任务中心**（真实列表筛选/搜索/游标分页、创建任务弹窗、本地 Mock ATS 快捷填充、重复投递 409 提示与跳转、幂等键重试复用、任务详情、乐观锁控制与 409 刷新提示、SSE 实时事件时间线、人工请求只读视图、脱敏审核快照只读视图、右侧任务协作面板）。
- **后端配套**：`GET /api/v1/resumes` 脱敏简历版本列表；`python -m eval.mock_ats` 独立 Mock ATS 入口（桌面演示模式使用）。
- **明确未在 Gate B 交付**：人工介入与投递审核页面、我的简历、个人档案、AI 记忆、企业岗位、投递记录页面（占位页）；完整 GUI 提交闭环；Electron 全面安全加固与完整 E2E；安装包（Gate C / Gate D 范围）。

## 2. 桌面运行方式（一条命令）
```powershell
Set-Location <path-to-ApplyAgent>

# 首次安装依赖（版本已锁定；如本机代理变量指向未运行的代理，仅在本窗口临时清空）
# npm --prefix apps\desktop install
npm --prefix apps\desktop run desktop        # 标准本地模式
npm --prefix apps\desktop run desktop:demo   # 本地 Mock ATS 演示模式（创建任务弹窗可一键填充模拟表单链接）
```
- 启动流程：主进程先构建并启动 Electron → 选择随机回环端口 → 启动 `python -m backend.app.api.server --host 127.0.0.1 --port <随机> --app-data-dir <userData>/app-data`（demo 模式额外启动本地 Mock ATS 并附加 `--allow-loopback-jobs`）→ 解析启动日志中的随机会话令牌（仅保存在主进程内存）→ 轮询 `/api/v1/health` 就绪 → 加载 `app://applyagent/index.html`。
- 关闭流程：`before-quit` 中止全部 SSE 订阅并清理后端与 Mock ATS 子进程树，退出时校验端口释放；异常退出有 `process.on('exit')` 兜底。
- 本地数据目录默认 `%APPDATA%/ApplyAgent/app-data`（可用 `APPLYAGENT_APP_DATA_DIR` 覆盖，测试使用临时目录）。

## 3. 安全架构摘要（ADR-009 落地）
- **令牌隔离**：`session_token` 仅存在主进程 `BackendClient` 内存；preload 不暴露任何 HTTP/通用 IPC 转发；renderer 无法获得令牌。
- **白名单 IPC**：`shared/protocol.ts` 定义 33 个业务方法（健康、企业/岗位、简历/档案、记忆、任务创建/查询/控制/人工回答/审核/审批/核验、投递记录、SSE 订阅/取消）；`electron/ipc.ts` 对每个通道独立注册并严格校验参数（ID 正则防路径遍历、枚举、长度、上传大小与 PDF MIME、幂等键格式），固定映射到后端路由。
- **窗口安全**：`contextIsolation: true`、`sandbox: true`、`nodeIntegration: false`、`webSecurity: true`、`webviewTag: false`；禁用新窗口、阻止外部导航与 webview；拒绝全部权限请求；自定义 `app://applyagent` 协议提供静态资源并下发 CSP 响应头（`connect-src 'none'`、`frame-ancestors 'none'` 等）。
- **SSE 主进程代理**：`electron/streamManager.ts` 持有带鉴权的 SSE 连接，解析增量帧、按事件 id 去重、断线/空闲超时后按 `Last-Event-ID` 重连、任务终态探测后自动停止；渲染层共享单个任务事件流（引用计数），事件到达时刷新任务/请求/审核/列表查询。
- **幂等与冲突**：创建任务按请求内容签名复用 `Idempotency-Key`（重试同体复用、变更请求体轮换）；重复投递 `409 DUPLICATE_APPLICATION` 在弹窗内提示并支持跳转已有任务/确认新建；任务控制携带最新 `expected_revision`，`409 VERSION_CONFLICT / STATE_CONFLICT` 给出明确提示并触发刷新。

## 4. 界面截图（实际 Electron 窗口，1424×861）
位于 `apps/desktop/artifacts/screenshots/`（本地运行产物，已被 `.gitignore` 忽略，可在工作区直接打开）：
- `01-workbench.png`：求职工作台（真实指标、待处理事项、投递准备清单、最近任务、最近投递、右侧任务协作面板）。
- `02-tasks.png`：投递任务中心（真实表格、状态筛选、本页筛选、分页、任务状态标签）。
- `03-task-detail-queued.png`：任务详情（初始待执行，概览信息、实时事件已加载、右侧面板与打开任务详情入口）。
- `04-task-detail-waiting-human.png`：任务执行至待人工（事件时间线 8 条、人工请求只读列表、右侧待处理请求与协作提示、状态与版本实时同步）。
- 另有 `apps/desktop/artifacts/gate-b-e2e-summary.json`：E2E 断言明细（安全、布局、桥接错误码、清理结果）。

## 5. 测试报告
| 检查项 | 命令 | 退出码 | 结果 |
|---|---|---|---|
| TypeScript 类型检查（renderer + electron） | `npm --prefix apps/desktop run typecheck` | 0 | 通过（两个 tsconfig 均无错误） |
| 前端构建（Vite 7.3.8 + tsc） | `npm --prefix apps/desktop run build` | 0 | 通过；产物 `dist/` + `dist-electron/`（单 chunk ~1.06MB / gzip 336KB，非阻断提示） |
| 前端/桥接单元测试（vitest 3.2.7） | `npm --prefix apps/desktop run test` | 0 | **17 passed / 4 files**：SSE 增量解析 4、主进程流管理器（`Last-Event-ID` 重连去重/404 终止/终态关闭）3、IPC 校验+通道一致性+幂等键+错误映射 6、渲染层事件 Store（共享订阅/去重/恢复游标）4 |
| Electron 端到端（真实应用 + 真实 FastAPI + 本地 Mock ATS） | `npm --prefix apps/desktop run test:e2e` | 0 | **PASS**（见下方明细） |
| 后端新增接口与 Mock ATS 入口 | `.venv/Scripts/python.exe -m pytest tests/integration/test_api_rest_and_sse.py tests/e2e/test_mock_ats_entry.py -q` | 0 | **5 passed**（20.89s；含简历列表脱敏与独立 Mock ATS 健康检查） |
| 后端全量回归 | `.venv/Scripts/python.exe -m pytest -q` | 0 | **77 passed**（286.86s；较 Sprint 03 基线多出的 1 项为新增 `test_mock_ats_entry`，原有测试均通过） |
| 独立评测回归（Sprint 01/02/03） | `.venv/Scripts/python.exe -m eval.run --suite sprint01`（依次 02、03） | 0 | **12/12 + 15/15 + 14/14** 全部通过（报告已刷新，敏感泄漏 0） |

### Electron E2E 断言明细（`gate-b-e2e-summary.json`）
- **启动**：真实 Electron 40 窗口加载，主进程拉起本地 FastAPI 与 Mock ATS，侧边栏显示「本地服务已连接 · Worker 运行中」。
- **安全**：renderer 来源 `app://applyagent/index.html`；暴露 33 个业务白名单方法且不含 `request/fetch/invoke/send/post/get` 等通用转发；`typeof window.require === 'undefined'`、`typeof window.process === 'undefined'`；CSP `connect-src 'none'` 实际阻断 `fetch('http://127.0.0.1:9/')`；DOM 不含 `Bearer `；无未预期渲染层 console error。
- **核心流程**：GUI 点击「新建投递任务」→ Mock 标准表单快捷填充 → 创建成功跳转任务详情 → SSE 历史事件渲染 → 点击「开始执行」→ 状态实时推进至**待人工**（时间线 8 条事件、人工请求行出现、右侧协作面板同步）→ 任务列表与工作台真实数据显示。
- **桥接与冲突**：从渲染层经桥调用过期 revision 的 `startTask` 返回 `409 VERSION_CONFLICT`；传入 `../secrets` 形态 id 被主进程校验拒绝（`INVALID_INPUT`）未触达后端。
- **重复投递**：同 Mock 标准表单再次创建触发 `409 DUPLICATE_APPLICATION`，弹窗展示重复投递提示，「查看已有任务」跳转原任务且未新增任务。
- **清理**：关闭 Electron 后 `backend_pid` 与 `mock_ats_pid` 均退出、后端回环端口释放。
- **布局**：默认窗口 1424×861 下页面与中间工作区无横向溢出，侧栏 216px、右侧面板 344px。

## 6. Gate B 验收对照（Gate A 核心验收项覆盖情况）
- ✅ 一条命令启动完整桌面应用，自动启动/就绪检测/关闭本地后端并清理子进程（UI01 部分）。
- ✅ 经 GUI 创建任务、重复点击/重试复用幂等键（单飞逻辑 + 按钮 loading/inFlight 保护）、重复投递 409 提示、任务控制携带乐观锁、409 明确提示并刷新（UI02 部分；暂停/恢复/取消按钮已实现，完整交互在 Gate C/D E2E 中覆盖）。
- ✅ SSE 实时时间线、事件去重、`Last-Event-ID` 重连（主进程流管理器单元测试覆盖重连头与去重；真实断网故障注入留待 Gate D）（UI03 部分）。
- ✅ IPC 权限/令牌隔离、CSP 禁直连、路径参数校验、窗口安全配置（SEC-UI01/02 基础项；全面安全加固与 canary 审计在 Gate D）。
- ⏳ 人工介入回答/记忆保存、审核快照失效提示与批准授权、简历上传/档案确认、记忆跨任务复用、完整 GUI 提交闭环 → **Gate C**。
- ⏳ 审核后修改失效、verifying 禁止自动重提的完整 GUI 回归 → **Gate C + Gate D**。

## 7. 已知边界与遗留
1. 其余 6 个核心/辅助页面当前为诚实的「即将开放」占位页（非伪造数据），将在 Gate C 接入真实后端；bridge 层已提前实现对应白名单方法与校验（简历上传/确认/修订、记忆 CRUD、人工回答、审核读取与批准、核验、企业/岗位、投递记录）。
2. 本轮不产出安装包；`electron-builder` 打包配置留待后续明确要求后评估。
3. SSE 主进程管理器对「暂停/取消」等控制请求在 UI 上已有按钮与错误提示，但尚未在真实 E2E 中逐一断言全部控制路径；Gate C/D 补齐。
4. 真实 Electron 启动需要可交互 Windows 桌面会话（会写入 Electron/Chromium 本地缓存）；在受限沙箱中无法启动 Electron 或写入 `AppData` 时需在普通终端执行。
5. 工作区 `eval/fixtures/files/synthetic_resume.pdf` 与 `unauthorized_secret.txt` 存在历史换行符脏标记（仅 EOL 差异），未纳入本次提交。
6. 工具链记录：`vitest@4.1.12` 在当前 Node `24.14.0` 下运行最简用例即报 `Cannot read properties of undefined (reading 'config')`，已回退并精确锁定 `vitest@3.2.7`（17 tests 通过）；依赖版本全部写入 `apps/desktop/package.json` 与 `package-lock.json`。

## 8. 进入 Gate C 的建议计划（待批准）
- **S04-03 人工介入与投递审核**：基于已就绪的 bridge 方法实现待回答请求列表（逐项/批量）、`remember_scope` 显式选择与敏感级别、提交幂等键；审核快照脱敏清单展示、`approve` 明确「授权已接受，结果待核验」提示、`verifying` 只读核验按钮、快照失效（`REVIEW_STALE`）提示。
- **S04-04 我的简历与个人档案**：PDF 上传（`input[type=file]` 读取字节经 main 上传）、解析待确认字段确认、档案字段 PATCH（`expected_revision` 409 提示）。
- **S04-05 AI 记忆 + 企业岗位 + 投递记录**：记忆检索/编辑/删除/冲突确认（脱敏展示）、企业筛选与岗位导入、投递记录列表；补充记忆跨任务复用的 GUI E2E。
- **E2E 扩展**：完整 GUI 闭环（上传简历→确认档案→创建任务→补充缺失信息并保存记忆→审核→模拟提交→结果查询→第二任务记忆真实复用），以及审核快照失效、verifying 禁止重提断言。
- **评审请求**：请负责人确认 Gate B 范围与测试结果，批准后进入 Gate C 开发。
