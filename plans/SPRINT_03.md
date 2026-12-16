# Sprint 03 — 本地 REST/SSE 服务、线程隔离单任务 Worker 与 LangGraph 混合 Agent
状态：全部完成（Gate A/B/C/D 通过，S03-01 ~ S03-08 **Done**；负责人授权 Agent 自审 Gate D 后提交至 `feat/s03-gate-d`，已按负责人批准以 `--no-ff` 合入 `main`（合并提交 `2e7b3b9`）并在合并结果上打附注标签 `v0.3.0-sprint03`）。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 目标与范围
在 Sprint 01（浏览器底座）与 Sprint 02（加密私密库/PDF 档案/持续记忆/企业目录/Provider 契约）基础上，落实 `docs/07` 与 `docs/08` 阶段 C 完整能力：
1. 无损增量迁移 `0003`（`task_events`、`api_idempotency`）与独立 `checkpoints.sqlite`（`langgraph.checkpoint.sqlite.SqliteSaver`），业务 `action_journal` 始终为外部副作用唯一事实来源。
2. 事务化脱敏事件写入（业务状态变化与 `task_events` 同事务落库）与 `IdempotencyStore`（同 key 同体回放、同 key 异体返回 `409 IDEMPOTENCY_CONFLICT`）。
3. 解决 ADR-004 风险：线程隔离单任务 Worker（ADR-007），独立后台线程承载 Playwright Sync API，SQLite `BEGIN IMMEDIATE` + lease 独占槽、安全动作边界响应 `pause`/`cancel`、`submitting`/`verifying` 拒普通取消。
4. 本地安全 REST API（`/api/v1`）与持久化 SSE 事件流（`Last-Event-ID` 断线续传不丢事件、心跳、全载荷零 canary 泄漏），强制 `127.0.0.1` loopback、随机 `session_token`（401）、Host/Origin 校验（403）与统一错误信封。
5. 基于 `LangGraph`（`StateGraph` + `SqliteSaver` + `interrupt()`/`Command`）构建 `backend/app/agent/` 混合规划状态图（确定性规则优先 + 未映射/复杂字段委派脱敏 `ContextBuilder` + 可插拔 `BasePlannerProvider`，离线全覆测，运行时即插即用 OpenAI-compatible 真实模型）。

明确不做：Electron/React 前端桌面端（留待 Sprint 04）、真实招聘网站自动提交、真实个人隐私录入、P1 多任务并发与自动岗位发现。

## 2. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S03-01 | 锁定 LangGraph 依赖、`0003` 数据库迁移与独立 `checkpoints.sqlite` | 无 | 从 0002 无损备份升级、幂等迁移、LangGraph `SqliteSaver` `interrupt/resume` 实测通过 | Done |
| S03-02 | 事务化 `task_events` 写入与 `IdempotencyStore` | 01 | 状态/动作与事件同事务落库、零 canary、幂等回放与 `409` 冲突检测 | Done |
| S03-03 | 线程隔离单任务 Worker（ADR-007） | 02 | 并发 `start` 仅 1 领取、非阻塞异步执行、安全边界 `pause`/`cancel` 与启动对账 | Done |
| S03-04 | FastAPI 安全底座与 `/api/v1` 全量 REST 接口（`07_DB` §7） | 02, 03 | 401/403 安全拦截、CRUD/控制/审核/审批/核验、cursor 分页与 OpenAPI 契约 | Done |
| S03-05 | 持久化 SSE 事件流与 `Last-Event-ID` 断线续传（`07_DB` §8） | 03, 04 | 断线补齐无重复、心跳、全事件载荷零 canary 泄漏 | Done |
| S03-06 | LangGraph 混合 Agent 状态图与可插拔 LLM 编排（`08_Agent`） | 01, 03 | 脱敏 `AgentState`、`interrupt/Command`、确定性+Replay LLM 混编、拦截越权 `submit` 与注入 | Done |
| S03-07 | API + Worker + LangGraph 全链路集成、并发与安全回归 | 05, 06 | 覆盖 `07_DB` §11 全部验收与跨库对账测试 | Done |
| S03-08 | `eval.run --suite sprint03`（14 案例）、本地服务入口与文档同步 | 07 | Sprint 01/02/03 全通过、脱敏评测报告与 PowerShell 复现命令 | Done |

## 3. 评审门
Gate A（已批准，选定 ADR-008 方案 B：LangGraph）→ Gate B（S03-01 ~ S03-03：迁移 + 事件/幂等 + 线程隔离单任务 Worker）→ Gate C（S03-04 ~ S03-06：REST API + SSE + LangGraph 混合 Agent）→ Gate D（S03-07 ~ S03-08：全链路回归、14 案例评测与交付验收）。
