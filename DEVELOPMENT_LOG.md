# ApplyAgent 研发记录
状态：Sprint 01 进行中（Gate A、Gate B 已验收 Done；Gate C 已完成自测，待负责人验收评审）。

## 当前迭代
Sprint 01 / In Progress；Gate A 已批准；Gate B（`S01-01` ~ `S01-05`）审查修复后已标记 **Done**；Gate C（`S01-06` ~ `S01-08`）已进入 **In Review**，等待负责人验收后推进 Gate D。
任务状态流转：Todo → In Progress → In Review → Done；Blocked 单独记录原因。Done 需负责人验收。

## 技术决策
| ID | 决策 | 原因 | 状态 |
|---|---|---|---|
| ADR-001 | 先确定性执行器后 LLM | 隔离浏览器执行问题 | 已批准（Gate A） |
| ADR-002 | 模拟站及评测放 eval/ | 统一此前 TDD 与评测目录差异 | 已批准（Gate A） |
| ADR-003 | CLI 优先，完整业务 API 后续 | 最小纵切，避免提前开发 UI | 已批准（Gate A） |
| ADR-004 | Sprint 01 采用 Playwright Sync API + 导航/XHR `max_redirects=0` 重定向拦截（multipart 放行原体） | 避免 Windows 事件循环冲突；防止 Chromium 静默跟随服务端 3xx 跨域重定向；规避 CDP `route.fetch()` 丢失 multipart 文件体。**后续风险记录**：接入异步 FastAPI、LangGraph 或 P1 多任务并发时，Playwright Sync API 绑定创建线程且阻塞事件循环，不得在异步协程中直接调用，届时须通过独立专用工作线程/进程隔离或迁移至 Playwright Async API（需在 Windows `ProactorEventLoop` 下重验） | 已阶段性批准（Sprint 01） |

## 已验证运行环境
- 仓库路径：`D:\网申助手\ApplyAgent`（分支 `feat/s01-gate-c`，基于 `feat/s01-gate-b` `8cc01dc`，基线 `main` `4c86584`）
- OS：Windows 11 (`10.0.26200.0`)
- Python：`3.11.14`（项目独立 `.venv`）
- SQLite：`3.51.1`（已验证 WAL、外键、FTS5、`BEGIN IMMEDIATE` 与 SQLite `backup()` API）
- 锁定核心依赖：`fastapi==0.168.1`、`uvicorn==0.57.0`、`pydantic==2.14.4`、`playwright==1.66.0`（Chromium Headless Shell `160.0.8195.19`）、`pytest==8.4.2`、`httpx==0.29.0`（完整清单见 `requirements.lock`）

## 开放问题
- 真实网站适配、LLM 模型接入、长期记忆、完整 Vault 与桌面端不在 Sprint 01 范围。
- Gate D（`S01-09` 最小恢复与安全回归、`S01-10` E2E 独立评测报告与 README）待 Gate C 验收后启动。

## 任务实施记录

### Gate B（S01-01 ~ S01-05）及交付前代码审查
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S01-01` ~ `S01-05` / `Done` / `9330331`, `459750f`, `5dade98`, `5e22efa`, 审查修复 `1639d55`, 状态更新 `8cc01dc`
- **交付前代码审查发现与修复**：
  1. **模块职责与去重**：统一 `SUBMIT_TEXT_PATTERN` 单一来源至 `policy/gateway.py`；移除 `observer.py` 中耦合 Mock ATS `/save` 路径的特判逻辑，改由多步骤表单通过 `fetch` 保存草稿。
  2. **网络与重定向加固**：`BrowserSession._route_guard` 扩展 `max_redirects=0` 至 `fetch`/`xhr`（含多跳重定向校验），并对记录的 `blocked_urls` 剥离敏感 query；发现并修复 Chromium CDP `route.fetch()` 丢失 `multipart/form-data` 文件体缺陷（对已授权 multipart POST 放行原体）。
  3. **不可绕过提交门控**：在浏览器上下文注入提交拦截初始化脚本（拦截原生 `submit` 事件、`form.submit()`、`requestSubmit()`，仅由独立 `IsolatedSubmitter` 经 `arm_submission()` 临时解锁）；禁止单行 `<input>` 在 `fill()` 中注入换行符。
  4. **失效检测与脱敏加固**：结构指纹纳入 `origin` 与选项 `value_hash`；`verify_field()` 改为实时读取页面校验错误；全量包装 `PlaywrightError` 避免异常信息泄漏 `fill()` 敏感原值；补齐所有工具 `safe_message` 与观察字段脱敏。
  5. **外部真实结果验证**：补充多步骤草稿服务端字段与附件 SHA-256 校验，及键盘 Enter / JS `form.submit()` / XHR 302 重定向 / 实时校验错误回归测试。
- **审查后测试命令、退出码、通过/失败/跳过**：
  - 命令：`.venv\Scripts\python.exe -m pytest -v`
  - 退出码：`0`
  - 结果：**15 passed, 0 failed, 0 skipped**（耗时 10.72s）
- **评审结论 / 验收人**：已由项目负责人原则验收并通过交付前审查，标记为 **Done**。

### Gate C（S01-06 ~ S01-08）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S01-06` / `In Review` / `a2e2146`, `81b5f37`
  - 2026-12-16 / `S01-07` / `In Review` / `795ac30`
  - 2026-12-16 / `S01-08` / `In Review` / `f2ab8d2`
- **实际改动与设计依据**：
  - `S01-06`：实现严格遵循 `07_DB` §6 的 10 态任务状态机（`backend/app/domain/state_machine.py`）；实现 SQLite 连接管理（WAL、外键、`BEGIN IMMEDIATE`、`backup()`）、可重复版本化迁移器与 6 张核心表迁移脚本（`tasks`/`action_journal`/`human_requests`/`review_snapshots`/`submission_attempts`/`application_records`）；实现 `TaskStore`（单任务执行槽领取、乐观锁 `revision`、先 intent 后 outcome 的脱敏 journal、幂等 `human_requests`、原子消费审核并写 `submission_attempts(intent)`）。
  - `S01-07`：实现无 LLM 的确定性执行器 `DeterministicTaskExecutor`（仅基于 `PageObservation` 语义字典映射，优先复用当前任务已确认人工回答再查虚构档案，绝不猜测缺失必填项而是持久化 `human_requests` 进入 `waiting_human` 并释放租约；确认回答后经 `waiting_human -> queued -> running` 恢复继续；覆盖 **H01** 与执行器级 **B02**）。
  - `S01-08`：实现 `ReviewManager`（规范化脱敏 manifest 绑定 `target_origin`、实时 DOM 字段值哈希、审核页摘要哈希、附件 SHA-256 与 `page_fingerprint`）、物理隔离的 `IsolatedSubmitter`（全仓唯一调用 `arm_submission()` 的模块，单次提交并校验回执页/申请记录页）、`SubmissionController`（未授权拒绝 **H02**；审核后页面篡改导致 digest 失效并自动退回 `queued` **H03**；响应丢失进入 `verifying` 绝不自动重提并可通过 `/applications` 核验）及需显式确认的最小 CLI 入口 `backend/app/api/cli.py`。
- **测试命令、退出码、通过/失败/跳过**：
  - 命令：`.venv\Scripts\python.exe -m pytest -v`
  - 退出码：`0`
  - 结果：**28 passed, 0 failed, 0 skipped**（耗时 35.72s）
- **失败复现、风险及遗留问题**：
  - 实测中发现并修复 3 项实现缺陷：① `consume_review_and_record_submission_intent` 在事务内直接抛 `ReviewStaleError` 导致 `status='invalid'` 更新被回滚，已调整为先提交失效状态再抛异常；② `cli.py` 对 `standard` 表单生成了 `sta-default` 而非 `std-default`，触发了提交回执核验保护并进入 `verifying`，已修正映射表；③ 提交响应丢失故障下 `IsolatedSubmitter` 改用 `no_wait_after=True` 与超时直返 `unknown`，`check_applications_page` 兼容导航中断重试，避免测试等待 30s。
  - 遗留：`S01-09`（完整进程重启恢复 `R01`、提交响应丢失与崩溃恢复 `R02`、独立安全测试套件 `S01`/`S02`）与 `S01-10`（`python -m eval.run --suite sprint01` 独立评测报告与完整 `README.md`）留待 Gate D 实施。
- **评审结论 / 验收人**：待项目负责人验收 Gate C（当前状态：`In Review`）。
