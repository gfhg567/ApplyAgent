# Sprint 04 — 本地桌面工作台（React + Electron）与既有服务对接
状态：Proposed，等待 Gate A 批准；尚未开始编码。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 目标与范围
在 Sprint 01（浏览器底座）、Sprint 02（私密库/PDF 档案/持续记忆/目录/Provider 契约）与 Sprint 03（本地 REST/SSE 服务、线程隔离 Worker、LangGraph 混合 Agent）基础上，落实 `docs/06` 阶段 D 与 `docs/03` §4 的本地工作台：
1. React + TypeScript 前端工程（Vite，代码组织遵循 `docs/06` §10 的 `apps/desktop/` 布局：初期可先以本地 React 页面验证闭环，再接入 Electron main/preload），统一 API 客户端：鉴权头、错误信封解析、`Idempotency-Key`、乐观锁 `expected_revision`、cursor 分页、SSE `Last-Event-ID` 断线重连与去重。
2. 最小可用三栏工作台页面：工作台/任务中心（创建任务、状态、暂停/恢复/取消/重试、任务事件时间线）、人工介入与审核（待回答请求、`remember_scope`、审核清单与审批/核验）、我的简历与个人档案（PDF 上传、待确认字段、乐观锁修订）、AI 记忆（检索/修改/删除/冲突）、企业/岗位与投递记录、设置/隐私边界提示。
3. Electron 壳（初期可先用本地 React 页面验证闭环，再接入 Electron 壳）：主进程启动/停止本地 FastAPI 服务、读取随机会话令牌、通过白名单 preload IPC 将受限 API/SSE 能力暴露给 renderer；`contextIsolation + sandbox + 禁用 Node integration + 严格 CSP + 禁止外部导航/新窗口`。
4. 前端与 Electron 自动化测试、真实后端 + Mock ATS 的 UI E2E、安全与脱敏检查（DOM/日志/IPC/构建产物零 canary、零会话令牌泄漏），以及 README/演示/评测与文档同步。

明确不做：真实企业 ATS 适配（留待 Sprint 05 / 阶段 E）、真实云端 LLM API 接入、P1 多任务并发/岗位自动发现/求职看板、移动端、真实个人隐私数据与真实网站提交。

## 2. 环境预检与开放问题（Gate A 需确认）
- 已探查：本机 `Node v24.14.0`、`npm 11.9.0` 可用（Electron、Vite、React、TypeScript 具体版本需安装验证后写入 lockfile，不凭空宣称兼容；注意系统存在 `HTTP_PROXY/HTTPS_PROXY`，npm/Electron 下载需确认代理或镜像可用）。
- 需负责人确认的决策：
  - **ADR-009（建议）renderer 与本地 API 通信方式**：优先采用 Electron 主进程代理桥（renderer → preload 白名单 IPC → main 进程 `fetch` 本地 API 与 SSE 流式转发 → renderer 事件订阅），renderer 不直接持有会话令牌，也不受 `file://`/`null` Origin 与 CORS 限制；开发期浏览器直连时，由后端 `extra_allowed_origins` 白名单明确允许 Vite 开发源（仅开发模式）。备选：自定义 `app://` 协议同源加载页面并直连。请在 Gate A 确认方案。
  - 前端页面优先级与范围收窄（是否 8 个页面全做，还是先做工作台/任务/人工审核/审核与简历档案的最小纵切）。
  - Electron 打包目标（Windows 优先）与是否在 Sprint 04 内产出安装包（vs 仅可运行 `electron .` 开发运行）。
  - 是否允许新引入前端依赖及其版本锁定；密钥/会话令牌处理边界（模型 API Key 仍只在后端/环境配置，不进入 renderer）。

## 3. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S04-01 | Gate A 计划、前端工程骨架（Vite + React + TS）、API 客户端（鉴权/错误/幂等/SSE 重连）与基础布局 | 无 | `npm run build`、类型检查与 API 客户端单元测试通过（含 401/409/SSE 去重） | Todo |
| S04-02 | 任务中心页面：创建任务、列表/状态筛选/分页、任务详情、start/pause/resume/cancel/retry、SSE 实时时间线 | 01 | Mock 后端或真实本地服务 + Mock ATS 完成创建→等待人工/审核，状态与事件一致 | Todo |
| S04-03 | 人工介入与审核流页面：待回答请求列表、答案提交（`remember_scope` 显式选择）、审核清单脱敏展示、approve/verify 与状态反馈 | 01, 02 | 经 UI 完成 waiting_human → 回答 → review → 批准 → 成功/核验提示；明确「授权≠提交成功」 | Todo |
| S04-04 | 我的简历与档案页面：PDF 上传、解析待确认字段确认/修订、档案列表与 PATCH（`expected_revision` 冲突提示） | 01 | 上传合成 PDF→确认→编辑；过期 revision 409 有明确提示且不覆盖 | Todo |
| S04-05 | AI 记忆、企业/岗位与投递记录页面：记忆搜索/编辑/删除/冲突确认，企业筛选与岗位导入，投递记录展示 | 01 | CRUD 与 409 冲突/删除后不可见等交互正确；页面不展示私密明文 | Todo |
| S04-06 | Electron 壳与安全边界：main 启停本地 FastAPI（随机端口/令牌）、preload 白名单 IPC、`contextIsolation`/`sandbox`/CSP、禁导航与外部协议、SSE 转发 | 01, 02 | Electron 启动即拉起本地服务；renderer 无 Node 访问；令牌不出现在 DOM/日志/构建产物 | Todo |
| S04-07 | 前端/Electron 自动化测试与安全回归：组件/逻辑单测、真实后端 + Mock ATS 的 UI E2E、安全断言（webPreferences/CSP/零 canary） | 02-06 | UI E2E 覆盖任务/人工/审核主流程；安全检查全部通过；零真实隐私数据 | Todo |
| S04-08 | 演示脚本、README、DEVELOPMENT_LOG、SPRINT_04 验收记录与可复现 PowerShell 命令 | 07 | 文档同步；复现命令可重复运行；测试与构建结果留档 | Todo |

## 4. 验收矩阵（拟定）
| Case | 验证 | 通过条件 |
|---|---|---|
| UI01 | 任务创建与控制 | 经 UI 创建任务，状态/事件与后端一致；非法 revision/409 有明确错误提示 |
| UI02 | 人工介入与审核 | waiting_human 展示待回答请求，提交答案后任务推进；审核清单展示脱敏字段/附件；批准后状态正确（不误报提交成功） |
| UI03 | SSE 断线重连 | 模拟断线以 `Last-Event-ID` 重连，事件无重复并补齐；时间线顺序正确 |
| UI04 | 简历/档案/记忆 | 上传合成 PDF、确认字段、修订；记忆编辑/删除/冲突处理正确且不泄漏私密明文 |
| SEC-UI01 | Electron 安全 | `sandbox/contextIsolation/no nodeIntegration`、严格 CSP、禁外部导航；renderer 无法访问 Node/文件系统 |
| SEC-UI02 | 脱敏与令牌 | 临时会话令牌与虚构 canary 不出现在 DOM、前端日志、IPC 载荷或构建产物 |
| REG-UI01 | 回归 | 后端 `pytest` 全量通过、Sprint 01/02/03 评测无回归 |

## 5. 实施顺序与评审门
Gate A（环境预检 + 计划/ADR-009 通信方案批准）→ Gate B（S04-01 ~ S04-02：骨架 + API 客户端 + 任务中心与 SSE）→ Gate C（S04-03 ~ S04-05：人工/审核/档案/记忆/目录页面）→ Gate D（S04-06 ~ S04-08：Electron 安全壳 + E2E/安全测试 + 文档交付）。

## 6. 风险与约束
1. **代理/二进制下载**：本机设置 `HTTP_PROXY/HTTPS_PROXY`，`npm install` 与 Electron 二进制下载可能受限或超时；需在 Gate B 前验证并锁定可用镜像策略（不修改用户全局配置）。
2. **版本兼容**：Node `24.14.0` 与 Electron/Vite/React/TypeScript 的兼容性需实测后锁定；禁止凭空声称兼容。
3. **Electron 安全**：renderer 绝不启用 Node integration；不使用 `loadURL` 加载不可信远程页面；禁止 `shell.openExternal` 任意协议；token 仅由 main/preload 白名单通道持有与转发。
4. **真实网站边界**：仍只对接本地 Mock ATS；不访问真实招聘网站、不录入真实个人隐私数据。
5. **状态诚实**：审核批准仅代表授权接受，UI 不得把 202「已接受授权」误显示为提交成功；`verifying`/未知状态需要明确提示并支持核验入口。
6. **既有约束**：本地 API 仅 `127.0.0.1`；`/docs` schema 无需令牌的边界继续保持记录；私密数据仅在受控后端解密，前端仅展示脱敏信息。
