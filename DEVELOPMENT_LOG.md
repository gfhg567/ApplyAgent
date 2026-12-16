# ApplyAgent 研发记录
状态：Sprint 01 & Sprint 02 均已验收封版并合入 `main`；进入 Sprint 03 Kickoff & Planning（Gate A）。

## 当前迭代
Sprint 03 / In Progress（`feat/s03-gate-c`，等待 Gate C 验收）；Sprint 01（`v0.1.0-sprint01`）与 Sprint 02（`v0.2.0-sprint02`）全部 **Done** 并已合入 `main`。
任务状态流转：Todo → In Progress → In Review → Done；Blocked 单独记录原因。Done 需负责人验收。

## 技术决策
| ID | 决策 | 原因 | 状态 |
|---|---|---|---|
| ADR-001 | 先确定性执行器后 LLM | 隔离浏览器执行问题 | 已批准（Gate A） |
| ADR-002 | 模拟站及评测放 eval/ | 统一此前 TDD 与评测目录差异 | 已批准（Gate A） |
| ADR-003 | CLI 优先，完整业务 API 后续 | 最小纵切，避免提前开发 UI | 已批准（Gate A） |
| ADR-004 | Sprint 01 采用 Playwright Sync API + 导航/XHR `max_redirects=0` 重定向拦截（multipart 放行原体 + `on("response")` 监测 3xx） | 避免 Windows 事件循环冲突；防止 Chromium 静默跟随服务端 3xx 跨域重定向；规避 CDP `route.fetch()` 丢失 multipart 文件体。**后续风险记录**：接入异步 FastAPI、LangGraph 或 P1 多任务并发时，Playwright Sync API 绑定创建线程且阻塞事件循环，不得在异步协程中直接调用，届时须通过独立专用工作线程/进程隔离或迁移至 Playwright Async API（需在 Windows `ProactorEventLoop` 下重验） | 已阶段性批准（Sprint 01） |
| ADR-005 | 持续记忆采用精确结构化键优先 + SQLite FTS5 `trigram` 非私密语义检索 | 实测本机 SQLite 3.51.1 `unicode61` 中文子串不可用，内置 `trigram` 支持中文子串且零额外分词依赖 | 已批准（Sprint 02 Gate A） |
| ADR-006 | 本地 FastAPI 服务强制 `127.0.0.1` + 随机会话令牌（401）+ Host/Origin 校验（403）+ 原生 Starlette `StreamingResponse` SSE | 防止恶意网页跨站访问或 DNS rebinding 劫持本地服务；零额外 SSE 依赖即可精确控制 `Last-Event-ID` 补齐窗口与脱敏检查 | 已批准（Sprint 03 Gate A） |
| ADR-007 | 线程隔离单任务 Worker 承载 Playwright Sync API + SQLite `BEGIN IMMEDIATE` lease 独占槽 | 彻底解决 ADR-004 同步 Playwright 阻塞 FastAPI 异步事件循环与线程绑定风险，保障并发 `start` 单一领取及安全边界 `pause`/`cancel` | 已批准（Sprint 03 Gate A） |
| ADR-008 | 引入并锁定 `langgraph` + `langgraph-checkpoint-sqlite` 构建 `08_Agent` 状态图与独立 `checkpoints.sqlite`（方案 B） | 负责人拍板采用官方 LangGraph 生态统一 Agent 编排底座，通过脱敏 `AgentState` + `interrupt()`/`Command` 管理工作流，业务 `action_journal` 始终作为外部副作用事实来源 | 已批准（Sprint 03 Gate A） |

## 已验证运行环境
- 仓库路径：`D:\网申助手\ApplyAgent`（当前分支 `feat/s02-gate-d`，基线 `main` `4d26083`，未合并 `main`）
- OS：Windows 11 (`10.0.26200.0`)
- Python：`3.11.14`（项目独立 `.venv`）
- SQLite：`3.51.1`（已验证 WAL、外键、FTS5 `trigram`、`BEGIN IMMEDIATE`、`backup()`）
- 锁定核心依赖：`fastapi==0.168.1`、`uvicorn==0.57.0`、`pydantic==2.14.4`、`playwright==1.66.0`（Chromium Headless Shell `160.0.8195.19`）、`cryptography==46.0.7`、`keyring==25.7.0`、`pymupdf==1.28.2`、`langgraph==1.3.3`、`langgraph-checkpoint-sqlite==3.2.0`、`pytest==8.4.2`、`httpx==0.29.0`（完整清单见 `requirements.lock`）

## 已知问题与开放项
1. **ADR-004 同步 Playwright 隔离风险**：后续 Sprint 03 接入异步 FastAPI REST/SSE、LangGraph 或 P1 多任务并发时，必须将浏览器操作隔离在独立工作线程/进程或迁移至 Async API（在 Windows `ProactorEventLoop` 下重验）。
2. **离线模型契约边界**：`OpenAICompatibleProvider` 当前仅通过本地 `FakeReplayProvider` 与 `httpx.MockTransport` 完成 schema、预算裁剪与出站 canary 防火墙契约验证，未配置真实云端 API Key，不声称已验证真实 LLM 准确率。
3. **模拟环境非真实 ATS**：Mock ATS 三类表单用于可重复验证底座与跨任务记忆闭环，不等价于北森/Moka/大易/飞书招聘/央国企自建站等真实招聘网站；真实网站适配与验证码接管留待后续迭代实测。
4. **本地明文范围边界**：AES-256-GCM Private Vault 保护私密字段与加密附件（且上传采用内存 `FilePayload` 零临时明文落盘），但非私密档案、浏览器运行缓存仍位于本机磁盘，须依赖本机操作系统账户权限保护；当前测试阶段严禁录入真实个人隐私资料。

## 任务实施记录

### Gate B（S01-01 ~ S01-05）及交付前代码审查
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / `S01-01` ~ `S01-05` / `Done` / `9330331`, `459750f`, `5dade98`, `5e22efa`, 审查修复 `1639d55`, 状态更新 `8cc01dc`
- **测试命令、退出码、通过/失败/跳过**：`.venv\Scripts\python.exe -m pytest -v` → 退出码 `0` → **15 passed, 0 failed, 0 skipped**（10.72s）
- **评审结论 / 验收人**：已由项目负责人验收通过，标记 **Done**。

### Gate C（S01-06 ~ S01-08）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / `S01-06` ~ `S01-08` / `Done` / `a2e2146`, `81b5f37`, `795ac30`, `f2ab8d2`, 状态更新 `31574ce`
- **测试命令、退出码、通过/失败/跳过**：`.venv\Scripts\python.exe -m pytest -v` → 退出码 `0` → **28 passed, 0 failed, 0 skipped**（35.72s）
- **评审结论 / 验收人**：已由项目负责人验收通过，标记 **Done**。

### Gate D（S01-09 ~ S01-10）及 Sprint 01 全局代码审查
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / 全局代码审查与去硬编码重构 / — / `d322e6f`
  - 2026-12-16 / `S01-09` / `Done` / `9fe3739`
  - 2026-12-16 / `S01-10` / `Done` / `2726d63`, `d51e501`, `e285563`, `0ea84e1`
- **实际改动与设计依据**：
  - **全局去硬编码审查（`d322e6f`）**：移除 `submitter.py` 中耦合 Mock ATS 的报错字符串，改为可扩展的 `SubmissionEvidenceRule` 与 HTTP 5xx 状态判定；`DeterministicTaskExecutor` 支持外部注入 `field_map` 与步骤按钮标签；`PageObserver` 支持无 `data-page-kind` 时的通用表单推断；`BrowserSession` 增加 `slow_mo_ms` 支持与 `on("response")` 监测 3xx 越权 `Location`（覆盖 multipart POST）。
  - **`S01-09`（`9fe3739`）**：实现 `RecoveryManager`（`backend/app/tasks/recovery.py`）与真实子进程 `os._exit(99)` 崩溃测试工作器（`eval/faults/crash_worker.py`）；编写 5 类真实进程终止/响应丢失恢复测试（`tests/e2e/test_process_recovery.py`：填写中途终止、操作后日志确认前终止、审核授权后终止、提交意图落库后终止含提交前后双分支、提交响应丢失）以及 multipart 安全边界与 SQLite 主库/WAL/备份/日志/工具结果全链路 canary 审计测试（`tests/security/test_security_and_canary.py`）。
  - **`S01-10`（`2726d63`）**：升级 `backend/app/api/cli.py` 支持 `--headed --slow-mo --require-missing` 有界面完整演示（打开网页→自动填表→`waiting_human` 人工补充→脱敏审核确认→模拟提交→`/applications` 核验）；实现独立评测运行器 `eval/run.py`（`python -m eval.run --suite sprint01`），产出脱敏报告 `eval/reports/sprint01_report.{md,json}`；完善 `README.md`（Windows PowerShell 安装/演示/测试命令与已知问题清单）。
- **测试命令、退出码、通过/失败/跳过**：
  - 全量自动化测试（初始）：`.venv\Scripts\python.exe -m pytest -v` → 退出码 `0` → **37 passed, 0 failed, 0 skipped**（耗时 `88.90s`）
  - **E02 偶发 `STALE_OBSERVATION` 根因修复与复验**：打包阶段复跑 `eval.run` 时发现 1 次 `E02` 偶发失败（动态联动 `select(track)` 后异步 DOM 替换刚好发生在 `upload(resume_file)` 前，`executor.py` 原未按 `08_Agent` §10 对 `STALE_OBSERVATION` 触发重观察重试而直接失败）。已在 `tools.py`（增加异步 `change` 处理器稳定等待）与 `executor.py`（全工具按 `08_Agent` §10 在重试预算内重观察恢复 `STALE_OBSERVATION`）修复，并补充回归测试 `test_executor_recovers_from_stale_observation_during_upload`。
  - 修复后压测与全量复验：
    - `E02` 连续 10 次压测：**10/10 passed**
    - 独立 12 案例评测 `.venv\Scripts\python.exe -m eval.run --suite sprint01` 连续 3 轮：退出码 `0` → **3/3 轮均 12/12 passed（failed: 0, skipped: 0, not_run: 0）**，敏感 canary 泄漏 `0`
    - 全量自动化测试 `.venv\Scripts\python.exe -m pytest -q`：退出码 `0` → **38 passed, 0 failed, 0 skipped**（耗时 `96.13s`）
- **评审结论 / 验收人**：已由项目负责人批准收尾，标记 `S01-09`、`S01-10` 为 **Done** 并合入 `main`，启动 Sprint 02。

### Sprint 02 Gate B（S02-01 ~ S02-04）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S02-01` / `Done` / `4341afb`
  - 2026-12-16 / `S02-02` / `Done` / `6bb3042`
  - 2026-12-16 / `S02-03` / `Done` / `1ba874d`
  - 2026-12-16 / `S02-04` / `Done` / `a9aa87a`
- **实际改动与设计依据**：
  - `S02-01`：落盘 `plans/SPRINT_02.md`，安装锁定 `cryptography==46.0.7`、`keyring==25.7.0`、`pymupdf==1.28.2`，编写无损增量迁移 `0002_sprint02_vault_profile_memory_registry.sql`（新增 `companies`/`jobs`/`vault_secrets`/`attachments`/`resume_versions`/`profile_fields`/`profile_revisions`/`memory_entries`/`memory_fts(trigram)`），验证从 `0001` 旧库自动备份升级。
  - `S02-02`：实现 `backend/app/vault/{crypto,keyring_store,service}.py`（AES-256-GCM 随机 96-bit nonce + AAD 绑定、Windows Credential Manager 实测往返、keyring 不可用时抛 `VAULT_UNAVAILABLE` 严禁明文降级、加密附件临时解密并自动清理，覆盖 **V01 / V02**）。
  - `S02-03`：实现 `backend/app/memory/{resume_parser,profile_service}.py`（PyMuPDF 页码证据解析、扫描件识别 `needs_manual_input` 不编造、多段教育 `edu_1`/`edu_2` 且日期可空、重复导入幂等不覆盖已确认字段、私密值全量入 Vault，覆盖 **P01 / P02 / P03**）。
  - `S02-04`：实现 `backend/app/memory/memory_service.py`（`task_only -> job_scope -> profile` 精确检索优先级、动态事实 `expires_at` 过期失效、岗位作用域隔离、冲突保留 `conflict` 不静默覆盖、FTS5 `trigram` 仅索引非私密公开语义文本、禁止网页注入与密码/验证码写入、删除联动清理 FTS/Vault 并失效待审核快照，覆盖 **M01–M05**）。
- **测试命令、退出码、通过/失败/跳过**：
  - 全量回归（Sprint 01 + Sprint 02 Gate B）：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **47 passed, 0 failed, 0 skipped**（耗时 `95.53s`）
- **遗留问题与下一步**：Gate C（`S02-05` 执行器接入真实 Vault/Profile/Memory 闭环、`S02-06` 企业官网目录与岗位去重、`S02-07` 脱敏 `ContextBuilder` 与 Provider/`ActionPlan` 契约）待 Gate B 验收后推进。
- **评审结论 / 验收人**：已由项目负责人批准通过 Sprint 02 Gate B，标记 `S02-01` ~ `S02-04` 为 **Done**，推进 Gate C。

### Sprint 02 Gate C（S02-05 ~ S02-07）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S02-06` / `Done` / `4695404`
  - 2026-12-16 / `S02-05` / `Done` / `9380eac`
  - 2026-12-16 / `S02-07` / `Done` / `199fcf3`
- **实际改动与设计依据**：
  - **`S02-06`（`4695404`）**：实现 `backend/app/registry/service.py`（`CompanyRegistryService`、`normalize_apply_url` 仅剥离追踪参数并保留岗位标识查询参数、`build_canonical_job_key` 区分同企不同岗与同企不同批次、回环/私网链接默认拦截、导入重复岗位时基于 `application_records` 与活跃 `tasks` 产出 `DUPLICATE_APPLICATION` 预警），编写 `tests/integration/test_registry_and_dedup.py`（覆盖 **C01 / C02**）。
  - **`S02-05`（`9380eac`）**：实现 `backend/app/memory/resolver.py`（`VaultProfileMemoryResolver` 与 `build_live_field_map`，按 `task_only → job_scope → confirmed profile → global profile memory` 解析实况数据），接入 `DeterministicTaskExecutor` 与 `PolicyGateway`；**关键工程发现与修复**：Chromium 对 `<input type="file">` 延迟读取，若解密临时文件随后被删会导致 `FormData` 上传缺失；现改为 `read_attachment_payload()` 直接将加密附件解密到内存并传入 Playwright `FilePayload`（`{name, mimeType, buffer}`），既彻底消除磁盘明文临时文件风险，又确保真实上传 SHA-256 100% 匹配。编写 `tests/integration/test_vault_profile_memory_e2e.py`，完整验证「PyMuPDF 解析合成 PDF → Vault 加密存储 → 档案 v2 修订 → 岗位 A `waiting_human` 确认长期记忆 → 岗位 B 零提问自动复用 + `job_scope` 城市隔离 → 独立 Oracle 核验与磁盘/WAL/Vault 零 canary 泄漏」。
  - **`S02-07`（`199fcf3`）**：实现 `backend/app/providers/{schemas,context_builder,base,openai_compatible}.py`（严格判别联合 `ActionPlan` 在结构层彻底排除 `submit` / 任意脚本 / 任意文件读取 / 记忆写入；`verify_ready_for_review()` 独立校验必填项与报错；`ContextBuilder` 双向脱敏、确定性预算裁剪与出站 canary 防火墙；`FakeReplayProvider` 与 `OpenAICompatibleProvider` 含 schema 重试及出站防火墙）。编写 `tests/unit/test_providers_and_context.py`（覆盖 **A01 / A02** 及 `httpx.MockTransport` 离线契约验证；明确声明未配置真实云端 API Key，不虚报真实 LLM 准确率）。
- **测试命令、退出码、通过/失败/跳过**：
  - 全量回归（Sprint 01 + Sprint 02 Gate B + Gate C）：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **53 passed, 0 failed, 0 skipped**（耗时 `105.27s`）
- **遗留问题与下一步**：Gate C 已进入 `In Review`，等待负责人验收；批准后将 `S02-05` ~ `S02-07` 标记为 `Done` 并推进 Gate D（`S02-08` Sprint 02 全量评测套件与安全回归、`S02-09` `eval.run --suite sprint02` + Sprint 02 有界面 CLI 演示与文档同步）。
- **评审结论 / 验收人**：已由项目负责人批准通过 Sprint 02 Gate C，标记 `S02-05` ~ `S02-07` 为 **Done**，推进 Gate D。

### Sprint 02 Gate D（S02-08 ~ S02-09）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S02-08` / `Done` / `0456eb3`
  - 2026-12-16 / `S02-09` / `Done` / `254ae3f`
- **实际改动与设计依据**：
  - **`S02-08`（`0456eb3`）**：清理 `backend/app/memory/resolver.py` 冗余 import；实现 Sprint 02 15 项独立验收套件 `eval/suites/sprint02.py`（完整覆盖 **V01-V02 / P01-P03 / M01-M05 / C01-C02 / A01-A02 / REG-S01**，含 Windows Credential Manager 实时往返 smoke 检查、全盘磁盘/WAL/Vault/FTS5/报告 canary 零泄漏防火墙），扩展 `eval/run.py` 支持 `--suite sprint02`，补充自动化回归 `tests/e2e/test_sprint02_eval.py`。
  - **`S02-09`（`254ae3f`）**：升级 `backend/app/api/cli.py` 新增 `--mode sprint02` 双岗有界面演示（保留 `--mode sprint01` 100% 兼容）：端到端展示合成中文 PDF 解析 → AES-256-GCM 加密私密库 → 档案 v2 修订 → 岗位 A `waiting_human` 人工补充并存为长期记忆 → 重复投递预警 → 岗位 B 零提问自动复用 + `job_scope` 城市隔离 + 内存解密上传加密简历 → 独立 Oracle 核验与零 canary 磁盘审计；补充 `tests/e2e/test_sprint02_cli.py`（双岗提交 + 取消次岗不提交双分支）；同步更新 `README.md` 与 `eval/reports/sprint01_report.{md,json}`、`eval/reports/sprint02_report.{md,json}`。
- **测试命令、退出码、通过/失败/跳过**（均在代码 commit `254ae3f` 后实际运行）：
  - Sprint 01 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint01` → 退出码 `0` → **12 / 12 passed（failed: 0, skipped: 0, not_run: 0）**
  - Sprint 02 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint02` → 退出码 `0` → **15 / 15 passed（failed: 0, skipped: 0, not_run: 0）**
  - 全量自动化回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **56 passed, 0 failed, 0 skipped**（耗时 `128.90s`）
  - 报告敏感信息审计：`eval/reports/` 全部 4 份 JSON/MD 文件 canary 泄漏 = **0**
- **遗留问题与下一步**：Sprint 02 全部任务（`S02-01` ~ `S02-07` Done，`S02-08` ~ `S02-09` In Review）已完成验收准备；待负责人确认通过后标记 `S02-08`/`S02-09` 为 **Done**、按授权合并 `main`（`v0.2.0-sprint02`）并启动 Sprint 03。
- **评审结论 / 验收人**：已由项目负责人批准通过 Sprint 02 最终验收，标记 `S02-08`、`S02-09` 为 **Done**，合并至 `main` 并打标签 `v0.2.0-sprint02`，启动 Sprint 03 规划。

### Sprint 03 Gate B（S03-01 ~ S03-03）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S03-01` / `Done` / `03fb500`
  - 2026-12-16 / `S03-02` / `Done` / `a3a3317`
  - 2026-12-16 / `S03-03` / `Done` / `ad707f0`
  - 2026-12-16 / 迁移测试前向兼容修正 / — / `f0fb2ed`
- **实际改动与设计依据**：
  - **`S03-01`（`03fb500`）**：按负责人拍板的 ADR-008 方案 B 安装锁定 `langgraph==1.3.3` 与 `langgraph-checkpoint-sqlite==3.2.0`（与现有 `pydantic==2.14.4` 零冲突）；落盘 `plans/SPRINT_03.md`；新增无损增量迁移 `0003_sprint03_events_and_idempotency.sql`（新增 `tasks.checkpoint_ref`、`task_events` 与 `api_idempotency`）；实现 `backend/app/persistence/checkpoints.py`（`LangGraphCheckpointManager` 封装独立 `checkpoints.sqlite` WAL `SqliteSaver`，实现 `interrupt()`/`Command(resume=...)` 持久化及跨库与业务 `action_journal`/`submission_attempts` 的对账机制，始终以业务库为事实来源）；编写 `tests/integration/test_migration_0003_and_checkpoints.py`。
  - **`S03-02`（`a3a3317`）**：升级 `TaskStore` 使所有任务创建、状态迁移、动作开始/验证/失败、人工请求/回答、审核就绪/失效、提交意图/核验在**同一 SQLite 事务内**写入单调脱敏 `task_events`（附出站 canary 二次检查）；新增 `backend/app/persistence/idempotency.py`（`IdempotencyStore` 支持同 key 同摘要重放、同 key 异摘要抛 `409 IDEMPOTENCY_CONFLICT` 及过期清理）；新增 `IdempotencyConflictError`、`AuthRequiredError`；编写 `tests/integration/test_events_and_idempotency.py`。
  - **`S03-03`（`ad707f0`）**：实现线程隔离单任务 Worker `backend/app/tasks/worker.py`（`SingleTaskWorker`，正式解决 ADR-004 风险）：所有 Playwright Sync API 严格在唯一后台工作线程创建/执行/关闭，不阻塞 FastAPI 异步事件循环；`request_start` 通过 SQLite `BEGIN IMMEDIATE` + 乐观锁强制单槽独占（6 线程竞态仅 1 胜出）；安全动作边界响应 `pause`/`cancel`，`submitting`/`verifying` 严格拒普通暂停/取消；启动时自动执行 `RecoveryManager` 与 `LangGraphCheckpointManager` 对账；编写 `tests/integration/test_single_task_worker.py`。
- **测试命令、退出码、通过/失败/跳过**：
  - 全量回归（Sprint 01 + Sprint 02 + Sprint 03 Gate B）：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **62 passed, 0 failed, 0 skipped**（耗时 `132.94s`）
- **遗留问题与下一步**：Gate B 进入 `In Review`，等待负责人验收；批准后标记 `S03-01` ~ `S03-03` 为 `Done`，推进 Gate C（`S03-04` FastAPI 安全底座与 `/api/v1` REST API、`S03-05` 持久化 SSE 断线续传、`S03-06` LangGraph 混合 Agent 状态图）。
- **评审结论 / 验收人**：已由项目负责人批准通过 Sprint 03 Gate B，标记 `S03-01` ~ `S03-03` 为 **Done**，推进 Gate C。

### Sprint 03 Gate C（S03-04 ~ S03-06）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-16 / `S03-04`, `S03-05` / `In Review` / `bbb80b2`
  - 2026-12-16 / `S03-06` / `In Review` / `a77e7df`
- **实际改动与设计依据**：
  - **`S03-04` & `S03-05`（`bbb80b2`）**：实现 `backend/app/api/{schemas,security,runtime,server}.py`（严格遵循 `07_DB` §7–8 与 ADR-006）：强制 loopback 监听、每次启动随机 `session_token`（`401 AUTH_REQUIRED`）、严格 `Host`/`Origin` 中间件防 DNS rebinding 与跨站劫持（`403 POLICY_DENIED`）、统一错误信封（`400/401/403/404/409/413/415/422/503`）、`Idempotency-Key` 回放与 `409` 摘要冲突、全量 `/api/v1` 端点（企业/岗位/PDF 简历/档案修订/附件/记忆 CRUD+FTS5/任务生命周期/人工回答/审核/审批/核验/投递记录）与原生 `StreamingResponse` 持久化 SSE（`Last-Event-ID` 断线续传无重复、`: heartbeat` 心跳、每帧出站 canary 拦截）；编写 `tests/integration/test_api_rest_and_sse.py`。
  - **`S03-06`（`a77e7df`）**：基于官方 `langgraph==1.3.3` + `SqliteSaver` 实现 `backend/app/agent/{state,graph}.py`（严格遵循 `08_Agent` §3–7 与 ADR-008）：脱敏 `AgentState` 仅存受控引用并经 `assert_state_sanitized()` 二次校验；确定性映射优先，未映射字段委派脱敏 `ContextBuilder` + 可插拔 `BasePlannerProvider`；**关键工程验证与防护**：在 `_node_human` 中依据确定性 `request_key` 判断 `req.status == "pending"` 后才切换 `waiting_human`，有效防止 LangGraph `Command(resume=...)` 从节点开头重放时将已恢复的 `running` 任务误切回 `waiting_human`（实证落实 `08_Agent` §4）；独立 `verify_ready_for_review()` 门禁拦截模型过早 `ready_for_review` 与越权 `submit`；编写 `tests/integration/test_langgraph_hybrid_agent.py`（覆盖 **AGT01 / AGT02**，提供 `make_langgraph_worker_runner` 接入单任务 Worker）。
- **测试命令、退出码、通过/失败/跳过**：
  - 全量回归（Sprint 01 + Sprint 02 + Sprint 03 Gate B + Gate C）：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **66 passed, 0 failed, 0 skipped**（耗时 `141.26s`）
- **遗留问题与下一步**：Gate C 进入 `In Review`，等待负责人验收；批准后将 `S03-04` ~ `S03-06` 标记为 `Done` 并推进 Gate D（`S03-07` API + Worker + LangGraph 全链路集成与跨库对账测试、`S03-08` `eval.run --suite sprint03` 14 案例独立评测、服务启动演示与文档同步）。
- **评审结论 / 验收人**：待负责人评审。

### Sprint 03 Gate C 评审修复（高/中危 4 项）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / Gate C 评审修复 / 工作区修改（未提交）
- **实际改动与设计依据**：
  - **`backend/app/agent/graph.py`（崩溃恢复误判 interrupt 修复）**：`run_until_review_or_wait` 仅当 `snapshot.interrupts` 非空时才 `Command(resume=...)`；实测崩溃后的 checkpoint 同样 `snapshot.next` 非空但 `interrupts=()`，旧逻辑会误消费 `interrupt()` 跳过人工门禁，现改为以全新 `initial_agent_state` 重跑（澄清新状态后重新观察）。
  - **`backend/app/agent/graph.py`（plan rationale canary 防护）**：新增 `_node_plan` 包装调用 `assert_state_sanitized`，所有 plan 更新（含模型生成的 `rationale`）落盘 `checkpoints.sqlite` 前统一 canary 二次校验。
  - **`backend/app/agent/graph.py`（Worker runner 上下文缓存修复）**：`make_langgraph_worker_runner` 缓存改为 `(ctx, agent)` 并按 `ctx` 身份校验，避免 Worker 终态关闭会话/重试新建 `_LiveBrowserContext` 后复用指向已关闭 Playwright 会话的旧 agent。
  - **`backend/app/api/server.py` + `backend/app/memory/memory_service.py`（人工回答校验顺序修复）**：`POST /api/v1/tasks/{id}/answers` 在写记忆前校验 request 状态与 `expected_revision`（进程内 `threading.Lock` 串行化「写记忆 + resolve」），避免 409 仍落记忆与并发双写；已 resolved 请求仅相同答案幂等返回 202，不同答案返回 `409 STATE_CONFLICT`（`get_entry_by_source_ref` 按 `source_ref` 比对原答案）。
  - **回归测试**：新增 `test_langgraph_crashed_run_without_pending_interrupt_reenters_human_gate`、`test_langgraph_plan_rationale_canary_is_rejected_before_checkpoint`、`test_langgraph_worker_runner_end_to_end_wait_review_submit`（AGT04，经 `SingleTaskWorker` 全链路 wait→review→approve→submit），并扩展 `test_api_full_e2e_rest_sse_resume_and_oracle`（过期 revision 409 不落记忆、重复不同答案 409、相同答案幂等单条记忆）。
- **测试命令、退出码、通过/失败/跳过**：
  - Gate C 集成测试：`.venv\Scripts\python.exe -m pytest tests/integration/test_api_rest_and_sse.py tests/integration/test_langgraph_hybrid_agent.py -q` → 退出码 `0` → **7 passed**（25.25s）
  - 全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **69 passed, 0 failed, 0 skipped**（198.35s）
- **遗留问题与下一步**：低优先级评审建议（SSE 事件 `revision` 字段、`follow=false` 200 条上限、`Last-Event-ID` 非数字回退、Idempotency-Key 并发原子性、`resume_version_id` 存在性校验、PATCH 记忆 id 变化、`/docs` 无需 token 等）记录留待 `S03-07`/`S03-08` 处理；改动尚未提交 commit。
