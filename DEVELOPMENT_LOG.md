# ApplyAgent 研发记录
状态：Sprint 01 进行中（Gate A 已批准；Gate B 已完成自测，待负责人验收评审）。

## 当前迭代
Sprint 01 / In Progress；Gate A 已批准；Gate B（S01-01 ~ S01-05）已进入 **In Review**，等待负责人验收后推进 Gate C。
任务状态流转：Todo → In Progress → In Review → Done；Blocked 单独记录原因。Done 需负责人验收。

## 技术决策
| ID | 决策 | 原因 | 状态 |
|---|---|---|---|
| ADR-001 | 先确定性执行器后 LLM | 隔离浏览器执行问题 | 已批准（Gate A） |
| ADR-002 | 模拟站及评测放 eval/ | 统一此前 TDD 与评测目录差异 | 已批准（Gate A） |
| ADR-003 | CLI 优先，完整业务 API 后续 | 最小纵切，避免提前开发 UI | 已批准（Gate A） |
| ADR-004 | Sprint 01 采用 Playwright Sync API + 导航/XHR `max_redirects=0` 重定向拦截（multipart 放行原体） | 避免 Windows 事件循环冲突；防止 Chromium 静默跟随服务端 3xx 跨域重定向；规避 CDP `route.fetch()` 丢失 multipart 文件体。**后续风险记录**：接入异步 FastAPI、LangGraph 或 P1 多任务并发时，Playwright Sync API 绑定创建线程且阻塞事件循环，不得在异步协程中直接调用，届时须通过独立专用工作线程/进程隔离或迁移至 Playwright Async API（需在 Windows `ProactorEventLoop` 下重验） | 已阶段性批准（Sprint 01） |

## 已验证运行环境
- 仓库路径：`D:\网申助手\ApplyAgent`（分支 `feat/s01-gate-b`，基线 `main` commit `4c86584`）
- OS：Windows 11 (`10.0.26200.0`)
- Python：`3.11.14`（项目独立 `.venv`，基于本机已验证解释器创建）
- SQLite：`3.51.1`（已验证 WAL、外键、FTS5 均可用）
- 锁定核心依赖：`fastapi==0.168.1`、`uvicorn==0.57.0`、`pydantic==2.14.4`、`playwright==1.66.0`（Chromium Headless Shell `160.0.8195.19`）、`pytest==8.4.2`、`httpx==0.29.0`（完整清单见 `requirements.lock`）

## 开放问题
- 真实网站适配、LLM 模型接入、完整 Vault 与桌面端不在 Sprint 01 范围。
- Gate C（S01-06 ~ S01-08：SQLite 6 表状态机持久化、确定性执行器、审核与独立模拟提交）待 Gate B 验收后启动。

## 任务实施记录

### Gate B（S01-01 ~ S01-05）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S01-01` / `In Review` / `9330331`
  - 2026-12-16 / `S01-02` / `In Review` / `459750f`
  - 2026-12-16 / `S01-03` / `In Review` / `5dade98`
  - 2026-12-16 / `S01-04`, `S01-05` / `In Review` / `5e22efa`
- **实际改动与设计依据**：
  - `S01-01`：规范化仓库与 3 份中文设计文档文件名，创建 `.venv` 并锁定 `requirements.lock`，配置 `.gitignore`、`pyproject.toml`、`backend/app/config.py` 与严格 Pydantic 领域模型/异常（`AGENTS.md` §3、`08_Agent` §6）。
  - `S01-02`：构建 FastAPI Mock ATS（普通 HTML、动态 SPA 联动与异步校验、多步骤草稿与审核、安全陷阱页、回执页与申请记录页）、独立 `MockATSStore`（故障开关不暴露为 HTTP 接口）、纯虚构夹具（含 `CANARY-ID-9988776655` 与 `13900001234`）及独立判定器 `Sprint01Oracle`（`SPRINT_01.md` §4、`09_Harness` §3）。
  - `S01-03`：实现 `PolicyGateway`（默认拒绝私有/回环与危险协议，仅允许显式任务级精确 `allowed_origins` 白名单）、`RedactionGuard` 及 `BrowserSession`（绕过系统 `HTTP_PROXY` 对回环的劫持，并通过 `route.fetch(max_redirects=0)` 在网络层拦截服务端 3xx 跨域重定向）。
  - `S01-04`：实现 `PageObserver`，输出脱敏 `PageObservation`（`observation_id`、`element_id`、`option_id`、`page_fingerprint`、`is_submit_like`），并在每次操作前复核 `observation_id` 与实时 DOM 结构指纹，拦截过期引用（覆盖 **B01**）。
  - `S01-05`：实现 `BrowserTools`（`observe`/`navigate`/`fill`/`select`/`click`/`upload`/`verify_field`），严格 `extra="forbid"` 参数校验、受控 `value_ref`/`attachment_ref` 解析、填写后强制本地哈希回读与校验错误检测（覆盖 **B02**）、物理隔离提交与普通 `click`（拦截三类伪装提交按钮与越权附件）、全链路敏感 canary 零明文泄漏。
- **测试命令、退出码、通过/失败/跳过**：
  - 命令：`.venv\Scripts\python.exe -m pytest -v`
  - 退出码：`0`
  - 结果：**14 passed, 0 failed, 0 skipped**（耗时 9.47s）
- **失败复现、风险及遗留问题**：
  - 实测中发现两个真实浏览器行为边界并已修复：① Playwright `route.continue_()` 默认不会对服务端 302 跨域重定向二次触发拦截，已升级为 `route.fetch(max_redirects=0)` 显式校验 `Location` 目标 origin；② 阻止跨域导航后 Chromium 异步提交 `chrome-error://` 页会中断紧随其后的 `goto`，已在 `navigate` 阻止分支内完成观察失效与状态收敛。
  - 遗留：`S01-06` ~ `S01-10`（持久化状态机、确定性执行器、审核快照与独立提交、R01/R02 恢复、全量 E2E 评测报告）留待 Gate C / Gate D 实施。
- **评审结论 / 验收人**：待项目负责人验收 Gate B（当前状态：`In Review`）。
