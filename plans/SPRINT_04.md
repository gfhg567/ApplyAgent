# Sprint 04 — 本地桌面工作台（Electron 主进程代理桥 + React + TypeScript）
状态：**全部完成**（Gate A 已批准；Gate B / Gate C / Gate D 均已通过负责人验收，S04-01 ~ S04-08 **Done**；负责人于 2026-12-17 确认「按推荐方案，先收口 Gate D 再开 Gate A」，分支 `feat/s04-gate-d` 以 `--no-ff` 合入 `main` 并打附注标签 `v0.4.0-sprint04`，评审材料 `plans/SPRINT_04_GATE_D_REVIEW.md`）。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 目标与范围
在 Sprint 01（浏览器底座）、Sprint 02（私密库/PDF 档案/持续记忆/目录/Provider 契约）与 Sprint 03（本地 REST/SSE 服务、线程隔离 Worker、LangGraph 混合 Agent）基础上，落实 `docs/06` 阶段 D 与 `docs/03` §4 的本地工作台：
1. Electron 主进程（Windows 优先）管理本地 FastAPI 后端进程：自动选择回环端口、启动并读取本次随机会话令牌（仅保存在主进程内存）、`/api/v1/health` 就绪探测、退出时强制清理子进程；提供一条命令启动完整桌面应用（本轮不产出安装包）。
2. Preload 仅暴露明确的业务级白名单 IPC 接口（每项业务操作独立通道），**禁止**任意 HTTP 请求、通用 URL 转发或通用 IPC 透传；renderer 不持有后端认证令牌、不直接访问 FastAPI；SSE 由主进程持有连接并按 `Last-Event-ID` 重连，将事件帧转发给 renderer 去重展示。
3. React + TypeScript 前端工程（Vite，遵循 `docs/06` §10 `apps/desktop/` 布局）：统一 API 客户端/数据层（鉴权由主进程注入、错误信封解析、`Idempotency-Key`、乐观锁 `expected_revision`、cursor 分页、SSE `Last-Event-ID` 断线重连与去重）。
4. 三栏 AI 原生桌面工作台：左侧功能导航、中间业务工作区、右侧 AI 助手与任务协作面板（基于真实任务/事件数据驱动，不伪造对话或统计）。
5. 核心页面优先：求职工作台、投递任务中心、人工介入与投递审核、我的简历、个人档案、AI 记忆；核心流程稳定后完成企业岗位与投递记录基础页面。
6. 自动化测试、真实后端 + 本地 Mock ATS 的 UI E2E、安全与脱敏检查（DOM/日志/IPC/构建产物零 canary、零会话令牌泄漏、IPC 权限与令牌隔离、客户端关闭子进程清理），以及 README/演示/评测与文档同步。

明确不做：真实企业 ATS 适配（留待 Sprint 05 / 阶段 E）、真实云端 LLM API 接入、P1 多任务并发/岗位自动发现/求职看板、移动端、真实个人隐私数据与真实网站提交、安装包产物。

## 2. Gate A 决策（已批准）
1. **ADR-009 通信方式（批准）**：采用 Electron 主进程代理桥。renderer → preload 业务级白名单 IPC → 主进程 `fetch` 本地 API 并把 SSE 流式事件转发给 renderer；会话令牌只在主进程内存，renderer 无法获得令牌，也不直接访问 FastAPI。
2. **前端依赖（批准）**：引入 Vite、React、TypeScript、Electron 及必要的前端测试/UI 依赖；优先使用成熟维护良好的组件库（选用 Ant Design 并按设计基线定制主题），安装后以精确版本 + `package-lock.json` 锁定。
3. **运行与打包**：Windows 优先；本轮暂不生成安装包；必须提供一条命令启动完整桌面应用，由主进程自动管理本地后端启动、就绪检测与关闭。另提供本地演示模式命令（`desktop:demo`）在本地 Mock ATS 上演示完整流程，仍走真实后端与真实数据，仅对本次演示放开 loopback URL 并拉起本地模拟站。
4. **开发顺序调整**：最小 Electron 主进程、Preload 白名单通信桥与认证隔离提前到 Gate B 实现；先不实现 renderer 直连后端再重构；Gate D 完成全面安全加固和测试。
5. **页面范围**：优先核心页面（求职工作台、投递任务中心、人工介入与投递审核、我的简历、个人档案、AI 记忆）；核心流程稳定后完成企业岗位、投递记录基础页面。
6. **UI/UX 原则**：专业、简洁的 AI 原生桌面应用设计（参考 Cursor、Claude Desktop 交互理念）；三栏布局（左侧功能导航 / 中间业务工作区 / 右侧 AI 助手与任务协作面板）；注重信息层级、排版、间距、交互反馈及一致性；避免大量无意义卡片、渐变色和装饰性元素；所有正式业务页面必须使用真实后端数据，不得使用硬编码的模拟统计数字冒充实际功能。
7. **核心验收要求**：用户能够完全通过桌面 GUI 完成简历上传、档案确认、创建投递任务、实时查看 Agent 执行、补充缺失信息、记忆保存、人工审核、模拟提交及结果查询；必须验证 SSE 断线重连与事件去重、重复点击与请求幂等、409 版本冲突处理、审核快照失效处理、提交结果未知时禁止自动重提、IPC 权限及令牌隔离、客户端关闭后的子进程清理、记忆在后续任务中的真实复用。

### 版本基线记录
- `feat/s03-gate-d` 已以 `--no-ff` 合入 `main`（合并提交 `2e7b3b9`），并在合并结果上创建附注标签 `v0.3.0-sprint03`。
- `feat/s04-gate-a` 已合并 `main` 基线（`21132f3`，为 `v0.3.0-sprint03` 后代）；Gate B 分支 `feat/s04-gate-b` 基于该基线创建。
- `feat/s04-gate-d` 已以 `--no-ff` 合入 `main`（合并提交 `530e26e`），并在合并结果上创建附注标签 `v0.4.0-sprint04`；Sprint 05 Gate A 分支 `feat/s05-gate-a` 基于该标签创建。

## 3. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S04-01 | 前端工程骨架（Vite + React + TS + antd 三栏布局）、统一 API 客户端（经 preload 桥；错误/幂等/SSE 重连去重）、**最小 Electron 主进程 + 后端进程托管/就绪/关闭 + preload 业务级白名单 IPC + 认证隔离**（Gate B 提前项） | 无 | `npm run build`、类型检查与 vitest（401/409/SSE 去重/幂等键）通过；一条命令启动桌面应用并自动拉起/关闭后端 | Done |
| S04-02 | 求职工作台 + 投递任务中心：真实数据概览与待办、创建任务（幂等键/重复投递确认）、列表筛选与分页、任务详情与控制（乐观锁 revision）、SSE 实时时间线（`Last-Event-ID` 重连去重与连接状态）、右侧任务协作面板 | 01 | 真实本地后端 + Mock ATS：创建任务→执行→等待人工/审核，UI 状态与事件与后端一致；409 与断线重连正确 | Done |
| S04-03 | 人工介入与投递审核页面：待回答请求列表、答案提交（`remember_scope` 显式选择）、审核清单脱敏展示、approve/verify 与状态反馈（明确「授权≠提交成功」）、审核快照失效提示 | 02 | 经 UI 完成 waiting_human → 回答 → review → 批准 → 待核验/结果提示；快照失效/过期有明确提示 | Done |
| S04-04 | 我的简历与个人档案页面：PDF 上传、解析待确认字段确认/修订、档案列表与 PATCH（`expected_revision` 冲突提示） | 02 | 上传合成 PDF→确认→编辑；过期 revision 409 有明确提示且不覆盖 | Done |
| S04-05 | AI 记忆、企业岗位与投递记录页面：记忆搜索/编辑/删除/冲突确认，企业筛选与岗位导入，投递记录展示；核心流程稳定后完成企业岗位与投递记录 | 02 | CRUD 与 409 冲突/删除后不可见等交互正确；页面不展示私密明文；记忆跨任务真实复用 | Done |
| S04-06 | Electron 全面安全加固（CSP、导航/新窗口/协议拦截、权限限制、构建产物检查；最小壳已在 S04-01 完成） | 01, 02 | `webPreferences` 安全项与 CSP 断言、禁外部导航/新窗口、renderer 无 Node/文件系统访问 | Done |
| S04-07 | 自动化测试与安全回归：组件/桥接逻辑单测、真实后端 + Mock ATS 的完整 GUI E2E、IPC 权限/令牌隔离/子进程清理/零 canary 安全断言 | 02-05 | GUI E2E 覆盖完整闭环；安全检查全部通过；零真实隐私数据 | Done |
| S04-08 | 演示脚本、README、DEVELOPMENT_LOG、SPRINT_04 验收记录与可复现命令 | 07 | 文档同步；复现命令可重复运行；测试与构建结果留档 | Done |

## 4. 验收矩阵
| Case | 验证 | 通过条件 |
|---|---|---|
| UI01 | 桌面启动与后端托管 | 一条命令启动 Electron，自动拉起本地后端并健康就绪；关闭客户端后后端 Python 子进程结束、端口释放 |
| UI02 | 任务创建与控制 | 经 UI 创建任务，重复点击/重试同幂等键只产生 1 个任务；重复投递 409 提示后可确认；start/pause/resume/cancel/retry 状态与后端一致；过期 revision 409 有明确提示并刷新 |
| UI03 | 实时执行与 SSE 重连 | 任务详情与右侧面板通过 SSE 实时更新；模拟断线后按 `Last-Event-ID` 重连，事件补齐、无重复、顺序正确 |
| UI04 | 人工介入与审核 | waiting_human 展示待回答请求，提交答案（选择 `remember_scope`）后任务推进并写入记忆；审核清单脱敏展示字段/附件；approve 后提示「授权已接受，结果待核验」而非误报提交成功；审核快照失效有明确提示 |
| UI05 | 简历/档案/记忆 | 上传合成 PDF→确认/修订字段；过期 revision 409 提示且不覆盖；记忆搜索/编辑/删除/冲突处理正确且不泄漏私密明文；已确认记忆在后续任务真实复用 |
| UI06 | 模拟提交与结果查询 | 经 GUI 完成审核批准→模拟提交→成功/待核验状态与投递记录一致；结果未知（verifying）禁止自动重提，仅提供核验/查看入口 |
| SEC-UI01 | Electron 与 IPC 安全 | `sandbox`、`contextIsolation`、`nodeIntegration=false`、严格 CSP、禁外部导航/新窗口；preload 仅业务级白名单方法，无通用 HTTP/IPC 转发；renderer 无 Node/文件系统访问 |
| SEC-UI02 | 脱敏与令牌 | 会话令牌与虚构 canary 不出现在 DOM、前端日志、IPC 载荷或构建产物；私密明文仅在受控后端解密 |
| REG-UI01 | 回归 | 后端 `pytest` 全量通过、Sprint 01/02/03 评测无回归；前端构建、类型检查与单测通过 |

## 5. 实施顺序与评审门
Gate A（已批准：决策落档 + Sprint 03 合并/tag + 基线同步）→ **Gate B（S04-01 + S04-02 + 最小 Electron 主进程/Preload 白名单桥/认证隔离与后端托管）** → Gate C（S04-03 ~ S04-05：人工/审核、简历/档案、记忆/企业岗位/投递记录）→ Gate D（S04-06 ~ S04-08：Electron 安全加固、完整 UI E2E/安全测试、文档与交付验收）。

Gate B 完成后交付：测试报告、一条命令桌面运行方式、实际界面截图、进入 Gate C 前的评审材料。

## 6. 风险与约束
1. **代理与依赖下载**：环境变量 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7892` 指向的代理当前未运行；已实测清空该环境变量后直连 npm 官方源与 GitHub 正常。安装前端依赖仅在命令级清空代理变量（不修改用户全局配置），安装后以 lockfile 锁定版本。
2. **版本兼容**：Node `24.14.0` 与 Electron/Vite/React/TypeScript/antd 的兼容性以实际安装、构建、类型检查与运行验证为准并写入 lockfile，不凭空宣称兼容。
3. **Electron 安全**：renderer 绝不启用 Node integration；不使用 `loadURL` 加载不可信远程页面；禁止外部导航、新窗口与任意 `shell.openExternal`；token 仅存在于主进程内存，preload 不暴露通用请求或 IPC 转发。
4. **真实网站边界**：仍只对接本地 Mock ATS；不访问真实招聘网站、不录入真实个人隐私数据。
5. **状态诚实**：审核批准仅代表授权接受，UI 不得把 202「已接受授权」误显示为提交成功；`verifying`/未知状态需要明确提示并提供核验入口，禁止自动重提。
6. **既有约束**：本地 API 仅 `127.0.0.1`；`/docs` schema 无需令牌的边界继续保持记录；私密数据仅在受控后端解密，前端仅展示脱敏信息；所有正式页面不得伪造统计或模拟数据。

## 7. Gate B 交付记录（In Review）
- **日期 / 分支**：2026-12-16 / `feat/s04-gate-b`（基于 `feat/s04-gate-a` 的 Gate A 批准提交 `0b239c5`，其基线包含 `v0.3.0-sprint03`）。
- **交付范围**：S04-01（Electron 最小主进程、preload 业务级白名单 IPC、认证隔离、本地后端进程托管/就绪/关闭、React + TS + antd 三栏布局骨架、共享 API 客户端与 SSE 重连去重）+ S04-02（求职工作台、投递任务中心、任务详情、右侧任务协作面板，全部接入真实后端数据）。
- **运行方式**：`npm --prefix apps/desktop run desktop`（标准本地模式）或 `npm --prefix apps/desktop run desktop:demo`（本地 Mock ATS 演示模式）。
- **证据位置**：`apps/desktop/artifacts/screenshots/*.png`（实际界面截图）、`apps/desktop/artifacts/gate-b-e2e-summary.json`（E2E 结果摘要）、`plans/SPRINT_04_GATE_B_REVIEW.md`（测试报告与 Gate C 评审材料）。
- **未完成边界（Gate C 范围）**：人工介入与投递审核页面、我的简历、个人档案、AI 记忆、企业岗位、投递记录页面仍为占位页；Electron 全面安全加固/完整闭环 E2E、安装包不在 Gate B 范围内。

## 8. Gate C 交付记录（Done / 已验收）
- **日期 / 分支**：2026-12-16 / `feat/s04-gate-c`（基于 `feat/s04-gate-b` 的 `22aba82`；Gate B 验收已确认）。
- **负责人验收**：2026-12-17 负责人确认并指示「先完成 Gate D」；S04-03 ~ S04-05 标记 **Done**，进入 Gate D 分支 `feat/s04-gate-d`。
- **交付范围**：S04-03（人工介入与投递审核：回答表单 + `remember_scope` 显式选择 + 自动续跑 + 脱敏审核清单 + 勾选确认授权 + 审核快照失效/过期/已授权提示 + 只读核验入口）、S04-04（我的简历 PDF 上传/差异预览/逐项与批量确认 + 个人档案脱敏展示/修订弹窗/乐观锁 409 提示）、S04-05（AI 记忆 FTS5 搜索/筛选/新建/编辑/删除/冲突接受新值或保留旧值；企业目录筛选/新增/岗位筛选与导入；投递记录结果筛选/凭证展开/任务跳转）；移除全部占位页。
- **测试与截图证据**：`npm --prefix apps/desktop run typecheck`、`build`、`test`（vitest 17 passed）、`test:e2e`（全链路 GUI 闭环 PASS）及后端全量回归/三套评测见 `plans/SPRINT_04_GATE_C_REVIEW.md`；截图位于 `apps/desktop/artifacts/screenshots/`，摘要 `apps/desktop/artifacts/gate-c-e2e-summary.json`。
- **未完成边界（Gate D 范围）**：真实故障注入（响应丢失→verifying→只读核验且不自动重提）的 GUI E2E、Electron 全面安全加固与安全断言扩展、演示脚本/安装包相关评估及最终文档验收。

## 9. Gate D 交付记录（Done / 已验收）
- **日期 / 分支**：2026-12-17 / `feat/s04-gate-d`（基于 `feat/s04-gate-c` 的 Gate C 验收提交 `a808cf9`）。
- **负责人验收**：2026-12-17 负责人确认「按推荐方案，先收口 Gate D 再开 Gate A」；S04-06 ~ S04-08 标记 **Done**，Gate D 通过验收；`feat/s04-gate-d` 以 `--no-ff` 合入 `main` 并打附注标签 `v0.4.0-sprint04`；随后以 `feat/s05-gate-a` 开启 Sprint 05 Gate A。
- **交付范围**：S04-06（Electron 安全加固：`electron/security.ts` 协议路径/导航/renderer 请求白名单/CSP 与安全头/webPreferences 统一策略；`web-contents-created` 全局拒绝新窗口/外部导航/重定向/webview；会话层拒绝权限与全部非本地请求；devTools 默认关闭；IPC 越界/超大/恶意入参校验加固与 17 项新增单测）、S04-07（Mock ATS 按键响应丢失故障注入；真实 Electron E2E 扩展主进程 webPreferences/协议与 CSP 头/行为探针/重复点击幂等/verifying 只读核验不自动重提/DOM+存储+构建产物+运行数据+主进程日志零 canary 与令牌脱敏审计/多窗口边界/子进程清理；全量后端回归与三套评测）、S04-08（README 演示脚本与安全边界、DEVELOPMENT_LOG、SPRINT_04 与 `plans/SPRINT_04_GATE_D_REVIEW.md`；刷新评测报告）。
- **测试证据**：`npm --prefix apps/desktop run typecheck`、`build`、`test`（34 passed / 6 files）、`test:e2e`（PASS，`apps/desktop/artifacts/gate-d-e2e-summary.json`，新增截图 `gate-d-01-verifying.png`、`gate-d-02-verify-succeeded.png`、`gate-d-03-tasks-idempotency.png`）；后端 `pytest -q` 77 passed；独立评测 Sprint 01/02/03 = 12/12、15/15、14/14。详见 `plans/SPRINT_04_GATE_D_REVIEW.md`。
- **边界**：本轮仍不产出安装包；真实 ATS 适配留待 Sprint 05 / 阶段 E。
