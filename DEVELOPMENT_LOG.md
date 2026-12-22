# ApplyAgent 研发记录
状态：Sprint 01 & Sprint 02 均已验收封版并合入 `main`；Sprint 03 已验收并以 `--no-ff` 合入 `main`（合并提交 `2e7b3b9`），标签 `v0.3.0-sprint03`；Sprint 04 已全部验收并以 `--no-ff` 合入 `main`（合并提交 `530e26e`），标签 `v0.4.0-sprint04`；**Sprint 05 Gate A 已批准（`e7b2a68`），Gate B 已验收通过（Done，S05-01/S05-02 Done，分支 `feat/s05-gate-b`，未合并/未推送），SMOKE-R01 已通过（2026-12-17 用户本人 Edge 扫码登录成功并关闭窗口，退出码 0；独立 Edge profile `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss`），当前进入 Gate C（S05-03、S05-04）**（评审材料 `plans/SPRINT_05_GATE_B_REVIEW.md`）。

## 当前迭代
Sprint 05 / Gate B **In Progress**（分支 `feat/s05-gate-b`，基于 `feat/s05-gate-a`）：S05-01（可见浏览器与独立持久化 profile 底座）、S05-02（登录/验证码人工接管闭环 + 本地模拟登录/验证码站 E2E + 桌面通知/UI 提示 + IPC 白名单方法）；Gate A 已批准 ADR-010、PRD 受限范围变更、Sprint 05 计划与「Gate B 完成后增加仅人工可见浏览器登录 smoke（SMOKE-R01）」节奏；真实 BOSS 页面适配与访问留待 Gate C/D。Sprint 04 全部 **Done**（Gate B 验收 S04-01/02、Gate C 验收 S04-03~05、Gate D 验收 S04-06~08）；Sprint 03 全部 **Done** 并已合入 `main`（`v0.3.0-sprint03`）；Sprint 01（`v0.1.0-sprint01`）与 Sprint 02（`v0.2.0-sprint02`）全部 **Done** 并已合入 `main`。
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
| ADR-009 | Electron 主进程代理桥：renderer 不持有会话令牌、不直接访问 FastAPI；preload 仅暴露业务级白名单 IPC（禁止任意 HTTP/通用 IPC 转发）；主进程持有令牌并代理 REST 与 SSE 流式事件转发 | 避免 renderer 暴露会话令牌与绕过沙箱直连本地 API，规避 `file://`/`null` Origin 与 CORS 限制；遵循 TDD §2 Electron 安全边界（contextIsolation + sandbox + 禁 Node integration + 严格 CSP） | 已批准（Sprint 04 Gate A） |
| ADR-010 | 真实站点受限准入与登录人工接管：BOSS 直聘仅作 Sprint 05 受限试点；专用 headed Chromium + 独立持久化 profile（`app-data/browser-profiles/boss`）；登录/验证码/安全校验进入 `waiting_human` 由用户在可见浏览器亲自处理（扫码优先、短信手动输入），桌面通知/提示音/AI 文案提醒；禁止接手机自动读验证码、禁止 stealth/绕过、禁止验证码/密码/完整 cookie 进入 DB/日志/事件/记忆/IPC/快照；真实站点模式默认关闭且需显式授权；首版仅岗位信息读取+人工操作停点，不自动打招呼/发送/提交 | 落实负责人 2026-12-17 决策「按推荐方案」；遵循 AGENTS/PRD/08 禁止绕过验证码与人工接管边界，在控制账号风控、隐私与平台协议风险的前提下启动阶段 E 真实站点适配 | 已批准（Sprint 05 Gate A，2026-12-17） |

## 已验证运行环境
- 仓库路径：`D:\网申助手\ApplyAgent`（Sprint 04 已合入 `main` 并打标签 `v0.4.0-sprint04`，合并提交 `530e26e`；Sprint 05 Gate A 方案在分支 `feat/s05-gate-a`）
- OS：Windows 11 (`10.0.26200.0`)
- Python：`3.11.14`（项目独立 `.venv`）
- Node / npm：`v24.14.0` / `11.9.0`（桌面端依赖已安装验证并精确锁定：`electron@40.10.6`、`react@18.3.1`、`react-dom@18.3.1`、`antd@5.29.3`、`@ant-design/icons@5.6.1`、`@tanstack/react-query@5.108.7`、`vite@7.3.8`、`@vitejs/plugin-react@5.2.0`、`typescript@5.9.3`、`vitest@3.2.7`、`playwright@1.66.0`、`jsdom@29.1.1`；环境变量 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7892` 指向的代理未运行，安装依赖时仅在命令级清空代理变量直连官方源，不修改用户全局配置）
- SQLite：`3.51.1`（已验证 WAL、外键、FTS5 `trigram`、`BEGIN IMMEDIATE`、`backup()`）
- 锁定核心依赖：`fastapi==0.168.1`、`uvicorn==0.57.0`、`pydantic==2.14.4`、`playwright==1.66.0`（本机已安装完整 `chromium-1259` 与 Chromium Headless Shell `160.0.8195.19`）、`cryptography==46.0.7`、`keyring==25.7.0`、`pymupdf==1.28.2`、`langgraph==1.3.3`、`langgraph-checkpoint-sqlite==3.2.0`、`pytest==8.4.2`、`httpx==0.29.0`（完整清单见 `requirements.lock`）

## 已知问题与开放项
1. **ADR-004 同步 Playwright 隔离风险**：后续 Sprint 03 接入异步 FastAPI REST/SSE、LangGraph 或 P1 多任务并发时，必须将浏览器操作隔离在独立工作线程/进程或迁移至 Async API（在 Windows `ProactorEventLoop` 下重验）。
2. **离线模型契约边界**：`OpenAICompatibleProvider` 当前仅通过本地 `FakeReplayProvider` 与 `httpx.MockTransport` 完成 schema、预算裁剪与出站 canary 防火墙契约验证，未配置真实云端 API Key，不声称已验证真实 LLM 准确率。
3. **模拟环境非真实 ATS**：Mock ATS 三类表单用于可重复验证底座与跨任务记忆闭环，不等价于北森/Moka/大易/飞书招聘/央国企自建站等真实招聘网站；Sprint 05 Gate A 提案仅将 BOSS 直聘作为受限试点（登录人工接管 + 只读岗位信息 + 人工操作停点），尚未实现或访问真实站点，真实适配与验证码人工接管按 Gate B/C/D 逐步实测；不绕过验证码、不接手机自动读验证码、不自动沟通/提交。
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
- **评审结论 / 验收人**：项目负责人审阅 Gate C 并确认 4 项评审修复完成（`ff4935f`、`12a07d9`、`812e84c`）后批准进入 Gate D，标记 `S03-04` ~ `S03-06` 为 **Done**。

### Sprint 03 Gate C 评审修复（高/中危 4 项）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / Gate C 评审修复 / 已提交 / `ff4935f`, `12a07d9`, `812e84c`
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

### Sprint 03 Gate D（S03-07 ~ S03-08）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / `S03-07`, `S03-08` / `In Review` / 工作区改动待提交（基于 `812e84c`）
- **实际改动与设计依据**：
  - **`S03-07` 全链路集成（`backend/app/api/runtime.py`、`backend/app/agent/graph.py`、`backend/app/persistence/checkpoints.py`、`backend/app/api/server.py`、`backend/app/policy/fixtures.py`）**：
    - `AppRuntime` 默认将 `make_langgraph_worker_runner` 接入 `SingleTaskWorker`（本地 REST API 执行路径切换为 LangGraph HybridAgent，保留 `custom_runner` 注入能力）；`AppRuntime.start()` 新增 `_restore_task_urls()`，跨进程重启后依据 `jobs.apply_url` 重新注册 `url:task:*`/`url:applications` 批准引用，确保重启恢复可通过 `PolicyGateway` URL 校验。
    - 浏览器关闭/进程重启恢复：`run_until_review_or_wait` 在存在真实 `interrupt` 且 `navigate_on_start=True`（新浏览器上下文）时先 `update_state({"navigated": False})`；`_node_human` 恢复后按 `navigated` 路由到 `initialize`（新增 human→initialize 条件边）重新导航再感知，随后回读比对已填字段。
    - **关键安全修复（实测发现）**：LangGraph Agent 此前跳过页面已填字段（草稿/重启恢复场景）直接进入审核，既未回读验证，也未触发私密值解密登记 `RedactionGuard`，导致多步骤审核页 summary 的 `masked_preview` 将明文 canary 写入 `review_snapshots`。现 `_deterministic_plan` 对已填字段返回 `VerifyFieldToolCall`（`field_progress` 为 `verified` 跳过、`failed` 时用确认事实覆盖），并修正 `_node_execute` 的 `verify_field` 语义 `field_key`，兼顾「浏览器关闭后恢复回读比对」与脱敏登记。
    - checkpoint 对账：`reconcile_with_business_store` 比对 `field_progress` 与已验证 `action_journal` 时排除 `navigate` 操作（导航不是字段验证），使对齐运行正确返回 `resume_checkpoint`，篡改 checkpoint 时返回 `reobserve_from_business_journal`。
    - `POST /api/v1/tasks` 校验 `resume_version_id` 存在性（无效返回 `404 RESOURCE_NOT_FOUND`）。
    - 新增 `tests/integration/test_gate_d_fullstack.py`：REC01（API+Worker+LangGraph 浏览器关闭+进程重启恢复、审批提交并 Oracle 核验、零磁盘 canary）、MIG01（损坏迁移停止启动、事务回滚、`business.pre_mig_*.sqlite` 可恢复备份）、CP01（对齐/篡改 checkpoint 对账）。
  - **`S03-08` 独立评测、服务入口与文档同步**：
    - 新增 `eval/suites/sprint03.py` 独立 14 案例评测（SEC01、API01、IDEM01、REV01、ANS01、CONC01、SSE01、LEAK01、AUTH01、CRASH01、REC01、CP01、MIG01、AGT01），覆盖 `07_DB` §11 全部验收项；扩展 `eval/run.py --suite sprint03`；生成脱敏 `eval/reports/sprint03_report.{md,json}`（写后 canary 防火墙）。
    - 新增 `tests/e2e/test_sprint03_eval.py`（独立套件 14/14 与报告零泄漏）与 `tests/e2e/test_sprint03_server_entry.py`（真实 uvicorn 子进程：强制回环、启动打印随机会话令牌、带令牌 `/api/v1/health` 200、无令牌 401；回环请求显式 `trust_env=False` 绕过系统代理）。
    - 同步 `README.md`（Sprint 03 交付范围、本地 REST/SSE 服务启动与令牌用法、`sprint03` 评测命令、已知约束更新）与 `plans/SPRINT_03.md`（Gate D In Review，Gate A/B/C Done）。
    - 刷新 `eval/reports/sprint01/02_report.{md,json}` 并新增 `sprint03_report.{md,json}`。
- **测试命令、退出码、通过/失败/跳过**：
  - Gate D 集成测试：`.venv\Scripts\python.exe -m pytest tests/integration/test_gate_d_fullstack.py -q` → 退出码 `0` → **3 passed**（13.20s）
  - 全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **74 passed, 0 failed, 0 skipped**（258.05s）
  - Sprint 01 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint01` → 退出码 `0` → **12 / 12 passed（failed: 0, skipped: 0, not_run: 0）**
  - Sprint 02 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint02` → 退出码 `0` → **15 / 15 passed（failed: 0, skipped: 0, not_run: 0）**
  - Sprint 03 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint03` → 退出码 `0` → **14 / 14 passed（failed: 0, skipped: 0, not_run: 0）**
  - 报告 canary 审计：sprint01/02/03 全部 JSON/MD 报告敏感泄漏 = **0**（套件写后强制校验）
- **遗留问题与下一步**：Gate D 进入 `In Review`，待负责人验收；验收通过后标记 `S03-07`/`S03-08` 为 **Done**、按授权合入 `main`（建议标签 `v0.3.0-sprint03`）并启动 Sprint 04 规划。低优先级评审项（SSE 事件 `revision` 字段、`follow=false` 200 条上限、`Last-Event-ID` 非数字回退、Idempotency-Key 并发原子性、PATCH 记忆 id 变化、`/docs` 无需 token 仅暴露 schema）记录于 README §6 约束中待后续处理；本次改动未提交 commit。

### Sprint 03 Gate D 跟进修复（SSE 事件 `revision` 与 Idempotency 并发原子性）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / `S03-07`, `S03-08` 低优先级评审修复 / 工作区改动待提交（基于 `812e84c` + Gate D 未提交改动）
- **实际改动与设计依据**：
  - **SSE 事件时刻 `revision`（07_DB §8）**：新增无损增量迁移 `backend/app/persistence/migrations/0004_sprint03_event_revision.sql`（`task_events.revision INTEGER NOT NULL DEFAULT 0`）；`TaskStore._emit_event_in_tx` 在事件写入同一事务内读取任务 `revision` 并落库；`TaskEventRecord` 增加 `revision`（兼容旧行从 payload 回退）；`server._format_sse_frame` 的 data 增加 `"revision"` 字段，实时与 `Last-Event-ID` 重放帧均携带事件时刻版本。
  - **Idempotency-Key 并发原子性**：`create_company` / `create_task` / `answers` / `approve` 四个幂等入口统一以进程内 `_idem_lock`（`with _idem_lock if idempotency_key else nullcontext()`）包住「lookup → 副作用 → save」；并发同 key 同体请求仅首个执行并保存响应，其余等待后命中 `api_idempotency` 回放同一结果；并发同 key 异体等待后由 lookup 抛 `409 IDEMPOTENCY_CONFLICT`。`answers` 保持锁顺序 `_idem_lock → _answer_lock`，避免死锁。
  - **回归测试**：`test_events_and_idempotency` 增加事件 `revision` 非递减与末事件等于任务最终 revision 断言；`test_migration_0003_and_checkpoints` 断言 `0004` 应用及 `task_events.revision` 列；`test_api_rest_and_sse` E2E 断言所有 SSE data 含整型 `revision` 且版本与任务最终版本一致，并新增 `test_idempotency_key_concurrent_same_key_creates_exactly_one_task`（4 线程 barrier 并发同 key + 人为扩大副作用窗口，断言 4 个 201 返回同一 task_id 且仅创建 1 条任务）；`eval/suites/sprint03.py` SSE01 增补 `revision` 断言。
  - README §6 同步更新（SSE 帧 `revision` 说明与单进程单飞锁并发语义边界）。
- **测试命令、退出码、通过/失败/跳过**：
  - 针对性测试：`.venv\Scripts\python.exe -m pytest tests/integration/test_api_rest_and_sse.py tests/integration/test_events_and_idempotency.py tests/integration/test_migration_0003_and_checkpoints.py -q` → 退出码 `0` → **7 passed**（11.44s）
  - Sprint 03 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint03` → 退出码 `0` → **14 / 14 passed**（报告已刷新）
  - 全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **75 passed, 0 failed, 0 skipped**（267.67s）
- **遗留问题**：其余低优先级项（`follow=false` 200 条上限、`Last-Event-ID` 非数字回退、PATCH 记忆 id 变化、`/docs` 无需 token 仅暴露 schema）保留 README §6 说明待后续处理；按照用户要求，改动暂不提交 commit。

### Sprint 03 Gate D 收尾修复（SSE 全量排空/游标校验、记忆原地 PATCH）
- **日期 / 任务 ID / 状态 / commit**：2026-12-16 / `S03-05`, `S03-08` 收尾修复 / 工作区改动待提交
- **实际改动与设计依据**：
  - **SSE `follow=false` 全量排空**：`server.stream_task_events` 事件循环改为内层循环持续按 200 条批次拉取 `task_events` 直到不足一批；`follow=false` 返回全部历史事件（不再截断于首批 200 条），`follow=true` 也无需等待轮询即可追平积压事件。
  - **非数字 `Last-Event-ID` 显式拒绝**：请求头非空且不是非负整数时返回统一错误信封 `400 INVALID_INPUT`（不再静默回退到游标 0 全量重放）；查询参数 `last_event_id` 仍受 `ge=0` 校验（非法返回 422）。
  - **`PATCH /api/v1/memories/{id}` 原地更新保持资源 id 稳定**：`MemoryService.update_memory` 改为在单事务内原地更新原记录（校验 `expected_revision` 与事务内 `version` 乐观锁、`version` 递增、`status=confirmed`、刷新 `source_ref=api:user_edit`；私密/敏感值重新加密入 Vault 并清理旧 secret，公开值删除并重建 FTS5 索引，非 confirmed 行晋升时 supersede 同 scope 其他 confirmed 行；触发待审核快照失效）；`accept_conflict` 分支保持原冲突解决逻辑不变。
  - **回归测试**：`test_api_rest_and_sse.py` 扩展记忆 CRUD 用例（成功 PATCH 后 id 不变、version+1、FTS5 可检索新值、旧 revision 再改 409），并新增 `test_sse_follow_false_drains_all_batches_and_rejects_invalid_cursor`（追加 205 条事件断言 `follow=false` 一次取回 206 条且 seq 完整，游标中段续传数量/去重正确，非法 `Last-Event-ID` 返回 400）；README §6 同步更新。
- **测试命令、退出码、通过/失败/跳过**：
  - 针对性测试（API + 记忆）：`.venv\Scripts\python.exe -m pytest tests/integration/test_api_rest_and_sse.py -q` → 退出码 `0` → **4 passed**（11.79s）；`.venv\Scripts\python.exe -m pytest tests/integration/test_memory_service.py tests/integration/test_vault_profile_memory_e2e.py -q` → 退出码 `0` → **4 passed**（14.23s）
  - 全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **76 passed, 0 failed, 0 skipped**（276.38s）
  - Sprint 03 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint03` → 退出码 `0` → **14 / 14 passed**（报告已刷新，canary 泄漏 0）
- **遗留问题**：仅 `/docs` 与 `/openapi.json` 不要求会话令牌（仅暴露接口 schema、无业务数据，且受 Host/Origin 校验；浏览器 Swagger UI 依赖无自定义头的 schema 请求，保留为已记录的可接受边界）。Gate D 仍为 `In Review` 待负责人验收；所有改动按用户要求暂不提交 commit。

### Sprint 03 Gate D 自审记录与验收
- **日期 / 任务 ID / 状态**：2026-12-16 / `S03-07`, `S03-08` / **Done（负责人授权 Agent 自审后验收）**
- **自审范围与结论**：
  - 复核 Gate D 全部代码差异：`AppRuntime` LangGraph runner 接线与 `_restore_task_urls`、浏览器关闭/重启恢复路由（`interrupts` 判定、`navigated` 状态重路由）、已填字段 `verify_field` 回读与脱敏登记、checkpoint 对账排除 `navigate`、`0004` 事件 `revision` 迁移与 SSE 帧、Idempotency-Key 四入口单飞锁、SSE 全量排空与非法游标 400、`PATCH /memories/{id}` 原地更新与 FTS5/Vault 一致性、14 案例评测与报告防火墙。
  - **自审发现并修复 1 项缺陷**：`PATCH /api/v1/memories/{id}` 改为原地更新后，已删除（`status='deleted'`）的记录仍可被 `get_memory` 读取并可能被 PATCH「复活」。已在 `MemoryService.get_memory` 对 `deleted` 行统一按 `RESOURCE_NOT_FOUND`（404）处理，并新增回归断言（删除后 GET/PATCH 均 404 且返回 `RESOURCE_NOT_FOUND`）。
  - 其余检查项（锁顺序、SSE 批排空边界、迁移可重入/备份、canary 零泄漏、测试独立性）未发现阻断问题。
- **测试命令、退出码、通过/失败/跳过**：
  - 自审修复针对性测试：`.venv\Scripts\python.exe -m pytest tests/integration/test_api_rest_and_sse.py tests/integration/test_memory_service.py -q` → 退出码 `0` → **7 passed**（12.82s）
  - 自审后全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **76 passed, 0 failed, 0 skipped**（269.54s）
  - 独立评测基线：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（报告 canary 泄漏 0）
- **评审结论 / 验收人**：负责人授权 Agent 自审 Gate D；自审缺陷修复且全量测试通过后，标记 `S03-07`、`S03-08` 为 **Done**、Sprint 03 整体验收完成并提交至 `feat/s03-gate-d`（`9ee0bba`、`c5c66b1`、`2333aec`）；合入 `main` 与打标签 `v0.3.0-sprint03` 待负责人明确批准后执行；随后进入 Sprint 04 Gate A 规划（`plans/SPRINT_04.md` 待批准）。

### Sprint 04 Kickoff & Planning（Gate A，Proposed 待批准）
- **日期 / 状态**：2026-12-16 / Proposed（尚未开始编码；分支 `feat/s04-gate-a`）
- **交付物**：`plans/SPRINT_04.md`（本地桌面工作台 React + Electron 与既有 REST/SSE 服务对接），范围：
  - React + TypeScript（Vite，遵循 `docs/06` §10 `apps/desktop/` 布局）工作台：统一 API 客户端（鉴权/错误信封/Idempotency-Key/乐观锁/cursor 分页/SSE `Last-Event-ID` 重连去重）、任务中心与事件时间线、人工介入与审核流、简历/档案、AI 记忆、企业/岗位/投递记录、设置/隐私提示。
  - Electron 壳安全边界：main 进程启停本地 FastAPI、随机会话令牌经白名单 preload IPC 提供；`contextIsolation` + `sandbox` + 禁用 Node integration + 严格 CSP + 禁止外部导航/新窗口；renderer 不接触模型密钥与 Node 能力。
  - 前端/Electron 自动化测试（真实后端 + Mock ATS 的 UI E2E、安全断言、零 canary/令牌泄漏）与文档/演示同步。
  - 明确不做：真实 ATS 适配（Sprint 05 / 阶段 E）、真实云端 LLM API、P1 多任务并发/自动岗位发现、真实个人隐私数据与真实网站提交。
- **验证现状**：已预检本机 `Node v24.14.0` / `npm 11.9.0` 可用；Electron/Vite/React/TypeScript 版本待安装验证后锁定（注意系统代理可能影响二进制下载）。Sprint 01/02/03 后端全量回归 76 passed、独立评测 12/12 + 15/15 + 14/14 保持通过。
- **待负责人 Gate A 决策**：
  1. ADR-009（建议）：renderer 与本地 API 通信采用 Electron 主进程代理桥（renderer → preload 白名单 IPC → main `fetch` 本地 API 与 SSE 转发），renderer 不直接持有会话令牌并规避 `file://`/`null` Origin/CORS；开发期浏览器直连需显式 `extra_allowed_origins` 白名单（仅开发）。请确认或选择备选方案。
  2. 页面优先级与范围收窄：8 页全做 vs 工作台/任务/人工审核/简历档案最小纵切优先。
  3. Electron 打包目标（Windows 优先）与是否 Sprint 04 内产出安装包。
  4. 是否批准新增前端依赖并锁定版本；模型 API Key 仍仅保留在后端配置，不进入 renderer。
- **下一步**：等待 Gate A 批准后按 `SPRINT_04.md` 顺序实施（Gate B：S04-01~02；Gate C：S04-03~05；Gate D：S04-06~08）。

### Sprint 04 Gate A 批准与版本基线
- **日期 / 状态**：2026-12-16 / Gate A **已批准**（负责人明确批示）；Sprint 03 已合入 `main` 并打标签 `v0.3.0-sprint03`。
- **版本管理**：
  - `feat/s03-gate-d` 以 `--no-ff` 合入 `main`（合并提交 `2e7b3b9`），在合并结果上创建附注标签 `v0.3.0-sprint03`（Sprint 03 全量回归 76 passed、评测 12/12 + 15/15 + 14/14）。
  - `feat/s04-gate-a` 合并 `main` 基线（`21132f3`，已确认包含 `v0.3.0-sprint03`）；Gate B 分支 `feat/s04-gate-b` 自此基线创建。
- **负责人批准的决策**：
  1. **ADR-009 通过**：Electron 主进程代理桥；renderer 不持有认证令牌、不直接访问 FastAPI；preload 仅暴露明确的业务级白名单接口，禁止任意 HTTP 请求或通用 IPC 转发。
  2. **依赖**：批准引入 Vite、React、TypeScript、Electron 及必要的测试/UI 依赖，安装后锁定版本；优先成熟组件库（选定 Ant Design 并定制主题）。
  3. **运行目标**：Windows 优先；本轮不要求安装包；必须提供一条命令启动完整桌面应用，自动管理本地后端启动、就绪检测与关闭。
  4. **顺序调整**：最小 Electron 主进程、Preload 通信桥与认证机制提前至 Gate B，避免先做 renderer 直连再重构；Gate D 完成全面安全加固和测试。
  5. **页面优先级**：先完成求职工作台、投递任务中心、人工介入与投递审核、我的简历、个人档案、AI 记忆；稳定后再做企业岗位、投递记录。
  6. **UI/UX**：专业简洁的 AI 原生桌面应用（参考 Cursor、Claude Desktop），三栏布局，重信息层级与一致性，避免无意义卡片/渐变/装饰；所有正式业务页面使用真实后端数据，禁止伪造统计。
  7. **核心验收**：GUI 完成简历上传→档案确认→创建投递任务→实时查看 Agent 执行→补充缺失信息→记忆保存→人工审核→模拟提交→结果查询；验证 SSE 断线重连去重、重复点击幂等、409 版本冲突、审核快照失效、verifying 禁止自动重提、IPC 权限与令牌隔离、关闭后子进程清理、记忆跨任务复用。
- **文档更新**：`plans/SPRINT_04.md` 状态改为 Gate A 已批准 / Gate B 实施中，同步决策记录、页面优先级、顺序调整与验收矩阵；`plans/SPRINT_03.md` 更新为已合入 `main` 并打标签 `v0.3.0-sprint03`。
- **下一步**：Gate B 实现 S04-01 + S04-02 + 最小 Electron 主进程/Preload 白名单桥/认证隔离与后端托管，完成后提交测试报告、桌面运行命令、实际界面截图与 Gate C 评审材料。

### Sprint 04 Gate B 实现记录（桌面工作台骨架、Electron 主进程代理桥与投递任务中心）
- **日期 / 状态 / commit**：2026-12-16 / `S04-01`, `S04-02` **In Review**（待负责人验收后进入 Gate C） / `dbfce7a`（后端配套）、`504eb3e`（桌面端实现）、文档提交见本节末尾。
- **实际改动与设计依据**：
  - **Electron 主进程与后端托管（`apps/desktop/electron/main.ts`、`backend.ts`）**：自定义 `app://applyagent` 协议提供 `dist/` 静态资源并下发严格 CSP（`connect-src 'none'`、`frame-ancestors 'none'` 等）；`BrowserWindow` 启用 `contextIsolation + sandbox + 禁用 Node integration + webSecurity + 禁用 webview`，拒绝新窗口/外部导航/权限请求；`LocalRuntimeManager` 选择随机回环端口，启动 `python -m backend.app.api.server`（`--local-mock` 模式额外启动 `python -m eval.mock_ats` 并允许回环 URL），从 stdout 解析随机会话令牌并仅保存在主进程内存，轮询 `/api/v1/health` 就绪，`before-quit` 中止 SSE 并 `taskkill /T /F` 清理子进程树；支持 `APPLYAGENT_APP_DATA_DIR`、`APPLYAGENT_PYTHON`、`APPLYAGENT_RUNTIME_INFO_FILE`（不含令牌的诊断信息）。
  - **Preload 白名单通信桥（ADR-009，`electron/preload.ts`、`ipc.ts`、`validation.ts`、`shared/protocol.ts`）**：sandboxed preload 仅依赖 `electron`（通道字面量内联并与 `shared/protocol.ts` 常量由单测校验一致），通过 `contextBridge` 暴露 33 个业务级方法（健康、企业/岗位、简历/档案、记忆 CRUD、任务创建/控制/人工回答/审核/审批/核验、投递记录、事件订阅/取消），不暴露任意 HTTP 或通用 IPC 转发；主进程每个通道独立 `ipcMain.handle` 并严格校验入参（ID 正则防路径遍历、枚举、长度、上传大小与 PDF MIME、幂等键格式），映射到固定后端路由；文件上传经主进程 multipart 转发，错误统一返回错误信封。
  - **主进程 SSE 代理（`electron/streamManager.ts`、`shared/sse.ts`）**：增量 SSE 解析（心跳注释、CRLF、跨 chunk）；持有带鉴权流，按事件 id 去重（忽略 ≤ 游标的重放）、断线/空闲超时后带 `Last-Event-ID` 重连、指数退避（上限 3s）、400/401/403/404 立即终止、终态探测后自动关闭；渲染层 `taskStreamStore` 按 taskId 共享单一订阅（引用计数），事件到达后触发 React Query 刷新，游标缓存在 store 供重订阅续传。
  - **React 三栏工作台（`apps/desktop/src/`）**：Ant Design 5 定制中性主题（参考 Cursor/Claude Desktop 的克制风格，无渐变/装饰卡片）；左侧功能导航（含运行状态与演示模式标记）、中间业务区、右侧可折叠「任务协作」面板（实时事件、待处理请求、状态协作提示，全部由真实任务/事件数据驱动）；**求职工作台**（真实待处理事项/指标/投递准备/最近任务/最近投递）、**投递任务中心**（真实列表筛选/本页筛选/游标分页/创建弹窗/乐观锁控制/409 刷新提示/任务详情/SSE 时间线/人工请求只读/审核快照只读）、任务详情页与创建任务弹窗（`Idempotency-Key` 按请求体签名复用、重复投递 409 提示并可跳转已有任务或确认新建）；其余 6 个页面为诚实占位页（Gate C 接入）。
  - **后端配套**：`ProfileService.list_resume_versions()` + `GET /api/v1/resumes`（脱敏简历版本元数据：display_name/parse_status/page_count/size_bytes/pending_count/created_at，供桌面选择简历版本，测试断言无 canary 泄漏）；`eval/mock_ats/__main__.py` 独立 Mock ATS 入口；`.gitignore` 忽略 `node_modules/`、`dist-electron/`、`apps/desktop/artifacts/`。
  - **依赖与环境记录**：前端依赖安装需命令级清空失效代理变量；Electron 二进制安装与真实启动需写入系统缓存/桌面会话（沙箱外执行）；`vitest@4.1.12` 在本机 Node 24.14.0 下最简用例即报 `Cannot read properties of undefined (reading 'config')`，回退锁定 `vitest@3.2.7` 后正常。
- **测试命令、退出码、通过/失败/跳过**：
  - 类型检查：`npm --prefix apps/desktop run typecheck` → 退出码 `0` → 通过（renderer + electron 两个 tsconfig）。
  - 构建：`npm --prefix apps/desktop run build` → 退出码 `0` → 通过（Vite 7.3.8 构建 3088 modules，体积提示非阻断；`tsc` 输出 `dist-electron/`）。
  - 前端单测：`npm --prefix apps/desktop run test` → 退出码 `0` → **17 passed / 4 files**（`sse.test.ts` 4、`streamManager.test.ts` 3、`bridgeLogic.test.ts` 6、`taskStreamStore.test.ts` 4）。
  - Electron E2E：`npm --prefix apps/desktop run test:e2e` → 退出码 `0` → **PASS**：真实 Electron + 本地 FastAPI + Mock ATS 启动健康；安全断言（`app://applyagent` 源、33 业务方法无通用转发键、无 `require`/`process`、CSP 阻断 `fetch`、DOM 无 Bearer、无未预期 console error）；GUI 创建任务→SSE 历史事件→开始执行→实时推进至待人工（时间线 8 条事件、待处理请求出现）；桥接断言（过期 revision 返回 `409 VERSION_CONFLICT`、`../secrets` 路径式 ID 被拒绝 `INVALID_INPUT`）；重复投递警告并跳转已有任务；关闭后 `backend_pid` 与 `mock_ats_pid` 均退出且端口释放；产出 4 张实际截图与 `artifacts/gate-b-e2e-summary.json`。
  - 后端配套测试：`.venv/Scripts/python.exe -m pytest tests/integration/test_api_rest_and_sse.py tests/e2e/test_mock_ats_entry.py -q` → 退出码 `0` → **5 passed**（20.89s）。
  - 后端全量回归：`.venv/Scripts/python.exe -m pytest -q` → 退出码 `0` → **77 passed, 0 failed, 0 skipped**（286.86s）。
  - 独立评测回归：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（全部退出码 `0`，报告刷新，敏感泄漏 0）。
- **交付物 / 遗留问题**：运行命令 `npm --prefix apps/desktop run desktop`（及 `desktop:demo`）；截图位于 `apps/desktop/artifacts/screenshots/{01-workbench,02-tasks,03-task-detail-queued,04-task-detail-waiting-human}.png`；评审材料 `plans/SPRINT_04_GATE_B_REVIEW.md`。遗留：Gate C 页面（人工介入与投递审核、我的简历、个人档案、AI 记忆、企业岗位、投递记录）尚未实现；尚未产出安装包；Gate D 做全面安全加固与完整 GUI 闭环 E2E。工作区两个 fixture 文件存在纯 EOL 脏标记，未纳入提交。
- **负责人验收**：2026-12-16 负责人批准 Gate B 验收结论，S04-01、S04-02 标记 **Done**，进入 Gate C（`feat/s04-gate-c`）。

### Sprint 04 Gate C 实现记录（人工介入/审核、简历档案、记忆/企业岗位/投递记录与全链路 GUI 闭环）
- **日期 / 状态 / commit**：2026-12-16 / `S04-03`, `S04-04`, `S04-05` **In Review**（待负责人验收后进入 Gate D） / `7931970`（桌面端实现与 E2E 扩展；文档提交见本节末尾）。
- **实际改动与设计依据**：
  - **人工介入与投递审核（`src/pages/HumanReviewPage.tsx`）**：待处理任务列表（`waiting_human` / `review` / `verifying`）与选中任务状态条；待回答请求逐项表单（`remember_scope` 三档显式选择并展示作用域说明、敏感级别 public/private/secret、文本长度限制、按请求体签名复用 `Idempotency-Key`、`expected_revision` 乐观锁与 409 刷新提示），全部回答后若响应状态为 `queued` 由前端自动调用 `start` 使任务继续执行（后端 API 语义保持回答后回到 `queued`，便于独立控制）；脱敏审核清单展示目标企业/岗位、页面路径、目标域名、审核版本、内容摘要、过期时间、表单字段表（标签/名称/控件/必填/填写/脱敏回读/附件）、服务端回显摘要、附件与原始脱敏 JSON；必须勾选「我已核对以上申请信息」后才可点击「确认授权提交」，授权后提示「授权已接受 ≠ 提交成功」并触发 SSE 刷新；对审核快照 `invalid` / 过期 / `approved` 状态分别给出明确提示并隐藏授权按钮；`verifying` 状态提供「只读核验（不会重复提交）」按钮并说明禁止自动重提；`submitting` / `queued` / `succeeded` / `failed` / `cancelled` 均有明确状态反馈与后续入口。
  - **我的简历（`src/pages/ResumesPage.tsx`）**：隐藏原生文件输入读取 PDF 字节（`Uint8Array` 经 contextBridge/白名单 IPC 传至主进程组装 multipart），上传后展示解析状态（`parsed` / `needs_manual_input` / `failed`）、待确认字段数、页数/大小；本次导入差异预览（现有 vs 导入脱敏值、跳过相同项数）；逐项确认与「全部确认」批量确认；确认完成后引导至个人档案；敏感字段显示「已加密脱敏」标签。
  - **个人档案（`src/pages/ProfilePage.tsx`）**：分组筛选与字段名搜索；脱敏值展示（`[SENSITIVE_MASKED]` 不落明文）；修订弹窗（新值、敏感级别、可选 ISO 有效期），提交 `expected_revision`；遇到 `409 VERSION_CONFLICT` 在弹窗内显示冲突提示并刷新列表，不覆盖并发更新；正常修订成功后版本递增并刷新。
  - **AI 记忆（`src/pages/MemoriesPage.tsx`）**：FTS5 关键词搜索（搜索模式下提示不受分页/筛选影响）、类型与状态筛选、游标分页；新建弹窗（键/类型/值/作用域/敏感级别/有效期，profile 作用域自动 `scope_id=global`），按返回 `outcome` 区分 created / identical_noop / conflict 提示；原地编辑；删除 Popconfirm；对 `conflict` 条目提供「接受新值 / 保留旧值」显式处理；私密/机密值仅显示脱敏占位。
  - **企业岗位与投递记录（`src/pages/CompaniesJobsPage.tsx`、`src/pages/ApplicationsPage.tsx`）**：企业目录名称/类别/行业/有效性筛选、新增企业弹窗、查看该企业岗位；岗位列表按企业过滤、导入岗位弹窗（校验 http/https 链接、重复投递警告提示）；投递记录结果筛选、申请标识/回执/时间、脱敏凭证 JSON 展开、跳转任务详情；企业岗位列表均采用游标分页。
  - **全局与配套**：`App.tsx` 接入全部页面并移除占位页 `ComingSoonPage.tsx`；`hooks.ts` 新增企业/岗位/简历详情/记忆/投递列表查询与细粒度失效辅助；`TaskDetailPage` 人工请求与审核面板增加跳转人工介入页按钮并移除“下一阶段开放”旧文案；`Sidebar` 待处理徽标计入 `verifying`；`global.css` 新增审核/回答/表单/选中行样式；`e2e-electron.mjs` 升级为 Gate C 全链路 GUI 断言并输出 `gate-c-e2e-summary.json`。
- **测试命令、退出码、通过/失败/跳过**：
  - 类型检查：`npm --prefix apps/desktop run typecheck` → 退出码 `0` → 通过。
  - 构建：`npm --prefix apps/desktop run build` → 退出码 `0` → 通过。
  - 前端单测：`npm --prefix apps/desktop run test` → 退出码 `0` → **17 passed / 4 files**。
  - Electron 全链路 E2E：`npm --prefix apps/desktop run test:e2e` → 退出码 `0` → **PASS**：真实 Electron + 本地 FastAPI + Mock ATS；上传合成 PDF 简历并全部确认（DOM 零 canary）；档案修订外部并发更新后 UI 保存触发 `409 VERSION_CONFLICT` 不覆盖并刷新，随后正常修订成功；创建多步任务（选择简历版本）→ 开始执行 → 待人工（28 条事件）；人工页面回答 `available_date=2027-03-01` 选择「长期保存」→ 自动续跑至待审核；审核清单展示脱敏字段/确认授权 → 提交成功（`succeeded`，revision 7）；投递记录显示 `verified_success`；记忆页按值检索 `2027-03-01` 命中，新建 `self_intro` 经 FTS 检索/编辑/删除，同键冲突写入后「保留旧值」解决；第二任务直接进入待审核且 `pending_request_count=0`、人工请求 0 条（记忆真实复用）；修改记忆使第二任务审核快照失效，页面显示「审核快照已失效」且授权按钮消失；从审核状态取消第二任务成功；企业目录与岗位列表可见已导入数据；重复投递弹窗提示并跳转原任务；关闭 Electron 后后端与 Mock ATS 进程退出且端口释放。
  - 后端全量回归：`.venv/Scripts/python.exe -m pytest -q` → 退出码 `0` → **77 passed**（259.27s）。首次回归中既有安全用例 `test_s01_multipart_upload_preserves_origin_redirect_and_attachment_restrictions` 因固定 150ms 等待在繁忙主机偶发未捕获重定向拦截事件；单独复跑通过（1.75s），并将该等待改为有界轮询（最长 2s，不降低断言标准）后重新全量回归通过。
  - 独立评测回归：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（全部通过，报告刷新，敏感泄漏 0）。
- **评审结论 / 验收人**：2026-12-17 负责人确认并指示「先完成 Gate D」；`S04-03`、`S04-04`、`S04-05` 标记 **Done**。
- **交付物 / 遗留问题**：完整 GUI 闭环已通过真实 Electron E2E；新增截图 `gate-c-01-resume-pending.png`、`gate-c-02-profile.png`、`gate-c-03-human-answer.png`、`gate-c-04-review.png`、`gate-c-05-approved-result.png`、`gate-c-06-applications.png`、`gate-c-07-memories.png`、`gate-c-08-memory-reuse.png`、`gate-c-10-stale-review.png`、`gate-c-09-companies.png` 并刷新 `01-workbench.png`、`02-tasks.png`、`03-task-detail-queued.png`、`04-task-detail-waiting-human.png`。遗留：真实故障注入（响应丢失→verifying→只读核验且不自动重提）GUI E2E、Electron 全面安全加固、安装包评估与最终交付验收留待 Gate D。工作区两个 fixture 文件 EOL 脏标记未纳入提交；既有安全测试的固定 150ms 等待已改为有界轮询以消除时序抖动（断言标准不变）。

### Sprint 04 Gate D（S04-06 ~ S04-08）
- **日期 / 任务 ID / 状态 / commit**：
  - 2026-12-17 / Gate C 验收记录 / — / `a808cf9`（`S04-03`、`S04-04`、`S04-05` 已由负责人验收 **Done**）
  - 2026-12-17 / `S04-06` / **In Review** / `f2b3315`（Electron 安全加固与 IPC 校验单测）
  - 2026-12-17 / `S04-07` / **In Review** / `de9b2b8`（verifying 故障注入 E2E、幂等、安全与零泄漏审计）
  - 2026-12-17 / `S04-08` / **In Review** / 本提交（演示脚本、文档与评审材料）
- **实际改动与设计依据**：
  - **`S04-06`**：新增 `apps/desktop/electron/security.ts` 纯策略模块并被 `main.ts` 使用：`app://applyagent` 仅允许 GET、精确 host、拒绝编码点/反斜杠/NUL/隐藏段与穿越，`realpath` 校验真实文件位于 renderer 构建目录内；所有响应附带严格 CSP 与 `nosniff`/`X-Frame-Options: DENY`/`Referrer-Policy`/`COOP`/`CORP`；`app.on('web-contents-created')` 全局拒绝新窗口、外部/文件/跨域导航与重定向、禁止 webview 挂载；会话层拒绝权限请求/检查/设备权限并通过 `webRequest.onBeforeRequest` 阻止 renderer 发起任何 `http(s)/ws(s)/file/ftp` 请求；`webPreferences` 保持 `sandbox/contextIsolation/nodeIntegration=false/webSecurity=true` 并默认关闭 devTools（仅未打包且显式 `APPLYAGENT_DEVTOOLS=1` 开启），禁用 `navigateOnDragDrop/experimentalFeatures/plugins/enableWebSQL`；IPC 校验补充 revision 上限、空 memory patch、严格布尔 `confirm_duplicate`、非法文件名 `./..`、上传字节上限统一使用 `maxUploadBytes`、SSE `Last-Event-ID` 上限；新增 `tests/securityPolicy.test.ts`（8 项）与 `tests/ipcValidation.test.ts`（9 项）。
  - **`S04-07`**：Mock ATS 新增按键响应丢失故障注入（`eval/mock_ats/__main__.py` 读取 `APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS` / `--drop-response-key`，`FaultConfig.drop_response_application_keys` + `should_drop_response_for`，服务端落库后延迟 2s 返回 504，仅消费一次，保持原有 `drop_next_submit_response` 兼容）；升级 `scripts/e2e-electron.mjs`（Gate D 断言）：
    - 主进程真实安全断言：`getLastWebPreferences()` 有效加固子集全部符合；启动/弹窗/导航后窗口与 webContents 恒为 1。
    - 协议与响应头断言（主进程 `net.fetch`）：入口 200 且严格 CSP + 安全头；缺失资源 404；编码穿越/反斜杠 403、错误 host 403；`%2e%2e` 被 Chromium 归一化后落在构建目录内返回 404 不越界。
    - renderer 探针：内联脚本被 CSP 阻止、对本地 Mock 的 `fetch` 被阻止、`window.open(remote/app://)` 返回 `null`、`require('fs')`/`process` 不可用、Node 全局均 `undefined`、preload 桥冻结、通知与地理位置权限均为 `denied`；随后在流程最后单独验证远程/`file://`/锚点导航均被拦截且 URL 保持 `app://applyagent/index.html#/workbench`（避免 Playwright 对将被阻止导航的持续等待）。
    - 重复点击幂等：GUI 双击创建仅 1 个任务；同幂等键并发 2 次 + 完成后重放返回同一 `task_id` 且仅 1 条；同键异体负载返回 `409 IDEMPOTENCY_CONFLICT`。
    - 提交响应丢失故障注入：授权提交后 Mock ATS 落库但丢弃响应 → 任务 `verifying`（页面「提交结果待核验」，授权/重提按钮 0 个，提示不会自动重提）；等待 2.5s 后仍 `verifying` 且 Mock `/applications` 落库数=1；点击「只读核验（不会重复提交）」→ `succeeded`（revision 5）、生成 `verified_success` 投递记录（回执 `RCPT-756C7CBAEE`）、落库数仍为 1。
    - 零泄漏审计：所有访问页面正文+`outerHTML`+`localStorage`/`sessionStorage`+`cookie` 零 canary、无 `Bearer `；`dist/` 搜索 canary/`Bearer `/`Authorization` 零命中；`dist-electron/` 与运行时 `app-data` 零 canary；主进程日志零 canary 且会话令牌行脱敏为 `[REDACTED]`（未脱敏令牌 0 命中）。
  - **`S04-08`**：更新 `README.md`（Gate D 已完成范围、安全边界、演示脚本步骤与复现命令、已知边界）、`plans/SPRINT_04.md`、`plans/SPRINT_04_GATE_D_REVIEW.md`；刷新三套评测报告。本轮不产出安装包。
- **测试命令、退出码、通过/失败/跳过**：
  - 类型检查：`npm --prefix apps/desktop run typecheck` → 退出码 `0` → 通过。
  - 构建：`npm --prefix apps/desktop run build` → 退出码 `0` → 通过。
  - 前端/桥接/安全单测：`npm --prefix apps/desktop run test` → 退出码 `0` → **34 passed / 6 files**。
  - Electron 全链路 E2E：`npm --prefix apps/desktop run test:e2e` → 退出码 `0` → **PASS**（`pass=true`，摘要 `apps/desktop/artifacts/gate-d-e2e-summary.json`；新增截图 `gate-d-01-verifying.png`、`gate-d-02-verify-succeeded.png`、`gate-d-03-tasks-idempotency.png`）。
  - 后端定向测试（Mock ATS/提交）：`.venv\Scripts\python.exe -m pytest -q tests\e2e\test_mock_ats_entry.py tests\integration\test_mock_ats_and_oracle.py tests\integration\test_review_and_submission.py` → 退出码 `0` → **9 passed**（30.68s）。
  - 后端全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **77 passed**（260.65s）。
  - 独立评测回归：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（退出码均 `0`，报告已刷新，敏感泄漏 0）。
- **评审结论 / 验收人**：2026-12-17 负责人确认「按推荐方案，先收口 Gate D 再开 Gate A」；`S04-06`、`S04-07`、`S04-08` 标记 **Done**；`feat/s04-gate-d` 以 `--no-ff` 合入 `main` 并打附注标签 `v0.4.0-sprint04`（未推送远程）。
- **遗留问题与边界**：本轮不产出安装包/签名/自动更新（需独立评审 Python 运行时与 Chromium 分发等工程问题）；`%2e%2e` 由 Chromium 先归一化（404 不越界，协议处理器直接入参仍 403 有单测）；工作区两个 fixture 文件历史 EOL 脏标记未纳入提交。

### Sprint 05 Gate A（已批准）
- **日期 / 阶段 / 状态 / commit**：2026-12-17 / Gate A / **Done / 已批准** / 本提交（分支 `feat/s05-gate-a`，基于 `main` 标签 `v0.4.0-sprint04` / 合并提交 `530e26e`）。
- **依据**：负责人 2026-12-17 确认「按推荐方案，先收口 Gate D 再开 Gate A」：BOSS 直聘仅做登录接管 + 可见浏览器人工接管 + 岗位信息读取/人工操作停点；扫码优先、短信由用户手动输入，不接手机自动读取验证码，验证码/密码不进入系统任何存储/日志/记忆/IPC；记录 PRD 受限范围变更与 ADR-010。
- **落档内容**：
  - 新增 `plans/SPRINT_05.md`：目标与边界、Gate A 决策提案（ADR-010 / PRD 受限范围变更 / headed Chromium + 独立持久化 profile / Electron 安全边界不变 / 阶段门 Gate B→C→D）、Backlog S05-01 ~ S05-05、验收矩阵（BOSS-L01/L02、BOSS-P01/P02、PRIV-R01、SEC-R01、REG-R01、MANUAL-R01）、风险约束与版本基线记录。
  - 更新 `docs/03_PRD.md` §2：招聘沟通仍为 P2；新增 BOSS 直聘 Sprint 05 受限试点范围变更注记（不自动打招呼/发送/提交，不绕过验证码/风控）。
  - 更新 `DEVELOPMENT_LOG.md`：新增 ADR-010（Proposed）、运行环境（确认本机完整 `chromium-1259` 可支持 headed 接管）、已知问题与状态基线。
- **测试命令 / 结果**：本阶段仅文档与方案变更，未改动代码、未访问真实站点、未录入真实账号或隐私数据；不触发测试。
- **评审结论 / 验收人**：2026-12-17 负责人确认「批准 Gate A，按这个节奏推进」：ADR-010 批准、PRD 受限范围注记确认、Sprint 05 Backlog 与 Gate B→C→D 顺序批准，并确认 Gate B 完成后、Gate C 前增加仅人工可见浏览器登录 smoke（SMOKE-R01）；`feat/s05-gate-a` 提交批准记录后创建 `feat/s05-gate-b` 进入 Gate B 实施（仅本地模拟登录/验证码站与可见浏览器接管底座，不访问真实 BOSS）。

### Sprint 05 Gate B（S05-01 + S05-02，In Review 待验收）
- **日期 / 阶段 / 状态 / commit**：2026-12-17 / Gate B / **In Review** / 本提交（分支 `feat/s05-gate-b`，基于 `feat/s05-gate-a` 的 `e7b2a68`）；**未合并/未推送**；**未访问真实 BOSS 或录入真实账号信息**。
- **目标**：按负责人批准的 ADR-010 与 Gate B 计划，实现 BOSS 受限试点前置的可见浏览器人工登录接管底座：S05-01 可见浏览器与持久化隔离 profile、S05-02 登录/验证码人工接管闭环 + 仅人工登录 smoke（SMOKE-R01）。
- **`S05-01` 实现**：
  - `backend/app/config.py`：新增 `persistent_browser_profile: str | None = None`（`^[a-z0-9][a-z0-9-]{0,31}$` 严格校验，拒绝路径穿越/斜杠/大写）与 `browser_profiles_dirname` / `browser_profiles_dir`（`app-data/browser-profiles`）。默认仍 `headless=True` + `persistent_browser_profile=None`，Mock ATS 与既有 headless 临时上下文路径行为不变。`.gitignore` 增加 `browser-profiles/`。
  - `backend/app/browser/profiles.py`：`validate_profile_name`、`profile_dir_for`（解析后必须直接位于 `browser-profiles/` 下）、`ensure_profile_dir`、`clear_browser_profile`。
  - `backend/app/browser/session.py`：配置 profile 时使用 `chromium.launch_persistent_context(user_data_dir=隔离目录, headless, slow_mo, args, accept_downloads=False, ignore_https_errors=False)`，保留 `_SUBMIT_GUARD_INIT_SCRIPT`、`_route_guard` 域名/重定向策略与 popup 拒绝；新增 `profile_name`、`set_human_input_armed(bool)`（仅在 `waiting_human(login/captcha)` 允许人工在可见页面原生提交，与自动化 `arm_submission` 独立）、`bring_to_front()`、`pump_events()`（人工接管等待期间泵送 Playwright 同步事件，避免同步 route-guard 阻塞人工页面 fetch/跳转）。
  - 服务入口：`backend/app/api/server.py` 新增 `--browser-profile`；`apps/desktop/electron/backend.ts` 读取并正则校验 `APPLYAGENT_BROWSER_PROFILE` 后传入。
  - `S05-02` 后端：`eval/mock_ats` 新增 `/login`（`data-page-kind=login`）、`/captcha`（`data-page-kind=captcha`）、`/api/mock/login/complete`、`/api/mock/session/status`、`/api/mock/session/grant` 及 `/forms/standard?require_login=1&require_captcha=1` 门控与 `templates/login.html` / `captcha.html`（扫码模拟按钮写本地 cookie `max_age=3600` 并跳转，页面 250ms 轮询模拟二维码确认后跳转）；`observer.py` 对 login/captcha 页不采集任何输入控件的 `masked_preview` / `value_hash`；`graph.py` 对 `login/captcha` 以 `observation_id` 作用域生成 `human_requests.request_key`，使「我已完成」后重新观察仍未登录/未验证时创建新 pending 请求并继续 `waiting_human`（普通 missing_field 键保持稳定）；`worker.py` 保持接管上下文存活、进入接管时 `takeover_active=True` + 允许人工提交 + `bring_to_front()`，自动化开始前总是解除人工提交并关闭 `takeover_active`，空闲循环在接管期间以 80ms 间隔泵送事件，新增 `_OpenTakeoverCmd` / `_ClearProfileCmd`；`api/server.py` 新增 `POST /api/v1/tasks/{id}/takeover/continue`（不写任何 answer/记忆，仅写 `takeover:portal_*` 标记并自动 `request_start` 重新观察页面）、`POST /api/v1/tasks/{id}/takeover/open`、`POST /api/v1/browser-profiles/clear`；`POST /api/v1/tasks/{id}/answers` 对 `login/captcha` 请求一律 409 拒绝（绝不保存验证码/密码）。
  - `S05-02` 桌面端：`shared/protocol.ts` / `preload.ts` / `ipc.ts` 新增 3 个固定白名单方法（`continueTakeover`、`openTakeoverWindow`、`clearTakeoverSession`；业务方法共 36 个）并校验 taskId / `expected_revision` / profile 名称；`main.ts` 在 SSE 收到 `human.requested(kind=login/captcha)` 时触发主进程 `Notification` + `shell.beep()` + `flashFrame(true)`；`HumanReviewPage.tsx` 新增醒目接管卡片（自然语言说明由 AI 助手生成；扫码优先/手动短信/不读取保存密码或验证码声明；按钮「打开/聚焦浏览器窗口」「清除当前站点登录会话」「我已完成，请继续」；进入提示音；继续后刷新请求与事件流；已确认标签）；`TaskDetailPage.tsx` 对登录/验证码等待文案引导至人工介入页。
  - **SMOKE-R01**：新增 `backend/app/browser/manual_login_smoke.py`（`python -m backend.app.browser.manual_login_smoke --profile boss`，默认 `https://www.zhipin.com/web/user/`）：仅以 headed 持久化隔离 profile 打开登录页供用户本人在场扫码或手动输入验证码/密码，不自动填写、不点击、不 evaluate、不读取/存储 cookie/验证码/密码/页面内容、不提交，用户确认后关闭；不进入 CI/自动化测试。
  - 文档：新增 `plans/SPRINT_05_GATE_B_REVIEW.md`；更新 `plans/SPRINT_05.md`（S05-01/S05-02 In Review、版本基线）、`README.md`（Gate B 范围、36 白名单方法、测试与 SMOKE-R01 命令）、本日志。
- **测试命令、退出码、通过/失败/跳过**：
  - 类型检查：`npm --prefix apps/desktop run typecheck` → 退出码 `0` → 通过。
  - 构建：`npm --prefix apps/desktop run build` → 退出码 `0` → 通过。
  - 前端/IPC 单测：`npm --prefix apps/desktop run test` → 退出码 `0` → **35 passed / 6 files**（`ipcValidation` 10 项：36 通道白名单、新通道非法 taskId/profile 全部 `INVALID_INPUT`、合法路由映射、主进程接管提醒仅对 login/captcha 触发）。
  - 后端定向 Gate B 测试：`.venv\Scripts\python.exe -m pytest -q tests\integration\test_browser_profiles.py tests\integration\test_login_takeover.py` → 退出码 `0` → **7 passed**（持久化 profile cookie 复用/清除、headed 观察、SMOKE 静态审计、登录→验证码接管闭环、未登录保持等待、canary 零泄漏、observer 不采集密码/验证码）。
  - Electron 全链路 E2E：`npm --prefix apps/desktop run test:e2e` → 退出码 `0` → **PASS**（`pass=true`，摘要 `apps/desktop/artifacts/gate-d-e2e-summary.json`；新增截图 `gate-b-01-login-takeover.png`、`gate-b-02-login-resumed.png`；验证 premature continue 保持 `waiting_human` → 模拟用户登录 → 自动恢复 `review`（未提交）→ 通过白名单桥清除隔离 profile → 产物/app-data 零 canary/令牌；`bridge methods=36`；安全硬化探针全部通过）。
  - 后端全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **84 passed**（269.95s，原 77 + Gate B 7）。
  - 独立评测回归：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（退出码均 `0`，报告已刷新，失败 0、泄漏 0）。
- **评审结论 / 验收人**：2026-12-17 负责人确认「好的，验收通过，进入 SMOKE-R01 手动登录测试」：Gate B 验收通过，**S05-01、S05-02 标记 Done**；分支 `feat/s05-gate-b` 未合并/未推送；评审材料 `plans/SPRINT_05_GATE_B_REVIEW.md`。
- **下一步 / SMOKE-R01（In Progress）**：由用户本人在场手动运行 `.\.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss`（仅打开可见独立持久化 profile 登录窗口，人工扫码/手动输入短信验证码，不自动填写/点击/读取/存储/提交；Agent 不访问真实 BOSS、不接触账号密码/验证码/cookie）；SMOKE-R01 通过并记录后再进入 Gate C（S05-03、S05-04）。

### Sprint 05 SMOKE-R01 交互调整（In Progress，2026-12-17）
- **依据**：负责人反馈「能不能弄类似这样的拉起 boss 的登陆页面，然后我扫码登陆就行」（附参考截图；附件在本环境媒体读取失败，按「直接拉起 BOSS 官方二维码登录页」诉求调整）。
- **变更**：`backend/app/browser/manual_login_smoke.py` 默认地址改为 BOSS 官方登录入口 `https://www.zhipin.com/web/user/?ka=header-login`；新增 `--window-size`（默认 `1100,760`）并以 `locale=zh-CN` 打开独立可见窗口；改为关闭浏览器窗口即自动退出（不再要求终端按回车）；坚持仅人工、不自动填写/点击/evaluate/读取页面内容/cookie/验证码/密码/提交。
- **首次手动 smoke 排查（2026-12-17）**：
  1. 用户反馈登录窗口「空白什么也没有」；排查发现运行环境残留 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7892`（代理未监听，`curl` 连接失败），Chromium 继承后无法加载 BOSS 页面；直连 `curl --noproxy '*'` 访问登录入口返回 HTTP 200。脚本新增 `--no-proxy` 开关（向 Chromium 传 `--no-proxy-server`），并在 HTTP 响应异常时打印提示。
  2. 使用 `--no-proxy` 重新拉起后用户仍反馈未加载；Playwright 无头诊断显示 `goto` 得 HTTP 200 后页面跳转 `about:blank`（登录页反自动化检测），而用 Playwright 自带完整 Chromium 以普通进程（`--headless=new --dump-dom`，无自动化/CDP、无 stealth 参数）可正常渲染含「扫码登录」的登录页（DOM 长度 10015 字符）。
  3. 修复：`manual_login_smoke.py` 改为 `subprocess.Popen` 启动普通 Chromium 进程（独立 `--user-data-dir=app-data/browser-profiles/<profile>`、`--window-size`、`--lang=zh-CN`、`--no-first-run`、`--no-default-browser-check`、`--disable-background-mode`、`--new-window`，可选 `--no-proxy-server`），不以 Playwright/CDP 控制浏览器、不添加任何隐身/反检测/绕过参数；脚本仅等待用户关闭窗口后退出，仍不读取/保存页面、验证码、密码或 cookie。Gate C 真实登录接管窗口需沿用「普通可见浏览器」结论，不得使用 stealth/绕过手段。
  4. 用户再次反馈空白：Python 对照实验显示同一普通 Chromium、同一登录 URL，`--user-data-dir` 为 ASCII 路径时可正常渲染（DOM 含「APP扫码登录」），为含中文的仓库路径 `D:\网申助手\...\browser-profiles\boss` 时渲染输出为空（0 字节）。修复：`manual_login_smoke.py` 默认 profile 根目录改为 `%LOCALAPPDATA%\ApplyAgent`（`browser-profiles\<profile>`，ASCII、仓库外、不进日志；`--app-data-dir` 仍可覆盖），并在启动前清除了失败运行遗留的 `boss` profile。
  5. 用户反馈仍未显示并建议直接走 Edge：SMOKE-R01 默认浏览器改为本机安装的 **Microsoft Edge 普通进程**（`--browser edge` 默认，保留 `--browser chromium` 回退），独立 Edge profile 位于 `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss`（仓库外 ASCII 路径）；仍为普通可见窗口、无自动化/CDP、无隐身/绕过参数、不读取/保存页面或凭据。静态安全测试新增禁止自动化/隐身参数断言与 Edge 可执行文件存在校验。
  6. Edge 直接 `subprocess.Popen` 在本机后台环境下立即退出（经查是进程启动方式问题）；改为 Windows `Start-Process -PassThru` 独立进程启动并 `WaitForExit` 等待，窗口确认正常打开（主窗口标题为 BOSS 直聘注册登录页）且进程保持存活。
- **SMOKE-R01 结果（2026-12-17，Done）**：用户在 Agent 启动的可见独立 Edge 窗口中完成 BOSS 扫码登录，随后关闭窗口；脚本输出「登录窗口已关闭；未读取或保存任何登录内容」并退出码 0。登录态持久化在独立 Edge profile `%LOCALAPPDATA%\ApplyAgent\edge-profiles\boss`（不进仓库/日志）；Agent 未读取页面/验证码/密码/cookie，未自动填写/点击/提交。SMOKE-R01 标记 **Done**，下一步进入 Gate C（S05-03、S05-04）。
- **Gate C 前置体验修复（2026-12-17，用户试用反馈）**：
  - 简历解析增强：`resume_parser.py` 支持无冒号标签行、多字段同行（电话/邮箱/求职意向/期望城市）、页首姓名、常见教育经历（学校+专业+学历+起止时间→毕业年月，缺日期不编造）、实习/工作、项目、获奖、技能、自我评价分节提取；保留手机号脱敏证据（含带分隔符号码不落盘）。新增常见简历版式集成测试（3 passed）。
  - 桌面文案去术语：新增 `utils/display.ts` 中文信息项/分组名称与敏感内容显示（如 `full_name→姓名`、`edu_1→教育经历 1`、`[SENSITIVE_MASKED]→已加密保存（不显示）`）；个人档案、简历识别、人工介入/提交前确认清单、记忆、投递记录、任务详情与时间线移除「实体/字段」「脱敏」「快照」「FTS5」等开发术语，改为用户可理解的文案；同步更新 Electron E2E 选择器，E2E 全通过（35 vitest passed，后端相关测试 8 passed）。
- **验证**：`test_manual_login_smoke_is_opt_in_and_never_automates_or_reads_page` 通过（静态禁止自动化/读取/Playwright 页面控制 API + 断言 `subprocess.Popen` + 默认参数/窗口大小/--no-proxy 校验）；`python -m backend.app.browser.manual_login_smoke --help` 退出码 0。Agent 未读取或保存真实页面上的账号/验证码/密码/cookie；待用户本人在场扫码验证。
- **遗留问题与边界**：Gate B 不包含 BOSS 站点识别/岗位读取/真实域名白名单/真实站点开关（Gate C）；桌面系统通知与提示音的真实弹窗/声音需用户在桌面演示时确认（自动化环境已验证主进程回调与调用链）；接管期间 Worker 仅在 `waiting_human(login/captcha)` 以 80ms 泵送 Playwright 事件（为了避免人工页面请求被同步 route-guard 阻塞）；`eval/mock_ats` 的 `/api/mock/*` 与 grant 端点仅本地测试夹具；工作区两个 fixture 历史 EOL 脏标记未提交。

### Sprint 05 Gate C 前置体验升级：模型设置 + LLM 接入 + 可见浏览器演示（2026-12-17，In Review）

- **依据**：负责人希望对齐「投递页面完全可见、AI 自动持续操作、遇到问题停下来问用户」的面灵体验，并选择「本地 Qwen + 免费/低成本云 API 混合」（本机 RTX 5070 Ti 16GB），同时要求「按你说的推进，另外代码也全部规整一下，不要越写越多，变成屎山代码」。在进入 BOSS 真实站点适配前，先把模型配置、Agent 接入与可见浏览器演示落通到本地 Mock ATS；不访问真实 BOSS、不改变 Electron 安全边界与 ADR-010 约束。
- **实现**：
  - **后端模型设置**（`backend/app/providers/settings.py`、`router.py`、`openai_compatible.py`）：支持 `off/local/cloud/hybrid` 四种模式；默认未启用，默认本地 `http://127.0.0.1:11434/v1` + `qwen3.5:9b`，云端 `https://dashscope.aliyuncs.com/compatible-mode/v1` + `qwen-plus`。非敏感配置原子写入 `app-data/llm-settings.json`；云端 API Key 通过 `PrivateVaultService.store_secret(record_key="llm:cloud_api_key")` 以 AES-256-GCM 加密，设置/接口响应不回显 Key 或 vault ref；Key 轮换时删除旧密文，清除 Key 时在 `mode=cloud` 下先校验拒绝避免破坏已存配置。非回环模型地址强制 HTTPS，拒绝 URL 内嵌凭据/query/fragment；无 Key 的本地请求不发送 `Authorization`。
  - **连接测试与混合回退**：`probe_openai_compatible()` 发送短 ping，返回中文成功/失败说明（认证、404、429、超时、连接失败、响应格式），不返回 Key 或原始响应体；`FallbackPlannerProvider` 仅在 `ApplyAgentError` 时从本地切到云端兜底，`PolicyDeniedError`（如出站 canary 泄漏）永不吞掉。`OpenAICompatibleProvider` 遇 `response_format=json_object` 不被本地端点支持（400/422）时自动关闭该选项重试一次，并兼容 ```json 代码围栏。
  - **Runtime/Agent 接入与 API**（`backend/app/api/runtime.py`、`server.py`、`schemas.py`、`backend/app/agent/graph.py`）：`AppRuntime` 创建 `LLMSettingsService` 并以 `provider_resolver` 向 `make_langgraph_worker_runner` 注入当前 provider（异常回退固定 provider），保存设置后刷新；新增 `GET/PUT /api/v1/settings/llm`、`POST /api/v1/settings/llm/test`（受既有本机会话令牌/Host/Origin 校验保护，请求严格 schema）。未启用或模型失败时仍走确定性规则/人工补充。
  - **桌面端**（`apps/desktop`）：新增「设置 → 模型设置」页面（模式单选、本地/云端接口与模型、Key 输入留空不改/清除选项、测试连接、保存提示、安全说明）；新增 3 个白名单 IPC（`ag:settings.getLlm/updateLlm/testLlm`，通道数 36→39，严格入参校验、过滤未知字段、测试 20s 超时）；`desktop:demo` 改为 `electron . --local-mock --visible-browser`，main 透出 `visibleBrowser` 并令 `backend.ts` 传 `--headed`，侧边栏显示「本地演示 · 浏览器窗口可见」。
  - **代码规整**：`SettingsPage` 抽取统一失败结果构造、改用 AntD `Checkbox`；`LLMSettingsService.update()` 调整为全部校验通过后再做 Vault 写入/删除；集中默认值与 URL 校验，移除冗余条件。
- **测试命令、退出码、通过/失败/跳过**：
  - 桌面类型检查：`npm --prefix apps/desktop run typecheck` → 退出码 `0` → 通过。
  - 桌面单测：`npm --prefix apps/desktop run test` → 退出码 `0` → **36 passed / 6 files**（IPC 校验新增模型设置严格入参、路由映射与脱敏）。
  - 桌面构建：`npm --prefix apps/desktop run build` → 退出码 `0` → 通过。
  - Electron E2E：`npm --prefix apps/desktop run test:e2e` → 退出码 `0` → **PASS**（`bridge methods=39`；新增步骤打开「模型设置」验证默认本地地址并点击保存显示「模型设置已保存」；既有 Gate B/C/D 闭环与零泄漏审计全部通过）。
  - 后端定向测试：`.venv\Scripts\python.exe -m pytest -q tests\unit\test_providers_and_context.py tests\integration\test_llm_settings.py tests\integration\test_api_rest_and_sse.py tests\integration\test_langgraph_hybrid_agent.py` → 退出码 `0` → **18 passed**（新增 `test_llm_settings.py` 6 项：密钥加密/轮换/清除与全文件零明文、URL/模型/无 Key 校验、JSON 模式回退与本地无 Authorization、连接测试错误脱敏、混合回退仅吞 `ApplyAgentError`、API 权限/校验/连接测试）。
  - 后端全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **91 passed**（273.02s）。
  - 独立评测回归：Sprint 01 **12/12**、Sprint 02 **15/15**、Sprint 03 **14/14**（退出码均 `0`，报告已刷新，敏感泄漏 0）。
- **遗留问题与边界**：本轮仅本地 Mock ATS 验证模型配置/调用/回退链路，真实模型在真实招聘网站上的效果尚未验证；本机未安装 Ollama，用户需自行安装并拉取本地模型，或在本机「模型设置」页填写云端 API Key 并测试连接（不在对话中提供密钥）；`desktop:demo` 现在默认可见浏览器，但真实 BOSS 仍使用独立 Edge 手动登录 smoke，Playwright 控制浏览器被 BOSS 置空的问题留待 Gate C/扩展架构评估；S05-03（BOSS 最小适配器）与 S05-04（安全隐私审计）仍为 Planned；工作区两个 fixture 历史 EOL 脏标记仍未提交。

### Sprint 05 真实站点试点（中国移动冬令营 / 招商金科北森表单）与个人资料中心（2026-12-17，In Progress）

- **依据**：负责人要求尽快在真实国企实习网申页测试，先后确认「中国长城资产/中国移动冬令营/招商金科 AI 算法实习生（J32187）」；提出「这些信息希望在平台里也可以填写」并批准先做个人资料中心。
- **真实站点安全底座**（`config.py`、`server.py`、`worker.py`、`browser/tools.py`、`browser/observer.py`、`agent/graph.py`、`policy/gateway.py`、`registry/service.py`）：
  - `--real-site-pilot` 默认关闭；精确 HTTPS 目标白名单 `aihuanxin.cn`、`cmhk.zhiye.com`，静态/API 资源白名单只放行北森必要域名；任务 URL 保留 SPA `#/practiceApply?id=...` 路由；`desktop:real` 启动可见浏览器 + 独立持久化 profile `real-pilot` + 新建任务风险确认与快捷填入。
  - Observer 识别真实登录入口/密码框/验证码/滑块、北森 `.form-item__text` 标签与必填标记、Phoenix 自定义下拉/单选组（`custom_select`/`custom_radio`）；空页/未识别页绝不再误入待审核；导航增加 SPA/重定向等待。
  - 确定性填表优先：已知字段自动填写/核对；自定义下拉与单选组支持点击选项；重复标签（姓名/学历/开始时间等）不误填同一档案值并用唯一键提问；真实站点试点不再把整页交给 LLM，缺失必填逐项人工补充，未匹配可选字段保持空白；`取消报名/取消申请/撤回申请` 纳入禁止普通点击保护。
  - 修复：动作日志/字段进度统一语义键（避免重复填写死循环）；真实试点动作预算提高；失败任务重试时重新注册任务 URL；`BrowserTools.observe_settled` 支持人工接管后 SPA 重渲染等待。
- **个人资料中心**（`profile_service.py` 复用版本化字段、`resolver.py`、`runtime.py`、`api/server.py`、`api/schemas.py`、`ProfilePage.tsx`、`protocol.ts`、IPC/preload/validation）：
  - 新增 `POST /api/v1/profile/fields`（用户补充/更新任意合规资料键）与 `POST /api/v1/profile/photo`（PNG/JPG 证件照加密存 Vault 并把 `vault:attachment:` 引用写入加密 `photo` 资料）；新增 IPC `ag:profile.upsertField`、`ag:profile.uploadPhoto`（通道数 39→41，严格 key/entity/长度/枚举/MIME/大小校验）。
  - 个人档案页升级为「个人资料中心」：按基本信息/联系方式/教育背景/求职偏好展示可填写目录（性别、出生日期、证件类型/号码、民族、政治面貌、婚姻状况、籍贯、出生地、国籍、通讯地址、微信号、紧急联系人及电话、证件照、最高学历/学位、学习形式、毕业时间、意向城市、可到岗日期、期望薪资、自我评价、兴趣爱好、手头 Offer 等）；支持分类筛选、搜索、未填写补录、敏感项加密保存不回显；保留既有表格行/乐观锁修改流程。
  - `build_live_field_map` 扩展新资料键与北森标签别名；运行时把已保存证件照附件 ref 映射到「证件照」文件上传；隐藏文件输入在真实试点下允许上传已授权附件。
- **测试与验证**：
  - 后端：`.venv\Scripts\python.exe -m pytest -q tests\integration\test_profile_center.py tests\integration\test_real_site_pilot.py tests\integration\test_vault_profile_memory_e2e.py` → **6 passed**；另 `test_real_site_pilot.py + test_langgraph_hybrid_agent.py + login_takeover + policy` 多次回归全绿；`test_api_rest_and_sse.py` 4 passed。
  - 桌面：`npm --prefix apps/desktop run typecheck` 通过；`npm --prefix apps/desktop run test` **36 passed**；`npm --prefix apps/desktop run build && npm --prefix apps/desktop run test:e2e` 退出码 0 → **PASS**（`bridge methods=41`，个人档案页乐观锁冲突/修改/敏感隐藏与全流程回归通过）。
  - 真实站点实测：中国移动冬令营登录接管成功并发现账号已有审核中报名记录（未修改/未取消）；招商金科北森页面登录成功，自动核对手机号、更新邮箱、通过自定义下拉选择最高学历/最高学位、按用户确认填写意向工作地点；当前停在「证件号码」人工项，未提交。
- **遗留问题与下一步**：家庭成员/多段教育实习经历/面试可用时段等结构化资料与附件上传后续补齐；多任务并发调度器与正常浏览器+自研扩展架构待做；北森表单剩余必填项（学习形式、毕业时间、民族、政治面貌、出生地、紧急联系人、家庭成员、证件照等）在资料中心填好后可继续自动复用；真实站点提交仍严格人工确认。
- **个人资料中心内联填写（2026-12-17 续）**：按面灵截图反馈将个人档案从“逐项点开弹窗修改”改为直接可见的分组内联表单（基本信息/联系方式/教育背景/求职偏好），一次性编辑后用右上角「保存全部修改」批量保存；公开字段预填、私密/机密字段留空表示不修改并加密保存；保留乐观锁版本冲突提示与刷新；证件照仍支持加密上传。同步更新 Electron E2E 个人档案步骤（内联输入→外部并发修改→保存显示版本冲突并刷新→再次保存成功），typecheck / 36 vitest / build / E2E PASS。

### 界面文案去编程术语（2026-12-17，用户反馈「记忆键」等专业词汇不可读）

- **依据**：负责人反馈 AI 记忆页出现「记忆键」「preferred_city」「human_answer:...」等原始键名与编程词汇，要求界面不再出现这类普通用户看不懂的术语。
- **AI 记忆页**（`MemoriesPage.tsx`）：信息列改为中文名称（基于 `FIELD_LABELS` 映射，如 `available_date→可到岗时间`、`preferred_city→意向城市`）、友好来源与分类；保存范围改为「长期保存（个人资料）/仅当前岗位/仅本次任务」，敏感级别改为「普通/私密（加密）/机密（加密）」，状态改为「已确认/冲突待确认/待确认/已被替代」；移除「记忆键/作用域/作用域类型/作用域 ID/敏感级别/版本/记忆 ID/检索索引」等字段与弹窗项；新建弹窗信息名称改为中文下拉选择（仍可选搜索），编辑弹窗只展示中文名称、保存范围与当前内容，不再显示原始 ID 与版本；表格合并为「信息（含状态）/内容/保存范围（含保存方式与更新时间）/操作」，避免窄窗口下内容列被挤压。
- **其他页面去术语**：`ProfilePage`/`bridge.ts` 错误提示改为「刚在别处被更新」「这次提交与之前的内容不一致」等普通表述；人工介入/任务详情将「记忆范围」改为「保存范围」、「写入长期记忆/档案」改为「保存到个人资料」，字段名缺失时回退到中文名称；任务详情概览隐藏版本号、Checkpoint、游标、内部事件号、原始审核状态与简历版本 ID，时间线改为「执行记录」并使用中文动作/状态描述；工作台、新建任务、模型设置、侧边栏与协作面板清理「积累 AI 记忆」「持续记忆」「沉淀」「脱敏」「OpenAI 兼容」「Worker」「Mock ATS」「渲染层」等术语。
- **测试**：`npm --prefix apps/desktop run typecheck` 通过；`npm --prefix apps/desktop run test` **36 passed**；`npm --prefix apps/desktop run build` 通过；`npm --prefix apps/desktop run test:e2e` 退出码 `0` → **PASS**（记忆页断言改为中文名称与下拉选择，并新增断言页面不出现原始键 `available_date`；`pickMemoryName` 等待筛选结果稳定后选择选项，避免下拉动画竞态）。
- **遗留问题与下一步**：AI 记忆页暂未提供自定义新信息名（只能从常用资料项中选择），如后续需要可增加「自定义名称」；多段教育/家庭成员等多值资料与多任务并发仍待后续迭代。

### 个人资料中心补齐：家庭成员多条记录（2026-12-17）

- **依据**：负责人确认「先把第一步（家庭成员）搞完」，补齐个人资料中心完整版的多值结构化资料能力。
- **后端**：`ProfileService.delete_entity()` 删除某一家庭成员实体下的全部资料字段并清除关联 Vault 密文；修复 `delete_field()` 对公开字段置 `value_plain = NULL` 触发 CHECK 约束的问题（改为清空明文与密文引用并标记 `deleted`）；`server.py` 新增 `DELETE /api/v1/profile/family/{entity_key}`（`Path(pattern=r"^family_[0-9]{1,3}$")` 严格校验）。家庭成员继续复用版本化 `profile_fields`：`entity_key=family_1/family_2…`，字段为 `family_relation`（关系，公开）、`family_name`（姓名，私密加密）、`family_employer`（工作单位，公开）、`family_phone`（联系电话，私密加密）；列表接口对姓名/电话返回 `[SENSITIVE_MASKED]`，响应不出现明文。
- **桌面端**：`ProfilePage.tsx` 新增「家庭成员」分区：可添加多位、每张卡片填写关系（可下拉选择也可手填）/姓名/工作单位/联系电话，支持删除与修改，全部先暂存、点「保存全部修改」批量生效；公开字段预填，私密字段显示已加密保存且留空表示不修改；保存前校验新成员必须填写关系和姓名（电话、工作单位选填）。新增白名单 IPC `ag:profile.deleteFamilyMember`（通道 41→42，仅允许 `family_<1-3位数字>`）；`display.ts` 新增家庭成员中文标签与分组名，AI 记忆新建下拉过滤家庭成员字段以免重复出现。
- **验证**：后端 `test_profile_center.py` 新增家庭成员保存/脱敏/删除/明文零泄漏用例；`tests/integration/test_profile_center.py tests/integration/test_vault_profile_memory_e2e.py tests/integration/test_api_rest_and_sse.py` → **7 passed**。桌面 `typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（新增家庭成员添加→批量保存→界面与接口均脱敏→修改工作单位→删除→确认字段失效流程；`bridge methods=42`；新增截图 `gate-c-02b-family.png`）。
- **下一步**：继续完整版个人资料中心第二步（多段教育/实习/项目经历按条增删改），再进行面试可用时段与附件上传。

### 简历解析增强 + 个人资料多段经历卡片 + AI 记忆自动积累（2026-12-17）

- **依据**：负责人要求「项目经历和教育经历可以直接从简历中解析出来，其他信息也最好直接从简历解析」，以及「AI 记忆要自动记录每次投递中用户和 AI 对话给的信息，越来越了解用户，而不是都让用户手动增加」。
- **简历解析增强**（`backend/app/memory/resume_parser.py`）：新增常见个人信息标签解析（性别、出生日期、民族、政治面貌、婚姻状况、籍贯、出生地、国籍、紧急联系人及电话、微信号、通讯地址、期望薪资、可到岗时间、兴趣爱好）；教育字段补充「学校名称/学位/学习形式」别名并支持从教育行提取「全日制/非全日制」；新增「兴趣爱好」分节；多段教育/实习工作/项目/获奖继续按 `edu_N`/`work_N`/`proj_N`/`award_N` 分开解析。仍保持保守策略：不编造缺失日期、不自动确认（上传后点一次「全部确认」写入档案）。
- **个人档案页重构**（`ProfilePage.tsx`）：单值基本资料保持内联分组（基本信息/联系方式/求职偏好）；新增通用多段卡片 `ENTRY_SECTIONS`（教育经历：学校/专业/学历/学位/学习形式/毕业时间；实习/工作经历；项目/科研经历；获奖情况；家庭成员），简历解析确认后的多段内容自动出现在对应卡片，可直接编辑、新增、删除并随「保存全部修改」批量生效；旧版 self 教育字段自动并入首张教育卡片；私密字段（家庭成员姓名/电话）继续加密且不回显。删除接口由家庭成员专用通用化为 `DELETE /api/v1/profile/entities/{entity_key}`（仅允许 `family|edu|work|proj|award` + 1-3 位数字），IPC 白名单方法相应改为 `deleteProfileEntity`（通道数仍为 42）。
- **AI 记忆自动积累**（`HumanReviewPage.tsx`、`MemoriesPage.tsx`、`WorkbenchPage.tsx`）：人工补充回答默认 `remember_scope=profile`，自动记入 AI 记忆并在后续投递自动复用；界面改为「这条回答会自动记入 AI 记忆，后续投递遇到同类问题会直接复用」并提供「仅用于本次投递，不要记住」勾选项（不再要求用户手动选择长期保存）；AI 记忆页文案说明自动积累，手动入口改为次按钮「手动添加」；README 同步更新。
- **验证**：后端 `tests/integration/test_resume_and_profile.py tests/integration/test_profile_center.py tests/integration/test_vault_profile_memory_e2e.py tests/integration/test_api_rest_and_sse.py` → **11 passed**（新增 `test_resume_parser_extracts_more_profile_fields_and_multi_entries` 覆盖性别/政治面貌/期望薪资/可到岗时间/学习形式/兴趣爱好及多段教育、多段项目、实习、获奖解析；删除接口同时校验非法实体与 `self` 被拒绝）；桌面 `typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（新增断言：确认简历后个人档案教育经历卡片出现 `edu_1`/`edu_2` 且学校解析正确；人工补充默认自动记忆且文案含「自动记入 AI 记忆」；`bridge methods=42`；家庭成员增删改查与记忆 CRUD/复用全流程保持通过）。
- **说明与下一步**：已上传过简历的用户重新上传同一份简历并点「全部确认」即可补齐新增解析字段（不覆盖已有确认值）；后续继续做面试可用时段、其他附件上传与多任务并发。

### 个人资料中心：其他附件上传与加密管理（2026-12-17）

- **依据**：负责人要求跳过面试时段，直接实现「其他附件上传功能」。
- **后端**（`backend/app/vault/service.py`、`backend/app/api/server.py`）：新增 `PrivateVaultService.list_attachments(purpose_prefix=...)`；新增 `GET /api/v1/profile/attachments`、`POST /api/v1/profile/attachments`（multipart 文件 + 分类 `transcript/certificate/portfolio/other`；仅允许 PDF/PNG/JPG/TXT 并做 MIME/magic bytes 校验，单文件 ≤5MB；AES-256-GCM 加密存入 Vault，`purpose=profile_attachment:<category>`；响应与列表均不返回 `vault_ref`/明文）、`DELETE /api/v1/profile/attachments/{attachment_id}`（严格校验 `att-[0-9a-f]{12}`，仅允许删除资料附件，软删并删除密文文件）。
- **桌面端**（`ProfilePage.tsx`、`protocol.ts`/`preload.ts`/`ipc.ts`/`hooks.ts`）：个人档案页底部新增「其他附件」分区：选择类型（成绩单/证书/作品集/其他）、上传附件（PDF/PNG/JPG/TXT，单个不超过 5MB）、列表展示文件名/类型/格式/大小/上传时间/「已加密保存」、删除（Popconfirm 二次确认）；新增 3 个白名单 IPC `ag:profile.listAttachments/uploadAttachment/deleteAttachment`（通道 42→45，严格 MIME/分类/附件 ID 校验）；`invalidateResumeQueries` 同步刷新附件列表。
- **验证**：后端 `test_profile_center.py` 新增 `test_profile_attachments_upload_list_delete_and_validation`（上传 TXT、列表无 `vault_ref`/明文、非法分类 422、非法 MIME 415、Vault 解密可还原且磁盘零明文、删除后列表为空），`test_profile_center.py` → **3 passed**；桌面 `typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`bridge methods=45`；新增流程：选择「成绩单」→上传 PDF→接口返回分类/大小且无 `vault_ref`→界面显示元数据与「已加密保存」→删除确认→列表消失；新增截图 `gate-c-02c-attachments.png`）。
- **说明与下一步**：附件已加密保存在本机并带分类，暂支持 PDF/PNG/JPG/TXT、单文件 5MB；尚未接入自动填表上传（留待多段资料与表单联动一步）。

### 个人资料中心联动自动填表：多段资料与附件自动匹配（2026-12-17）

- **依据**：负责人要求把第一步剩余的多段资料与附件接入自动填表，并强调「不要屎山代码」。
- **统一绑定模块**（新增 `backend/app/memory/profile_entries.py`）：`build_profile_fill_context(profile, vault)` 从已确认资料构建 `entries`（按实体序号排序：`edu_1.university→profile:edu_1:university`、`family_2.family_name→profile:family_2:family_name`、`proj_1.project_experience…`，教育兼容旧 `self` 字段）与 `attachments`（按 `profile_attachment:<category>` 分类，简历/证件照关键词不误匹配）；集中维护 `section_kind`、`entry_field_for`、`attachment_category_for` 别名规则。
- **页面分节上下文**（`observer.py`、`domain/models.py`）：`_EXTRACT_JS` 为每个元素提取短静态分节标题 `section_hint`（仅教育经历/家庭成员/项目经历/获奖情况/成绩单/证书等标题文本，不采集用户输入）；`ObservedElement` 新增可选 `section_hint`，不参与结构指纹。
- **执行器接入**（`agent/graph.py`、`api/runtime.py`）：
  - `HybridLangGraphAgent` 支持 `fill_context`：`_resolve_entry_binding` 按 `section_hint` 判定条目类型，经 `entry_field_for` 映射字段，并按同类型同字段的 DOM 出现顺序依次绑定 `edu_1…`、`family_1…`、`work_1…`、`proj_1…`、`award_1…`；无分节标题时对重复教育类标签按出现顺序绑定；条目用尽或缺失时保持保守策略（必填转人工、选填留空）。
  - 附件文件控件：在简历/证件照映射之外，按标签/名称/分节标题匹配附件分类（成绩单→transcript、证书→certificate、作品集→portfolio、其他→other），绑定对应加密附件 `vault:attachment:<id>`，同分类多文件按 DOM 顺序匹配；成功上传继续计入 `used_attachment_refs` 供审核清单脱敏展示。
  - `make_langgraph_worker_runner` 与 `AppRuntime` 新增 `fill_context_provider`；单值字段仍走既有 `field_map`，Mock ATS 与普通表单路径不变。
- **顺带修复**：`browser/tools.py` `fill` 在 blur 后增加 150ms 等待再等 `networkidle`，修复失焦异步校验响应尚未返回就被判定 `FIELD_VERIFIED` 的竞态。
- **验证**：新增 `tests/integration/test_profile_autofill.py`（别名/分类单测 + 本地 HTTP 表单 + 真实 Observer + 真实资料/附件）：验证两段教育、两位家庭成员（含私密姓名/电话解密）、项目经历、成绩单附件均映射正确；首个计划为 `FillToolCall(profile:edu_1:university)`、附件控件为 `UploadToolCall(vault:attachment:…)`；无分节标题的重复「学校名称」按序映射 `edu_1`/`edu_2`；`section_hint` 正确提取。`test_profile_autofill.py + test_real_site_pilot.py + test_observer_and_tools.py` → **12 passed**；`test_langgraph_hybrid_agent.py + test_executor_and_human.py + test_profile_center.py + test_profile_autofill.py` → **13 passed**。
- **说明与下一步**：真实北森页面的分节 DOM 可能不同，已按静态分节标题与重复标签顺序做兼容；若真实页面无可识别分节标题，仍会按原保守策略请用户补充，实测时只需在 `profile_entries.py` 别名/观察器关键词集中补充规则即可。面试可用时段仍按负责人要求暂缓。

### 真实北森页面自动填表验证与修复（2026-12-17）

- **验证方式**：停止桌面端后用独立本地后端进程（真实 app-data、`--headed --browser-profile real-pilot --real-site-pilot`）对「招商局集团 / 招商金科-AI算法实习生（J32187）」真实北森表单执行自动填表，不调用审核通过/提交接口，不进行任何提交；验证任务记录保留在本地库（`task-32784c02f053`、`task-a00ceff79929`、`task-fe7fe6dd309d`、`task-acb271a660b9`、`task-a48f86eb603f`，均未提交）。
- **验证发现与修复**：
  1. 意向工作地点（档案值「深圳，广州」）与 Phoenix 自定义下拉选项不匹配导致 `VALIDATION_FAILED`：在 `browser/tools.py` 抽取共享 `pick_choice_label()`（整值/多值拆分匹配 + 省/市/区行政后缀归一化精确与包含匹配），并支持虚拟化长下拉滚动查找；`agent/graph.py` 原生 `select` 分支复用同一匹配函数。
  2. 证件照自动上传触发 `assert_state_sanitized` 误报 `POLICY_DENIED`：`profile:self:photo` 加密保存的是内部 `vault:attachment:` 引用，被 `PrivateVaultService` 注册为敏感 canary，进入 AgentState 的 `used_attachment_refs`/plan 时被拦截；修复 `store_secret`/`decrypt_secret` 不再把 `vault:attachment:`/`vault:secret:` 内部引用注册为敏感值。
- **验证结果**：真实页面已自动核对/填写 20 项动作全部 verified：意向工作地点、性别、出生日期、邮箱、手机号、证件号码（此前阻塞项已自动填入）、最高学历、学习形式（教育条目绑定）、最高学位、民族、婚姻状况、政治面貌、出生地、国籍、通讯地址、紧急联系人、紧急联系电话、证件照上传（加密附件）、手头 Offer 情况。表单在「籍贯」Phoenix 自定义下拉处无法匹配选项（`Custom dropdown has no matching option for '福建漳州'`），重试后以 `NO_PROGRESS` 失败；未进入审核、未提交。后续需要抓取该控件真实选项/交互（可能为省市联动或非可见选项）并把此类重复失败转为人工补充而非任务失败。项目/家庭成员/其他附件在真实页面的自动填写尚未验证到（页面未进行到对应分节，且档案当前无家庭成员与其他附件）。
- **测试**：`tests/integration/test_profile_autofill.py` 新增多值/行政区后缀匹配断言；`tests/integration/test_profile_center.py` 新增照片内部引用不得成为敏感 canary 断言；`test_profile_autofill.py + test_observer_and_tools.py + test_profile_center.py` 回归通过。
- **补充修复与最终结果（2026-12-17）**：检查真实页面发现「籍贯」为 Phoenix 省/市/区三级联动控件且页面已有与档案兼容的值（如档案「福建漳州」对应页面「福建省/漳州市/平和县」）；此前 `verify_field` 严格字符串比较误判不一致并尝试覆盖，导致三级联动下拉无法匹配后失败。新增 `browser/tools.py` `values_compatible()`，支持多值、分隔符及省/市/县行政后缀兼容比对，`verify_field` 改用该比对。重新对真实北森页面执行自动填表：**31 项动作全部 verified 并进入 `review`（待审核）状态，无待人工请求、无错误**——覆盖意向工作地点、性别、出生日期、邮箱、手机号、证件号码、最高学历/学位、学习形式、民族、婚姻状况、政治面貌、出生地、国籍、通讯地址、紧急联系人及电话、证件照上传、手头 Offer、籍贯核对、可到岗时间、期望薪资、两段教育经历（`profile:edu_1/edu_2` 学校/专业/学历核对）、兴趣爱好；**未点击审核授权、未提交**（验证任务 `task-8192a4a91215`，`bridge`/Worker 记录在本地库）。空白表单上三级联动的自动点击填写（非已有值核对）后续需要时再实现。

### 个人资料中心收尾：空白地区三级联动填写与失败转人工（2026-12-17）

- **空白籍贯/地区三级联动自动选择**（`backend/app/browser/tools.py`）：`_choose_custom_select()` 打开 Phoenix 自定义控件后优先检测 `.common-unmodeled-layer .area-selector-container`，新增 `_choose_region_picker()` 按省/市/区逐层匹配 `.area-item-container .area-text-label`（归一化省/市/县后缀），有下一级时点击 `.area-item-name` 下钻，末级/可选项点击 `.icon-container` 单选；支持档案紧凑值（如「福建漳州」→ 省+市）及完整带区县值。
- **自动填写失败转人工**（`backend/app/agent/graph.py`）：新增 `_field_automation_failed()` 识别同一字段已发生的 `fill/select/upload` 工具失败（如自定义下拉无可匹配选项）；必填字段不再反复重试直到 `NO_PROGRESS`，而是生成人工补充请求；选填字段保持留空。`_deterministic_plan` 新增可选 `failure_counts` 参数并接入 `_plan_node_body`。
- **测试**：`tests/integration/test_profile_autofill.py` 新增（1）地区三级联动本地 DOM 测试：档案「福建漳州」在近似真实 Phoenix 地区选择器结构上自动选出「福建省/漳州市」；（2）`failure_counts={"fill:native_place:VALIDATION_FAILED":1}` 时计划返回人工补充 `("native_place", "籍贯")`。`test_profile_autofill.py` → **3 passed**。真实页面空值三级联动因当前草稿已有值未做破坏性清空实测，DOM 选择器与交互按真实页面结构复刻验证。
- **说明**：验证遗留的失败任务记录（均为未提交的验证任务）仍保留在本地任务库中，未做删除；真实北森页面的项目/家庭成员/其他附件分节仍待有对应档案数据时实测。

### 第二步（多任务并发）：方案 B 共享可见浏览器 + 任务池 + 集中人工收件箱（2026-12-17）

- **依据**：负责人选择方案 B（同一可见 Chromium 窗口多标签页并发），确认任务池并发、共享浏览器多页面、集中人工收件箱；默认最大并发 2 可配置；真实站点同域名串行、不同域名可并行，本地/Mock 可并行；`waiting_human`/`review` 释放并发槽位但保留任务标签页与检查点；提交仍严格逐任务人工审核授权、绝不自动提交。
- **共享浏览器宿主**（新增 `backend/app/browser/shared.py`，抽取 `browser/guards.py`）：单一 Chromium（持久化 profile 只由一个进程打开）由独立 asyncio 事件循环线程持有；每个任务拥有独立标签页（Page），现有同步工具/观察器通过线程安全 `PlaywrightSyncProxy` 把调用转发到该循环，实现真正的多标签并发；每页独立安装任务级域名路由守卫、3xx/5xx 响应守卫、弹窗关闭与提交守卫；持久化 profile 复用初始空白页并在全部标签关闭后自动回收上下文、下次任务懒重启；清除 profile 前先关闭共享浏览器释放目录锁。`VaultProfileMemoryResolver.bind_context` 改为线程本地上下文并在每个任务作业线程绑定，`RedactionGuard` 加锁，保证并发任务记忆作用域/脱敏互不串扰。
- **任务池调度**（新增 `backend/app/tasks/scheduling.py`，重写 `backend/app/tasks/worker.py` 为 `TaskPoolWorker`）：`AppConfig.max_concurrent_tasks` 默认 2（`--max-concurrent-tasks` / 桌面端环境变量 `APPLYAGENT_MAX_CONCURRENT_TASKS` 可配置）；真实远端站点按 origin 串行（本地/Mock/回环允许并行）；槽位或同域繁忙时 `request_start` 返回排队并记录待执行请求，任务进入待人工/待审核/暂停/失败/取消等释放槽位后自动按序派发；启动/提交/核验均为任务级线程作业，`wait_until_idle` 覆盖活动作业、排队请求与后台操作；`TaskStore.claim_task` 支持并发上限与远端 origin 串行校验（默认仍保留旧单槽语义）；`waiting_human` 保留标签页与检查点并聚焦可见窗口，`review` 保留标签页供逐任务审核/提交/核验。
- **后端接口**（`backend/app/api/server.py`、`runtime.py`）：新增 `GET /api/v1/human-inbox`（跨任务聚合 `waiting_human/review/verifying` 待处理任务及待回答请求）；`/api/v1/health` 增加 `max_concurrent_tasks`、`active_task_count`、`pending_task_count`、`active_tasks`；任务序列化增加 `waiting_for_slot`。
- **桌面端**（`TaskTabsBar.tsx`、`HumanReviewPage.tsx`、`TaskDetailPage.tsx`、`TasksPage.tsx`、`RightPanel.tsx`、`protocol.ts`/`preload.ts`/`ipc.ts`/`hooks.ts`）：新增顶部多任务切换标签栏（显示状态、排队中/需你处理与并发/排队计数）；人工介入页改为集中人工收件箱数据源并修复缓存陈旧时的任务选中竞态（优先跟随当前关注任务）；任务详情对排队任务展示「正在排队等待执行名额」提示并隐藏重复开始按钮；任务列表/协作面板显示并发与排队状态；新增白名单 IPC `ag:tasks.humanInbox`（通道 45→46）。
- **验证**：
  - 新增 `tests/integration/test_task_pool_concurrency.py` **5 passed**：两任务在共享浏览器不同标签页真并行（栅栏 + 页面标记隔离）、第三任务排队并在前任务进入 `waiting_human` 时释放槽位自动启动且恢复后复用原标签页、同远端域名串行/不同远端域名并行、API 并发池健康与排队可见性、集中人工收件箱聚合。定向回归 `test_task_pool_concurrency + test_single_task_worker + test_browser_session` → **8 passed**；`test_langgraph_hybrid_agent + test_login_takeover + test_executor_and_human` → **10 passed**；`test_gate_d_fullstack + test_api_rest_and_sse + test_review_and_submission + test_profile_autofill + test_real_site_pilot + test_profile_center` → **24 passed**。
  - 桌面端：`npm run typecheck` 通过、`npm run test` **36 passed**、`npm run build` 通过、`npm run test:e2e` 退出码 0 → **PASS**（`bridge methods=46`，完整既有流程回归通过；E2E 主进程日志环形缓冲 500→3000 以保留启动期脱敏令牌行供泄漏审计）。
  - 后端全量 `pytest -q`：**106 passed, 1 failed（既有问题）**——失败项 `tests/e2e/test_sprint03_eval.py` 的 `IDEM01`/`REV01` 用例因 Sprint 03 评测使用 `https://careers.example.invalid/...` 远端域名，而 `e1870ca` 已存在的真实站点默认拒绝策略（`real_site_pilot=False`）返回 403，与本次第二步改动无关，未修改该历史评测用例。
- **说明与下一步**：正常浏览器扩展架构按要求后续再评估；真实北森站点多任务实测（两个不同域名或同域串行）可在桌面端开启 `--real-site-pilot` 后由用户手动发起验证，提交仍严格人工确认。

### 对齐面灵：任意 HTTPS 站点显式授权 + 真实站点云端 AI 规划 + 开放题草稿人工收件箱（2026-12-17）

- **依据**：负责人选择方案 A（创建任务时粘贴任意 https 链接 + 用户确认授权），AI 模型使用云端 API，保持人工登录/验证码/审核提交，其余功能对齐面灵。
- **任意 HTTPS 站点授权与真实站点资源放行**（`0005_site_authorization.sql`、`policy/site_authorization.py`、`api/server.py`、`api/runtime.py`、`tasks/worker.py`、`api/schemas.py`、`policy/gateway.py`、`browser/session.py`、`browser/shared.py`、`browser/tools.py`、`browser/observer.py`）：
  - 真实站点模式仍默认关闭且远程仅允许 `https://`；创建任务时除旧静态试点白名单外，任意公网 HTTPS 站点首次访问必须在请求中携带 `site_authorized=true` 明确确认授权，确认后将规范化 origin 持久化到 `authorized_origins`（后续任务免重复确认、更新最近使用时间）；新增 `GET /api/v1/sites/authorized` 与 `POST /api/v1/sites/authorized/revoke`，撤销后新任务及重新创建浏览器上下文的 worker 会再次拒绝。
  - 真实站点模式新增 `PolicyGateway.authorize_subresource_url`：对已授权真实站点放行页面自身的公网 HTTPS 子资源/跳转（仍在任何模式下拒绝内网/回环地址；程序化导航 `authorize_url` 仍严格限定任务 origin），解决第三方 CDN/API 被拦截导致网站页面加载不全的问题；`/route` 守卫同时放行 `data:`/`blob:` 本地资源。
  - 登录页观察优化：页面存在可见表单输入且仅有页头“登录”链接时不再误判为登录墙；密码输入、验证码提示、登录路由仍严格进入人工接管。
- **云端 AI 接入真实站点规划**（`agent/graph.py`、`agent/state.py`、`providers/context_builder.py`、`providers/schemas.py`、`memory/resolver.py`）：
  - 真实站点模式不再跳过 LLM Planner，仍保持确定性规则优先，仅对固定规则无法解决的未知必填字段/开放题/下拉选项不匹配调用已配置的云端（或本地/混合）模型；模型无法点击下一步/审核按钮跳过仍未解决的必填字段；模型请求失败/被策略拒绝时在真实站点模式回退人工补充而不失败任务；`verify_ready_for_review` 独立门禁、严格 ActionPlan schema（仍禁止 submit/任意 JS）、出站 canary 防火墙与敏感值引用制保持不变。
  - 真实站点页面观察上下文预算由 8000 提升至 12000 字符；`[FACT_REFS]` 增加多段资料条目引用（`profile:edu_1:...` 等）与个人资料范围已确认记忆（`list_confirmed_memory_facts`，私密/机密仅 `[SENSITIVE_MASKED]` 预览）；`_lookup_value_ref` 支持 `live:<字段键>` 复用历史人工回答记忆；真实站点未知字段被用户回答后，后续任务即使未启用模型也可直接复用（自动记入 AI 记忆）。
  - 真实站点多步表单通过可见非提交的「下一步/下一页/继续/预览/Review」按钮自动推进（无需模拟页 `data-page-kind` 属性）。
  - `AskHumanAction` 新增可选 `field_label` 与 `suggested_answer`（最大值 120/2000）；主观开放题由 AI 在 `suggested_answer` 草拟答案存入 `human_requests.question_schema_json`，必须经人工收件箱核对/修改并提交后才填写到表单且自动写入 AI 记忆；模型给出的 `field_key` 会在真实站点模式下规范化到页面元素的确定性语义键以保证回答后能匹配回填。
- **接口与桌面端**（`api/server.py`、`HumanReviewPage.tsx`、`CreateTaskModal.tsx`、`SettingsPage.tsx`、`protocol.ts`/`preload.ts`/`ipc.ts`/`hooks.ts`）：
  - 任务请求与集中人工收件箱接口返回 `question`、`suggested_answer`；人工介入页展示 AI 草稿提示并预填可编辑答案。
  - 新建任务弹窗在真实站点模式改为支持任意 HTTPS 链接：实时展示规范化目标 origin 与已授权/首次访问标签、展示云端 AI 就绪状态与说明、必须勾选授权确认后方可创建（链接变更自动清除勾选），移除“首轮仅开放两个站点”的硬编码提示。
  - 设置页新增「已授权网站」面板展示授权/最近使用时间并支持撤销；模型设置页补充真实网站建议使用云端 API 的说明；新增 2 个白名单 IPC（`getAuthorizedSites`/`revokeAuthorizedSite`，通道 46→48）。
- **验证**：
  - 新增 `tests/integration/test_real_site_authorization.py` **5 passed**：未授权/非 https 拒绝、授权创建与持久化、后续任务免确认、撤销后再拒绝、非法撤销请求、真实站点模式关闭仍拒绝、公共子资源放行但内网/回环/程序化导航仍拒绝、真实站点 AI 匹配下拉选项 + 开放题草稿进入人工请求 + 用户确认后填写 + 第二任务无需模型直接复用记忆（含 `fill_context` 引用与零 canary 泄漏）、人工请求接口返回 AI 建议答案。
  - 后端定向回归（`test_real_site_authorization + test_langgraph_hybrid_agent + test_profile_autofill + test_real_site_pilot + test_task_pool_concurrency`）→ **22 passed**；全量 `pytest -q`：**111 passed, 1 failed（既有问题）**——失败项仍为 `tests/e2e/test_sprint03_eval.py` 的 `IDEM01`/`REV01` 使用远端 `.invalid` 域名被默认真实站点策略 403，与本次改动无关。
  - 桌面端：`npm run typecheck` 通过、`npm run test` **36 passed**、`npm run build` 通过、`npm run test:e2e` 退出码 `0` → **PASS**（`bridge methods=48`，完整既有流程回归通过）。
- **说明与下一步**：真实站点 AI 需用户在「模型设置」启用云端 API 并测试连接；未启用时仍按固定规则 + 人工补充运行。开放题草稿、未知字段映射与多步翻页的实际准确率依赖所配置模型，建议在真实招聘网站逐站实测；登录验证码仍必须由本人在可见浏览器完成，最终提交仍需逐任务人工审核授权、绝不自动提交。

### AI 助手对话（参考面灵）：本地会话历史 + 云端模型多轮对话 + 脱敏资料上下文（2026-12-17）

- **依据**：用户提供招商局 `cmhk.zhiye.com` 登录测试链接，并希望「有地方可以和 AI 对话，参考面灵」。
- **后端**（`0006_ai_chat.sql`、`chat/service.py`、`chat/context.py`、`providers/openai_compatible.py`、`providers/router.py`、`api/runtime.py`、`api/schemas.py`、`api/server.py`）：
  - 新增 `chat_conversations`/`chat_messages` 表与 `ChatService`：会话列表（含条数与最近消息预览）、会话详情、首条消息自动生成标题、删除会话、原子写入用户+助手消息；写入前统一经 `RedactionGuard` 脱敏。
  - 新增 `GET /api/v1/chat/conversations`、`GET /api/v1/chat/conversations/{id}`、`POST /api/v1/chat/messages`（`content` 1-4000 字，可选 `conversation_id`，缺省自动新建会话）、`DELETE /api/v1/chat/conversations/{id}`。
  - `OpenAICompatibleProvider` 新增 `chat_completion` 自由对话方法（复用所选本地/云端/混合模型、API Key 认证与超时；发送前与响应后均执行敏感 canary 防火墙）；`FallbackPlannerProvider` 同步支持聊天本地优先/云端兜底；`AppRuntime.chat_with_ai` 在模型未配置时返回 `MODEL_NOT_CONFIGURED` 引导，调用失败不会产生空会话。
  - 系统提示词参考面灵求职助手，注入本地脱敏摘要（已确认个人资料、AI 记忆、最近 8 个任务与本地附件清单；私密/机密值仅 `[SENSITIVE_MASKED]`，不发送原文），历史仅带最近 20 条消息；明确要求不编造经历、不索取验证码/密码、不声称已修改资料或提交申请。
- **桌面端**（`ChatPage.tsx`、`App.tsx`、`state/route.ts`、`Sidebar.tsx`、`protocol.ts`/`preload.ts`/`ipc.ts`/`bridge.ts`、`global.css`）：
  - 新增「总览 → AI 助手」页面：左侧为对话记录列表（自动标题、最近时间、条数、预览、删除确认），右侧为聊天气泡、欢迎页与 4 个快捷提问、Enter 发送/Shift+Enter 换行、发送中与错误提示；顶部展示当前模型标签，模型未配置时显示引导与「去模型设置」按钮。
  - 新增 4 个白名单 IPC（`listChatConversations`/`getChatConversation`/`sendChatMessage`/`deleteChatConversation`，通道 48→52），聊天请求主进程超时 120 秒；模型未配置/请求失败/输出异常错误码映射为中文提示。
- **验证**：
  - 新增 `tests/integration/test_ai_chat.py` **2 passed**：模型未配置返回 `MODEL_NOT_CONFIGURED` 且不产生会话；注入假模型验证会话创建、自动标题、多轮历史裁剪、列表/详情/删除；验证系统提示词包含已确认资料/AI 记忆/任务摘要与 `[SENSITIVE_MASKED]` 且不泄露明文手机号，用户输入中的敏感值被 `[REDACTED]` 脱敏；`OpenAICompatibleProvider.chat_completion` 请求格式与出站/入站 canary 拦截。
  - 后端定向回归（`test_ai_chat + test_llm_settings + test_providers_and_context + test_real_site_authorization + test_langgraph_hybrid_agent + test_api_rest_and_sse`）→ **25 passed**。
  - 桌面端：`typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`bridge methods=52`，新增 AI 助手页面加载与模型未配置引导断言）。
- **说明与下一步**：AI 助手当前为只读问答与建议，不会自动修改资料/记忆或提交申请；需先在「模型设置」启用云端 API（推荐）或本地/混合模型。招商局 `cmhk.zhiye.com` 登录链接可作为真实站点测试链接在新建任务中粘贴使用（登录/验证码由本人在可见浏览器接管，提交仍需逐任务人工审核授权）。

### 面灵风格常驻右侧 AI Agent：任务级对话 + 实时动作汇报 + 每个投递网页右侧对话框（2026-12-17）

- **依据**：负责人要求「AI 做成一个 agent，参考面灵：AI 对话和 agent 操作一直出现在右边对话框，像 Codex/WorkBuddy；每次投递公司打开网页后，对话框出现在每个网页右边，网页一边操作，对话框一边显示 agent 现在在干嘛」。结合面灵更新日志（「AI 执行的每一步显示具体动作，如读取简历/填写教育经历」「AI 任务列表按公司、岗位或对话内容查找」「在对话中交给 AI 任务」）实现常驻右侧 Agent 面板与网页内浮层。
- **后端：任务级对话与 Agent 动作描述**
  - 新增迁移 `0007_task_chat.sql`（`chat_conversations.task_id` + 索引）；`ChatService` 支持任务级会话查找/创建（`find_task_conversation`、会话序列化含 `task_id`），`chat_with_ai` 支持 `task_id` 参数（同一任务复用同一对话，消息仍经脱敏与 canary 防火墙）；`GET /api/v1/chat/conversations/{id}`、`POST /api/v1/chat/messages` 兼容任务级对话；新增 `GET /api/v1/tasks/{task_id}/chat` 返回任务对话、消息与动作步骤；对话摘要新增「当前投递任务」区块（公司/岗位、状态、待处理请求、最近 Agent 动作）与任务协作提示词。
  - 新增 `tasks/agent_activity.py`：把任务事件流翻译成具体动作（「正在打开招聘页面」「正在填写 姓名」「已选择 意向城市」「已上传 简历附件」「正在核对 姓名」「已点击 下一步」「需要你补充：可到岗时间」「等待你本人完成验证码」「表单已填写完成，等待你审核确认」「投递成功」等，含字段中文映射与状态中文标签，统一脱敏）。
  - `AppRuntime.build_task_agent_panel(task_id)` 输出脱敏后的任务实时快照（状态、公司/岗位、待处理请求、最近 28 条动作步骤、任务对话最近 30 条消息、会话 ID），供网页浮层轮询；`AppRuntime.chat_with_ai` 增加 `task_id` 绑定并将历史会话自动关联任务。
- **浏览器网页内右侧 AI Agent 浮层**（新增 `browser/agent_panel.py`、`browser/shared.py`、`tasks/worker.py`）
  - 真实站点模式下为每个任务标签页通过 Playwright `expose_binding` + `add_init_script` 注入 Shadow DOM 浮层（`#apply-agent-panel-root`，360px 固定右侧，可收起为「AI 助手」竖条）；样式使用 constructable stylesheet/Shadow DOM 隔离，不影响网页 CSS、不进入页面 DOM 查询，也不被 `PageObserver` 识别为表单字段。
  - 浮层每 1.5 秒通过绑定轮询当前任务状态与最近动作/对话，按时间线混合展示 Agent 动作步骤（带状态色点）与用户/AI 聊天气泡；顶部显示公司/岗位与任务状态（如「正在自动填写 / 等待你处理 / 等待你审核确认 / 投递成功」），有待你处理事项时显示提醒横幅；底部提供输入框（Enter 发送 / Shift+Enter 换行）直接与任务级 AI 对话（聊天在 executor 线程执行，不阻塞浏览器事件循环；未配置模型/异常时在浮层内提示）；登录、验证码与最终提交仍由本人确认。
  - `TaskPanelBridge` 的轮询与聊天回调来自 `AppRuntime` 的任务面板快照与对话服务；普通本地测试/未启用真实站点模式时不会注入。
- **桌面端：右侧常驻 AI Agent 面板**（`RightPanel.tsx`、`utils/agentSteps.ts`、`hooks.ts`、`protocol.ts`/`preload.ts`/`ipc.ts`、`global.css`）
  - 右侧面板（宽度 344→380px，可收起）改为常驻「AI 助手」：头部显示标题、当前任务公司/岗位或当前模型；聚焦任务时展示任务状态条、待处理请求提醒（一键「去处理」）、Agent 实时动作步骤（SSE 事件 + `GET /tasks/{id}/chat` 持久化步骤合并去重）与任务级 AI 对话，时间线按时间排序自动滚动；底部输入框可随时问「现在在干嘛？」或补充要求；未聚焦任务时作为全局 AI 对话（加载最近非任务对话、欢迎快捷提问与最近任务快捷入口）；模型未配置时仍显示实时 Agent 动作并引导去设置；失效的本地聚焦任务会自动清空回退到全局对话。
  - 新增白名单 IPC `ag:tasks.getChat`（通道 52→53）；`sendChatMessage` 校验并透传 `task_id`；新增 `describeAgentStep` 将任务事件映射为与后端一致的中文具体动作（字段名通过 `display.ts` 中文映射）。
- **验证**：
  - 后端新增 `tests/integration/test_agent_panel_overlay.py` **1 passed**：真实共享浏览器会话注入浮层，验证 Shadow DOM 挂载、状态/公司岗位/动作步骤/历史对话显示、动作更新（「已填写 姓名」）、浮层控件不被页面 `querySelectorAll('textarea')` 识别、通过浮层输入发送对话并收到 AI 回复、绑定轮询与聊天参数正确。
  - `tests/integration/test_ai_chat.py` 增至 **3 passed**：新增任务级对话与动作步骤用例（任务对话创建与自动标题、任务上下文摘要包含公司/岗位/待处理请求/「已填写 姓名」、对话历史复用、`GET /tasks/{id}/chat` 返回步骤与消息、面板快照包含任务对话）。
  - 后端定向回归（`test_ai_chat + test_agent_panel_overlay + test_real_site_authorization + test_task_pool_concurrency + test_providers_and_context`）→ **17 passed**。
  - 桌面端：`typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`bridge methods=53`，新增右侧 AI 助手常驻面板断言；E2E 中 `提交结果待核验` 等待改为限定 `.ag-center-scroll` 避免右侧 Agent 面板文本提前命中）。
- **说明与下一步**：桌面端右侧面板与投递网页内浮层均只展示脱敏动作与对话，不会绕过登录/验证码或自动提交；真实站点浮层仅在 `--real-site-pilot` 任务的浏览器标签页注入。AI 模型仍需在「模型设置」启用云端 API（推荐）或本地/混合模型；未配置时仍可看到 Agent 实时动作与任务进度。

### 右侧对话 ↔ 人工请求闭环：验证码/登录/缺失信息直接在对话中处理（2026-12-17）

- **依据**：负责人确认按面灵模式落地方案第一步「先打通右侧对话与人工请求的闭环」：需要验证码/登录/补充信息时直接在右侧对话框问用户，用户回答后继续执行，不必跳到人工介入页。
- **后端识别与元数据**（`agent/graph.py`、`agent/state.py`、`api/server.py`、`api/runtime.py`）：
  - 新增 `detect_takeover_interaction(obs, req_kind)`：登录页标记为 `manual`（网页内本人登录后点我已完成）；验证码页检测是否存在「短信验证码」输入框且带有「发送/获取验证码」按钮、手机号字段或短信/手机标签，满足则标记为 `sms_code`，否则（图形/滑块/安全校验）保持 `manual`；写入 `AgentState.pending_interaction` 并持久化到 `human_requests.question_schema_json.interaction`，同时生成对应中文问题文案。
  - 任务请求列表、集中人工收件箱与网页浮层快照均返回 `interaction`、`question`、`suggested_answer`；浮层快照新增任务 `revision`。
  - `AppRuntime` 新增 `handle_task_panel_action`、`continue_takeover_from_panel`、`answer_human_from_panel`、`submit_verification_code_from_panel`：
    - 文本回答：与人工介入页一致写入 AI 记忆（敏感字段自动按 private 加密保存、支持仅本次 task_only）、解析请求并重新排队/自动开始任务；
    - 登录/人工验证：解析 takeover 请求并重新开始任务（不写入记忆）；
    - 短信验证码：校验 4-8 位字母数字，调用浏览器会话把用户提供的验证码填入页面验证码输入框并尝试点击「登录/验证/确定/确认/继续/下一步」类安全按钮（明确跳过「发送/获取/重新发送」按钮，不触碰最终申请提交）；填入成功并提交后解析请求并继续任务；若页面未找到可安全点击的按钮则保留请求并提示用户在网页点击验证/登录后点「我已完成」；验证码仅作一次性页面填写，不进入记忆、事件、聊天记录或日志；
  - 新增接口 `POST /api/v1/tasks/{task_id}/verification-code`（`VerificationCodeRequest{code,request_id?,expected_revision}`）；原有 `/answers` 继续拒绝 login/captcha 请求。
- **浏览器网页内浮层**（`browser/agent_panel.py`、`browser/shared.py`、`tasks/worker.py`）：
  - 新增 `apply_verification_code_in_page(session, code)`（在可见页面定位验证码输入框并 `fill`，安全匹配确认按钮点击，不记录验证码）与 `TaskPoolWorker.apply_verification_code`（会话不存在时返回友好提示）。
  - 浮层新增 `.reqs` 人工请求卡片区域：登录/图形验证码显示「我已完成」；短信验证码显示输入框 +「提交验证码」+「我已完成」并注明一次性不保存；缺失字段/开放题显示预填 AI 草稿的多行输入、「仅本次不记住」勾选与「提交回答」；提交后通过 `TaskPanelBridge` 的 `continue_takeover` / `submit_code` / `answer` 动作在 executor 线程调用后端，成功后立即刷新并隐藏卡片，失败在卡片内显示错误且保留输入草稿（轮询不再清空正在输入的内容）。
- **桌面端右侧 AI 面板**（`RightPanel.tsx`、`protocol.ts`/`preload.ts`/`ipc.ts`、`global.css`）：
  - 待处理请求不再只是顶部提醒，而是以对话卡片直接插入右侧时间线：支持登录/人工验证「打开页面 / 我已完成」、短信验证码「提交验证码」、缺失字段/开放题直接填写并提交（默认自动记入 AI 记忆，可勾选仅本次不记住），提交成功后自动刷新任务、请求、对话与人工收件箱并继续执行。
  - 新增白名单 IPC `ag:tasks.submitVerification`（通道 53→54，严格校验 4-8 位字母数字验证码、请求 ID 与 expected_revision），类型与校验单测同步。
- **验证**：
  - 新增 `tests/integration/test_human_panel_loop.py` **3 passed**：验证码类型识别（短信/图形/登录）、真实本地页面上验证码填框并点击确认按钮且不会点击「发送验证码」、无输入框页面失败提示、右侧动作闭环（文本回答写入记忆并继续、登录确认继续、短信验证码一次性填写且不落记忆/事件/对话、图形验证码拒绝走验证码接口、非法验证码校验）。
  - `tests/integration/test_agent_panel_overlay.py` 扩展后通过：浮层展示短信验证码卡片，在 Shadow DOM 卡片输入验证码并点击提交，桥接收到 `submit_code` 动作后卡片消失。
  - 后端定向回归（`test_human_panel_loop + test_agent_panel_overlay + test_real_site_authorization + test_langgraph_hybrid_agent + test_profile_autofill + test_login_takeover + test_task_pool_concurrency + test_providers_and_context`）→ **27 passed**。
  - 桌面端：`typecheck` 通过、`vitest` **36 passed**、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`bridge methods=54`）。
- **说明与下一步**：图形/滑块验证码仍必须由本人在可见网页中完成；短信验证码由用户本人提供并仅用于本次填写，不保存不记忆；最终提交仍逐任务人工审核授权。下一步按计划实现投递清单与一键批量投递。

### 并行四线开发与合并：投递清单、对话指令控制、验证码发送增强（2026-12-17）

- **依据**：负责人要求多个 session 并行开发；以 `f421e33` 为基线创建 4 个独立 worktree/分支，由集成会话合并、解决冲突并统一回归。分支提交：`feat/batch-backend`（`5ad7b07` → 合并 `0bf8ffd`）、`feat/batch-ui`（`ebd0a88` → 合并 `728fa7f`）、`feat/chat-commands`（`d3f6ba4` → 合并 `e7e3f96`）、`feat/verify-enhance`（`32140de` → 合并 `1af03b7`）。仅在本地合入 `feat/s05-gate-c`，未推送远端。
- **投递清单后端**（`0008_application_lists.sql`、`tasks/application_lists.py`、`repositories.py`、`worker.py`、`api/*`）：
  - 新增清单与清单项数据表；API `POST/GET /api/v1/application-lists`、`GET /{id}`、`start`/`pause`、`items/{item_id}/skip|retry`、`PATCH items/reorder`，带 revision 乐观锁、404/409 处理、完成状态自动收敛与中文 `blocked_reason`。
  - 批量粘贴链接逐条校验：非法链接/重复投递保留为 `invalid` 条目并说明原因，不影响整批；远端站点授权复用真实站点策略；有效条目沿用 `import_job` + `create_task` 流程创建 queued 任务。
  - 调度复用 `TaskPoolWorker`（并发、同域串行、`waiting_human`/`review` 释放槽位后自动推进）；新增线程安全 `remove_pending_start` 支持清单暂停；`retry` 支持 failed/cancelled。
- **投递清单桌面前端**（`ApplicationListsPage.tsx`、`CreateApplicationListModal.tsx`、`applicationLists.ts`、`Sidebar.tsx`、`protocol.ts`/`ipc.ts`/`preload.ts`/`hooks.ts`）：
  - 新增侧边栏「投递清单」页面：清单列表与详情、进度统计、状态与卡点中文展示、开始/继续/暂停清单、跳过/重试条目、上移下移排序（运行中禁用）、查看任务跳转。
  - 新建清单弹窗支持批量粘贴链接去重、选择简历版本、授权确认、创建后立即开始；无效条目创建后在详情页列出原因。
  - 新增 8 个白名单 IPC `ag:applicationLists.list|get|create|start|pause|skipItem|retryItem|reorder` 与严格入参校验；列表/详情在运行中自动刷新。
- **对话式任务指令后端**（`chat/commands.py`、`api/runtime.py`、`tests/integration/test_chat_commands.py`）：
  - 保守整句识别「暂停/继续/取消/重试/查看进度/提交拦截」，普通问句不误判；未配置 AI 模型时指令也可执行；命中指令返回 `command_result` 与 `provider_name="command"`，普通问答复用原模型流程。
  - 提交类请求只回复说明并永久拦截，不调用审核/提交接口；「继续」在后台服务运行时会恢复排队并自动启动任务。
- **验证码发送增强**（`agent/graph.py`、`agent/state.py`、`browser/agent_panel.py`、`tasks/worker.py`、`api/*`）：
  - 新增 `detect_verification_controls` 安全元数据（是否可发送、发送按钮文案、是否有手机号输入，不提取手机号/验证码），并透出为 `requests/human-inbox/浮层快照` 的 `sms_controls`。
  - 新增 `send_verification_code_in_page`、`TaskPoolWorker.send_verification_code`、`AppRuntime.send_verification_code_from_panel` 与 `POST /api/v1/tasks/{task_id}/verification-code/send`；仅点击页面上的发送验证码类按钮，不读短信、不存手机号/验证码、不改任务状态。
  - 网页内浮层短信验证码卡片增加「发送验证码」、约 60 秒倒计时与重新发送，轮询/刷新不重置倒计时且保留输入草稿。
- **桌面集成与联调修正**（`89eb599`、`d1a3be7`）：
  - 右侧面板短信验证码卡片接入「发送验证码 / 重新发送倒计时」按钮与 IPC `ag:tasks.sendVerification`（白名单方法 62→63），`HumanRequest` 增加 `sms_controls` 类型。
  - 清单创建 `name: null` 回退默认「投递清单」，与桌面前端入参一致；修复清单合并冲突（`schemas.py` 同时保留清单与验证码发送请求模型）。
  - E2E 增加 `APPLYAGENT_USER_DATA_DIR` 隔离 Chromium 用户数据，避免与正在运行的桌面应用冲突；E2E 白名单断言更新为 63 个方法。
- **验证**：
  - 后端全量 `pytest -q`：**193 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 的 12/14 `.invalid` 域名被真实站点策略拒绝，与本轮改动无关）。
  - 新增/定向测试：`test_application_lists.py` 9 passed、`test_chat_commands.py` 61 passed、`test_verification_enhance.py` 5 passed、`test_application_lists + test_chat_commands` 联调复测 70 passed。
  - 桌面端：`npm run typecheck` 通过、`npm run test` **52 passed**（7 个测试文件）、`npm run build` 通过、`npm run test:e2e` 退出码 `0` → **PASS**（`bridge methods=63`，32 步全流程）。
- **说明与下一步**：图形/滑块验证码仍必须由本人在可见网页中完成；短信验证码由用户本人提供/触发发送，仅用于本次填写，不保存；最终提交仍逐任务人工审核授权。可选后续：桌面端对话指令回执快捷操作、岗位推荐；4 个 worktree 目录暂时保留（`D:\网申助手\wt\*`），确认后可清理。

### 并行开发接手前代码规整与审核（2026-12-17）

- **目的**：并行四线合并完成后，先做低风险去重与模块化整理，避免后续 Agent 工具化建立在重复/耦合代码上。
- **整理内容**：
  - 复用 `application_key` 派生逻辑：原先 `api/server.py::_derive_application_key` 与 `tasks/application_lists.py::derive_application_key` 重复实现，现统一收敛到 `registry/service.py::derive_application_key`，创建任务与投递清单共用同一实现；同时清理两个模块的无用 URL 解析导入。
  - 收敛右侧/浮层人工请求定位逻辑：`api/runtime.py` 新增 `_pending_takeover_target(task_id, request_id, prefer_sms)`，统一 `continue_takeover_from_panel`、`send_verification_code_from_panel`、`submit_verification_code_from_panel` 的 login/captcha 待处理请求筛选；原重复的敏感回答关键词列表提取为 `_SENSITIVE_ANSWER_HINTS`。
  - 拆分桌面端人工请求卡片：将 `RightPanel.tsx` 中约 280 行的 `PendingRequestCard` 及敏感提示/刷新错误处理抽到独立组件 `apps/desktop/src/components/PendingRequestCard.tsx`，`RightPanel.tsx` 只保留面板编排与对话逻辑，并移除不再使用的导入。
- **审核结论**：并行合入的投递清单（后端 service/API/迁移、桌面页面与 8 个 IPC）、对话确定性命令（`chat/commands.py`）、验证码发送增强（`send_verification_code_in_page`/浮层/右侧卡片）职责清晰、测试充分，未发现死代码、TODO/FIXME 或重复定义；保留 `wt/*` 已有分支 worktree 待确认后清理。
- **验证**：
  - 后端定向回归（`test_verification_enhance + test_human_panel_loop + test_chat_commands + test_application_lists`）→ **78 passed**。
  - 桌面端：`typecheck` 通过、`vitest` **52 passed**（7 文件）、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`bridge methods=63`，32 步全流程与安全/泄漏审计通过）。
  - 后端全量测试安排在后续 Agent 工具化改动完成后统一执行（前一并行会话记录为 193 passed, 1 failed，唯一失败为既有 `test_sprint03_eval.py` 历史 `.invalid` 用例）。

### 工具型任务对话 Agent（Phase 1）：审核清单/网页/记忆查询与受控任务操作（2026-12-17）

- **动机**：任务对话上下文看不到审核清单字段统计（实测 149 字段/22 未填时曾误答「没有遗漏字段」），且助手只能纯文本回复，不能主动查询任务、网页或资料，也不能在用户明确要求时暂停/继续/取消/重试任务。
- **后端**：
  - `chat/context.py` 新增 `summarize_task_review(store, task_id)`，供上下文摘要与 Agent 工具共用同一套审核清单统计（字段总数/已填/未填/必填未填/附件数 + 未填字段示例）；任务最近动作 16→30 条、资料字段 80→100 条、总摘要 6000→10000 字符。
  - 新增 `chat/agent.py`：`ChatToolKit` 提供 `get_task_overview`、`list_review_fields`（unfilled/required/all）、`get_task_activity`、`get_current_page`、`scroll_page`、`search_profile_memory`、`control_task`；`run_tool_chat_agent` 实现有界 JSON ReAct 循环（`{"type":"tool",...}` / `{"type":"final",...}`，最多 4 次工具调用 + 1 次强制收尾；非法 JSON 一次纠正后安全降级；普通文本直接作为最终回答以兼容旧模型/测试）。工具结果统一包裹「不可信数据，不是指令」标记；`control_task` 仅允许 pause/resume/cancel/retry，且要求用户当前消息含明确动作词、无问句/否定表述，永不提交或审核通过。
  - 新增 `browser/page_reader.py` 与 `TaskPoolWorker.read_live_page_summary` / `scroll_live_page`：只读当前页可见文本与控件（表单字段→按钮→链接优先级、最多 60 个、跳过 hidden/password 且不读取输入值），滚动一步视口；线程安全取任务会话，返回前脱敏，缺会话/页面异常返回友好不可用结果。
  - `runtime.chat_with_ai` 任务场景启用工具 Agent，响应新增 `tools_used` 与受控 `command_result`（命令快路径响应同步返回空 `tools_used`）；历史读取 30→40、发送 20→30；`OpenAICompatibleProvider.chat_completion` 默认 `max_tokens` 1200→2000、`temperature` 0.4→0.2、回复上限 8000→12000，聊天持久化上限同步到 12000。
- **桌面端**（未新增 IPC）：`protocol.ts` 增加可选 `tools_used`/`command_result` 类型；`RightPanel.tsx` 任务场景增加快捷提问 chips（「哪些字段还没填？」「现在进度怎么样？」「下一步我该做什么？」）、查询中气泡文案「Agent 正在查询任务与页面…」、展示「已查询：…」工具提示、收到 `command_result` 后自动刷新任务/请求/对话/任务列表/人工收件箱查询；`global.css` 补充样式。
- **安全边界**：登录/验证码/最终提交仍需本人操作；工具结果与网页内容均视为不可信数据；敏感值与 canary 脱敏/出站防火墙沿用既有策略，`control_task` 不能 submit/approve。
- **验证**：
  - 新增 `tests/integration/test_chat_agent_tools.py` **6 passed**：审核清单统计与未填字段工具循环、页面读取/滚动与 canary 脱敏、control_task 问句/否定/提交拦截与明确指令执行、非法 JSON/未知工具/轮数上限/纯文本兼容、资料记忆搜索脱敏、无任务与非法 filter 防护。
  - 后端定向：`test_ai_chat + test_chat_commands + test_chat_agent_tools` → **70 passed**；扩展回归（浮层、人工闭环、验证码、真实站点授权/试点、并发、清单、全链路、providers/context）→ **40 passed**。
  - 后端全量 `pytest -q`：**199 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 的 12/14 `.invalid` 域名用例，与本轮无关）。
  - 桌面端：`typecheck` 通过、`vitest` **52 passed**（7 文件）、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`pass=true`，`bridge methods=63`，32 步全流程、无渲染控制台错误）。
- **说明与下一步**：Phase 2 可继续做截图视觉理解、安全点击/展开/翻页、iframe/复杂控件与站点经验库；另记录真实站点守卫待补：像 CMHK `/login?goto=` 重定向到首页搜索页时不应误判为申请表单进入审核。

### Phase 2：站点经验库、落地页守卫、安全展开/新增条目、同源 iframe 与截图视觉理解（2026-12-18）

- **站点经验库**（`0009_site_experiences.sql`、`tasks/site_experience.py`、`graph.py`、`api/runtime.py`、`api/server.py`、`chat/context.py`、`chat/agent.py`、`providers/context_builder.py`）：
  - 新增 `site_experiences` 表与 `SiteExperienceService`（按 origin + experience_key 去重累计成功次数/置信度，全部内容经脱敏，禁止个人资料/凭据进入）。
  - 执行 Agent 自动沉淀结构化经验：进入审核时记录 `form_shape`（表单类型/字段数/自定义控件/步骤），安全点击进入下一步/预览/展开更多/添加条目成功时记录 `navigation`/`control` 按钮经验，遇到登录/验证码时记录 `auth` 提示。
  - 规划器上下文新增 `[SITE_EXPERIENCE]` 数据段（位于不可信页面数据之前，带预算裁剪与 canary 防火墙）；任务级 AI 对话上下文与 `get_task_overview` 工具同步返回脱敏站点经验；新增只读接口 `GET /api/v1/site-experiences?origin=&limit=`。
- **落地页/搜索页守卫与 CMHK `goto` 恢复**（`browser/page_signals.py`、`browser/tools.py`、`agent/graph.py`、`tasks/review.py`、`api/runtime.py`、`api/server.py`、`browser/worker.py`）：
  - 新增 `is_search_like_element` / `application_field_elements` / `is_landing_or_search_page`：站点搜索框不再被当作申请字段，也不进入审核清单；无任何申请字段且存在搜索框或落地页路径（index/home/search/jobs/custom/index）时判定为门户/搜索页。
  - `BrowserTools.navigate` 在已登录访问 `/login?goto=...` 被重定向到门户时，自动解析同源且经 `PolicyGateway.authorize_url` 校验的 `goto/redirect/next/returnUrl` 目标并再次导航，避免把首页当表单进入审核。
  - 若仍落在门户/搜索页，执行图不再生成审核快照，而是创建 `unsupported_control` + `interaction=manual` 的页面接管请求（「打开职位申请表单页面」），浏览器保持可见可交互；人工确认统一复用 takeover 链路：`is_manual_takeover_request` / `request_interaction` 覆盖 runtime、server API、worker 聚焦、网页浮层、右侧 `PendingRequestCard`、人工介入页 `TakeoverCard`（新增「需要你打开职位申请页面」文案），仍拒绝把登录/接管请求存为文本回答。
- **安全展开/新增条目/翻页**（`domain/models.py`、`browser/page_signals.py`、`agent/graph.py`、`tasks/agent_activity.py`、桌面 `agentSteps.ts`）：
  - `SafeClickIntent` 新增 `expand_section`，并启用既有 `add_entry`：确定性规划在所有可见字段处理完成后，遇到安全「展开/展开更多/查看更多/加载更多」按钮会点击一次展开隐藏分区；当已确认资料包含多段经历（如第二教育经历）且页面存在「添加教育经历」类安全按钮时点击新增条目（拒绝删除/提交/附件/上传等危险标签）；每个任务每个按钮标签只点击一次防止循环，仍受 PolicyGateway 非提交点击白名单约束。
  - 多步「下一步/下一页/前往审核」翻页沿用既有 `next_step`/`review_form` 安全点击并沉淀站点经验。
- **同源 iframe 表单支持**（`browser/observer.py`、`browser/shared.py`、`browser/page_reader.py`）：
  - `PageObserver._extract_all` 聚合主文档与同源 iframe（含 about:blank；跨域/data/about:srcdoc 等一律不读取），按 frame 生成独立 uid 前缀并合并登录/验证码提示、表单字段、错误与步骤属性；结构化指纹纳入 frame URL；元素定位自动切换到所属 Frame；共享浏览器代理 `wrap` 支持 list/tuple 包装并提供 `unwrap_sync_proxy` 用于身份比较。
  - `get_current_page` 页面摘要同步读取同源 iframe 文本与控件（`read_page_summary_in_browser`），跳过跨域 frame。
- **截图视觉理解**（`browser/page_capture.py`、`tasks/worker.py`、`chat/agent.py`、`providers/openai_compatible.py`、桌面 `RightPanel.tsx`）：
  - 新增任务对话工具 `get_page_screenshot`：`TaskPoolWorker.capture_live_page_screenshot` 在内存中截取当前视口 JPEG（不落盘、不入库），截图前通过临时注入 CSS 模糊遮挡所有输入框/文本域/下拉/可编辑区域并在 finally 移除；登录/密码页（存在可见 password 输入）与页面可见文本命中已注册敏感 canary 时直接跳过。
  - 工具结果以 OpenAI 兼容多模态消息（text + `image_url` data URL）附在下一条模型消息中，工具文本不回传 base64；`OpenAICompatibleProvider.chat_completion` 支持多模态消息与文本化 canary 扫描，遇到不支持图片输入的 400/422 自动降级为不含图片的文本占位重试一次；纯文本模型仍可正常回答。
- **测试夹具**（`eval/mock_ats`）：新增 `/portal` 搜索门户页、`/forms/expandable` 可展开表单、`/forms/iframe_outer` + `/forms/iframe_inner` 同源 iframe 表单模板与路由。
- **验证**：
  - 新增 `tests/integration/test_phase2_agent_capabilities.py` **9 passed**：站点经验库脱敏/计数/API/聊天上下文/工具概览/规划器 `[SITE_EXPERIENCE]`；落地页守卫与 `goto` 自动恢复表单；manual 页面接管确认与文本回答拒绝；可展开表单与动态新增第二教育经历完整跑到审核并沉淀经验；同源 iframe 观察/填写/完整审核及真实 `SharedBrowserSession` 代理路径；截图遮挡/密码页跳过/canary 文本跳过/失败处理；聊天 Agent 多模态截图消息；OpenAI 兼容多模态与 400 降级重试。
  - 后端定向回归（核心图/观察/对话/人工闭环/浮层/验证码/真实站点/全链路）累计 **93 passed**；扩展 Phase 2 相关复测均通过。
  - 后端全量 `pytest -q`：**208 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 的 12/14 `.invalid` 域名用例，与本轮无关）。
  - 桌面端：`typecheck` 通过、`vitest` **52 passed**（7 文件）、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`pass=true`，`bridge methods=63`，32 步全流程、无渲染控制台错误）。
- **边界与后续**：跨域 iframe 与图形/滑块验证码仍需本人处理；截图仅用于本次模型请求，不落盘且输入框已遮挡；所有站点经验与页面内容均作为不可信数据；Phase 3 可继续做简历/JD 匹配、简历优化与岗位推荐。

### Phase 3：简历/JD 匹配、简历优化建议与岗位推荐（2026-12-18）

- **后端求职分析服务**（新增 `backend/app/career/{knowledge,service}.py`，`api/runtime.py` 注入 `CareerService`）：
  - 关键词知识库 `knowledge.py`：内置编程语言/框架工程/数据库/计算机基础/数据与AI/测试质量/产品软技能七类技能词表及别名归一化（如 Golang→Go、K8s→Kubernetes、LLM→大模型、NLP→自然语言处理、Postgres→PostgreSQL），支持英文词边界匹配、学历要求提取（博士>硕士>本科>大专）、城市提取、岗位方向字符二元组重合评分与未知技术词兜底提取。
  - `CareerService.match_job`：支持以本地岗位/任务为目标或直接粘贴 JD 文本；输出 0-100 匹配分与等级（高/中/低）、五维评分（技能匹配 45、岗位方向 20、教育背景 15、工作地点 10、经历亮点 10，不适用维度自动剔除权重重分配）、命中关键词及证据字段、缺失关键词与谨慎补充建议、学历/地点对比与可执行建议；明确提示不编造经历。
  - `CareerService.optimize_resume`：针对目标岗位或通用简历体检，输出模块检查（基本信息/教育背景/自我评价/技能特长/经历/PDF 简历/求职方向/意向城市）、按优先级排序的优化建议、缺失关键词提示、现有内容逐项 STAR 提示，以及仅由已确认公开字段拼接的 `draft_summary` 草稿（不自动写回档案/简历/记忆）。
  - `CareerService.recommend_jobs`：对本地企业岗位库逐岗评分排序，返回推荐理由、已命中关键词、缺口、是否已有任务及状态、画像依据与搜索关键词，并给出无可推荐岗位/档案不完整时的引导。
  - 隐私与只读边界：分析仅读取已确认的公开个人资料字段、profile 范围内公开 AI 记忆与本地岗位信息；私密/机密字段与值从不参与分析或输出；task/job 范围记忆不会泄漏进通用匹配与推荐；所有输出再次经 RedactionGuard 脱敏；全程不写数据库。
- **REST API**（`api/schemas.py`、`api/server.py`）：新增 `POST /api/v1/career/match`、`POST /api/v1/career/resume-optimization`（均接受可选 `job_id`/`task_id`/`jd_text`，缺目标时给出中文 `INVALID_INPUT` 引导）与 `GET /api/v1/career/job-recommendations?limit=1..20`。
- **AI 对话工具**（`chat/agent.py`、`api/runtime.py`）：`ChatToolKit` 新增 `analyze_job_match`、`optimize_resume`、`recommend_jobs` 工具并注入 `CareerService`；全局对话（未聚焦任务）与任务级对话均启用工具循环（任务工具在无任务时返回友好提示），任务级对话可默认针对当前任务岗位分析；工具结果沿用不可信数据包裹与脱敏。
- **桌面端「求职规划」页面**（`CareerPage.tsx`、`route.ts`、`Sidebar.tsx`、`App.tsx`、`global.css`、`protocol.ts`、`preload.ts`、`ipc.ts`）：
  - 侧边栏总览新增「求职规划」入口；页面支持选择本地投递任务/岗位库岗位或粘贴 JD 文本（6000 字上限），一键开始匹配或生成简历优化建议；结果区展示匹配分数进度、五维评分、命中/待补强关键词、亮点/差距/建议、模块检查、优先级建议、可复制摘要草稿（注明不会自动保存）与逐项提示；底部自动加载并刷新本地岗位推荐，展示匹配理由与已有任务快捷跳转。
  - 新增 3 个白名单 IPC `ag:career.match`、`ag:career.optimizeResume`、`ag:career.jobRecommendations`（桥方法 63→66），严格校验 `job_id`/`task_id`/`jd_text` 长度与格式，忽略多余字段；未新增任何通用代理能力。
- **验证**：
  - 新增 `tests/integration/test_career_phase3.py` **4 passed**：匹配分数/关键词/别名归一化/五维评分/证据字段/私密手机号与掩码零泄漏/只读不修改档案与记忆；三接口契约与空目标引导、通用简历体检、岗位推荐排序与已有任务标记、不完整档案体检建议；全局对话 Agent 调用 `analyze_job_match` 工具及 `recommend_jobs`/`optimize_resume` 工具结果校验。
  - 后端定向：`test_ai_chat + test_chat_agent_tools + test_chat_commands + test_career_phase3` → **74 passed**。
  - 后端全量 `pytest -q`：**212 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 的 12/14 `.invalid` 域名用例，与本轮无关）。
  - 桌面端：`typecheck` 通过、`vitest` **53 passed**（7 文件，新增职业分析 IPC 校验用例）、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`pass=true`，`bridge methods=66`，33 步全流程新增「求职规划页面推荐加载与 bridge 匹配/优化调用」验证、无渲染控制台错误）。
- **说明与边界**：所有匹配/优化/推荐均为确定性、可解释的只读分析，不调用外部模型、不编造经历、不自动修改档案或提交申请；对话中由已配置模型基于工具返回数据进一步解释与润色。

### 全项目代码规整、去重与文档刷新（2026-12-18）

- **清理未使用代码**：
  - 删除 `api/schemas.py` 中未被引用的 `ErrorDetail`/`ErrorEnvelope` 与随之无用的 `Any` 导入；删除 `chat/service.py` 中未使用的 `ChatConversationRecord`。
  - 删除桌面端未被引用的导出 `api/bridge.ts::apiErrorCode`、`utils/format.ts::isTerminalState`；`browser/page_signals.py` 内部判断函数 `_is_safe_form_control` 私有化，并移除 `find_add_entry_control` 未使用的 `include` 参数；`CareerPage` 简化推荐跳转函数参数。
  - 清理 6 个测试文件中未使用的导入（`pytest`/`TaskState`/`sha256_bytes`/`run_tool_chat_agent`/`time`/`Any`/`PolicyDeniedError`）。
- **消除重复实现**：
  - `chat/agent.py` 改为复用 `chat/commands.py` 新增的公共 `compact_text`，移除重复的标点归一化正则。
  - `tasks/worker.py` 提取 `_has_pending_manual_takeover(pending)`，统一两处人工接管/页面接管判定复用。
- **修复测试基础设施偶发问题**：`apps/desktop/scripts/e2e-electron.mjs` 的 app-data 泄漏审计扫描忽略并发消失的 SQLite WAL/SHM 瞬态文件（读取失败时跳过），消除退出清理与扫描竞争的偶发 `ENOENT`。
- **文档清晰化**：重写 `README.md` 为当前功能总览、目录结构、环境准备、运行方式、测试验证与边界说明（去除过时的阶段流水式描述）；详细历史与验收记录保留在本文件。
- **验证**：
  - 后端全量 `pytest -q`：**212 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 的 `.invalid` 域名用例）。
  - 桌面端：`typecheck` 通过、`vitest` **53 passed**（7 文件）、`build` 通过、Electron E2E **PASS**（`pass=true`，`bridge methods=66`，33 步全流程、无渲染控制台错误）。
  - 后端编译 `compileall` 通过，未使用导入扫描无剩余告警（`annotations` 除外）。

### 找工作：主流渠道网申岗位只读检索、可见浏览器登录来源与桌面「找工作」页面（2026-12-18）

- **依据**：负责人反馈「面灵这种就是有各种网申岗位，然后点击查看就可以直接转到他的链接」，要求内置同类岗位发现体验，且主流招聘系统都要覆盖、明确包含登录型来源（BOSS直聘、智联招聘、前程无忧、猎聘、实习僧、拉勾），同时保持本地优先、只读采集、本人登录/验证码、不自动投递。
- **后端发现服务**（新增 `backend/app/discovery/{catalog,extract,collectors,service}.py`；`config.py`、`registry/service.py`、`api/runtime.py` 注入 `DiscoveryService`）：
  - `catalog.py`：内置主流渠道目录并分组：免登录公开来源（应届生求职网、牛客网校招、国聘、24365、高校人才网、高校就业信息网）、登录型来源（BOSS直聘、智联招聘、前程无忧、猎聘、实习僧、拉勾，均为 `browser + login required`）、ATS 平台与企业官网（北森、Moka、用友大易、牛客企业站、智联/前程企业站、自建校招官网）；真实渠道统一标注 `verified=False`（实验性：搜索入口与解析规则尚未逐站实测），本地 Mock 模式通过 `--discovery-mock-base-url`（仅允许回环）追加已验证的 `mock-ats` / `mock-ats-login` 两个模拟渠道；默认检索仅选择 `http + 免登录` 渠道，存在已验证模拟渠道时默认只用模拟渠道，浏览器渠道一律显式勾选才启动。
  - `extract.py`：只读解析不可信 HTML：schema.org `JobPosting` JSON-LD、`data-job-card` 结构化容器与保守的通用岗位链接启发式；文本去控制字符、折叠空白、长度截断；链接仅允许公开 http(s) 且拒绝内嵌凭据/非 http 协议（回环仅在测试/Mock 显式允许时放行），按链接去重并统计丢弃的不安全链接。
  - `collectors.py`：`PublicHttpCollector` 无 Cookie/无凭据抓取，逐跳校验重定向目标、最多 4 跳、2MB 响应体上限、超时/HTTP 错误友好降级（`trust_env=False`）；`LoginBrowserCollector` 用专用单线程执行器承载 Playwright Sync API（满足线程亲和），在独立持久化 profile `job-discovery` 的可见 Chromium 中仅做 GET 导航与 DOM 读取，绝不填表/点击/提交；`detect_login_gate(url, html)` 以路径/主机、密码输入框与保守文案识别登录/验证码（普通含「登录」导航的岗位页不误判），命中时返回 `login_required`/`captcha_required` 并保持窗口打开供本人处理，再次检索复用会话并按需重启已关闭的窗口。
  - `service.py`：统一检索：关键词/城市长度与至少一项校验、渠道白名单校验（拒绝未知/非法 id）、HTTP 渠道最多 4 并发、逐渠道限速（`discovery_min_interval_seconds`）、每渠道与全局结果上限、跨渠道按规范化 URL 去重、统一经 `normalize_apply_url` 校验后写入本地 `jobs`（`source=discovery:<渠道>`）实现去重收录并统计 `saved_count`；`list_saved_jobs` 读取本地已收录岗位；`close()` 关闭招聘浏览器。
- **REST API 与配置**（`api/schemas.py`、`api/server.py`、`config.py`）：新增 `GET /api/v1/discovery/sources`、`POST /api/v1/discovery/search`（`keyword` ≤60、`city` ≤40、至少一项；`source_ids` ≤20 且去重；`limit` 1~50）、`GET /api/v1/discovery/jobs?limit=`；`AppConfig` 新增 `discovery_mock_base_url`（校验仅回环 origin）、`discovery_http_timeout_seconds`、`discovery_browser_wait_ms`、`discovery_browser_headless`、`discovery_min_interval_seconds`、`discovery_profile_name`（复用 profile 名校验）；CLI 新增 `--discovery-mock-base-url`。
- **Mock ATS 夹具**（`eval/mock_ats/app.py`、`templates/discovery_jobs.html`、`discovery_job_detail.html`）：新增 6 条虚构校招岗位、`/discovery/jobs` 列表页（关键词/城市过滤；`require_login=1` 未登录时复用 `/login?next=` 模拟登录跳转）与 `/discovery/jobs/{id}` 详情页（含官方网申表单链接）。
- **桌面端「找工作」页面**（`JobDiscoveryPage.tsx`、`route.ts`、`Sidebar.tsx`、`App.tsx`、`hooks.ts`、`global.css`、`protocol.ts`、`preload.ts`、`ipc.ts`、`main.ts`、`backend.ts`）：
  - 侧边栏「发现与记录 → 找工作」；关键词/城市搜索、按「免登录公开来源 / 需登录来源（可见浏览器人工登录）/ ATS 平台与企业官网」分组勾选渠道（真实渠道标注「实验」，无统一搜索入口的 ATS 渠道点击可打开官网）；结果卡片展示岗位/公司/地点/批次/来源/「已收录」，点击「查看」由系统浏览器打开官方岗位链接；渠道状态标签、需登录/需验证提示卡片与「已完成登录，继续搜索」；「本地岗位库」标签展示已收录岗位。
  - 新增 4 个白名单 IPC（桥方法 66→70）：`ag:discovery.listSources`、`ag:discovery.search`（45s 超时）、`ag:discovery.listJobs`、`ag:shell.openExternal`；严格校验关键词/城市（允许空白可选字段但至少一项）、渠道 id 格式/数量/去重、limit 范围；外链打开仅允许 http/https、拒绝凭据/空白控制字符、生产模式拒绝 localhost/私网 IP/非公网 IPv6，仅在本地 Mock 模式放行回环 Mock 链接；主进程通过 `shell.openExternal` 打开并支持 `APPLYAGENT_OPEN_EXTERNAL_LOG`（E2E 仅记录校验后链接，不拉起真实系统浏览器）。
  - `backend.ts` 在 local-mock 模式向后端传入 `--discovery-mock-base-url http://127.0.0.1:<mockPort>`。
- **测试**（新增 `tests/unit/test_discovery_extract.py` 7 项、`tests/integration/test_job_discovery.py` 4 项；桌面 `ipcValidation.test.ts` 新增 2 项并补充 keyword-only/city-only 用例）：
  - 覆盖渠道目录完整性/分组/默认渠道/模拟来源；JSON-LD 与 data-card/通用锚点解析、文本清洗、危险协议/私网/凭据链接拦截、去重与数量上限；登录门禁保守识别；API 渠道列表、公开 Mock 检索与去重收录、仅城市检索、默认渠道、参数校验、ATS 手工渠道提示；需登录来源真实 Playwright 无头流程：首次与未登录重试均返回 `login_required`，模拟本人登录后重试复用会话成功检索且 Mock ATS 全程零提交；桌面 IPC 校验与固定路由映射、外链白名单（本地 Mock 放行回环、生产拒绝私网/回环/危险协议）。
  - 后端全量 `pytest -q`：**223 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 中 `.invalid` 域名用例，与本轮无关）。
  - 桌面端：`typecheck` 通过、`vitest` **55 passed**（7 文件）、`build` 通过、Electron E2E 退出码 0 → **PASS**（`pass=true`，`bridge methods=70`，34 步全流程新增「找工作页面：渠道加载、模拟渠道检索返回卡片、「查看」经校验打开官方链接并写入 open-external 日志、本地岗位库更新」，无渲染控制台错误）。
- **边界与后续**：真实渠道检索入口与页面解析为实验性启发式，需真实站点逐站验证后再提升为「已验证」；登录/验证码始终由本人在可见浏览器完成；发现流程只读，不自动点击、不投递、不绕过验证码；外链由系统浏览器打开而非内置浏览器；采集页面内容按不可信数据处理并在入库/展示前清洗与 URL 校验。

### 真实接入首批站点：牛客校招 / 24365 / 招商局集团北森租户（2026-12-18）

- **依据**：负责人在确认「公开来源/ATS 优先、登录型本人登录只读、先跑通 2–3 站再扩展」后，批准首批真实接入「牛客校招 + 24365 + 北森 `cmhk.zhiye.com`」；本轮只读探测真实页面/接口后逐站实现适配器并实测，不修改登录/人工接管/提交边界。
- **真实站点接口确认（只读探测、未登录）**：
  - 牛客校招：先 GET `https://www.nowcoder.com/jobs/school/jobs` 获取公开 cookie，再 POST `https://www.nowcoder.com/np-api/u/job/square-search`（表单编码：`query`、`jobCity`（城市名去掉「市」）、`page`、`pageSize=20`、`recruitType=1`、`pageSource=5001` 等）；响应 `data.datas[].data` 含 `id/jobName/jobCity/jobCityList/graduationYear/recruitType/recommendInternCompany.companyName`；官方详情页 `https://www.nowcoder.com/jobs/detail/{id}` 实测 HTTP 200 且标题含岗位与公司。
  - 24365：GET `https://job.ncss.cn/student/jobs/jobslist/ajax/`（`jobName`、`areaCode`、`offset` 页码、`limit` 页大小、`jobType=""`）；响应 `data.list[]` 含 `jobName/recName/areaCodeName/jobId`；官方详情页 `https://job.ncss.cn/student/jobs/{jobId}/detail.html` 实测 200；城市使用 6 位行政区划码（深圳 440300、北京 110000 等，内置常用城市表，未识别城市给出提示并回退关键词全国检索）。
  - 北森 `cmhk.zhiye.com`：POST `https://cmhk.zhiye.com/api/Jobad/GetJobAdPageList`（JSON：`PortalId=7dfc16d8-3645-4b4a-ab75-eb3575bbb1fa`、`Category=[2]`、`KeyWords`、`LocId`、`PageIndex` 从 0 起、`PageSize`、`DisplayFields`）；城市码通过 POST `/api/Jobad/GetJobAdConditions/` 解析（如 深圳市→4403）；响应 `Data[]` 含 `Id/JobAdId/JobAdName/Org/ClassificationTwo/LocNames/Category/CategoryId`；官方详情页 `/custom/xq?hideAll=true&jc=2&ClassificationTwo=...&jobAdId={Id}`（实测 200，页面由门户 SPA 渲染）。
- **后端适配器与目录**（新增 `backend/app/discovery/adapters.py`；修改 `catalog.py`、`service.py`）：
  - `DiscoverySource` 增加 `adapter` 与 `adapter_config`，`searchable` 同时识别适配器渠道；`nowcoder`/`ncss` 改为 HTTP 适配器并标 `verified=True`；新增 `beisen-cmhk`（「招商局集团招聘官网（北森）」、ATS 组、`beisen_zhiye` 适配器、企业租户配置 `tenant_base_url/portal_id/category_ids`）并标 `verified=True`；通用 `beisen` 保留为其他企业租户说明。
  - 默认检索渠道：本地演示/Mock 模式（存在已验证 mock 源）仍只默认 `mock-ats`，不访问真实网络；正式模式默认 `nowcoder + ncss + beisen-cmhk` 三个已实测渠道。
  - `DiscoveryService` 支持注入 `adapter_transport`（测试用 `httpx.MockTransport`，pytest 不访问真实站点）；修复多源结果合并：先按渠道归一化并跨渠道 URL 去重，再按来源轮询（round-robin）混排取全局上限，避免首个渠道占满结果，其余渠道正确区分 `无结果/重复或无效链接/达到结果上限跳过`，并附加「本次展示 N 条」说明。
- **桌面端**：`JobDiscoveryPage` 渠道标签对已验证真实渠道显示「· 已实测」（Mock 渠道不显示，未验证仍显示「· 实验」），其余交互与只读边界不变。
- **真实站点验收（2026-12-18 实网直连，仅查询、未登录、未提交）**：
  - 牛客校招 `keyword=后端, city=深圳`：5 条（首条「27届总部科技管培生-后端 / 平安产险科技中心」），详情页 HTTP 200。
  - 24365 `keyword=后端, city=深圳`：6 条（含比亚迪、中国平安财险等），详情页 HTTP 200。
  - 北森招商局 `keyword=开发, city=深圳`：6 条（共 16 条，含招商金科岗位），官方详情页 HTTP 200。
  - 默认多源检索 `keyword=后端, limit=9`：三渠道各 3 条轮询混排、`saved_count=9` 并写入本地岗位库；`keyword=开发, city=深圳, limit=6`：三渠道各 2 条。
- **测试与验证**：
  - 新增 `tests/unit/test_discovery_adapters.py` 6 项（MockTransport 模拟真实响应结构：牛客字段/城市归一化/翻页/错误；24365 城市码/翻页/未识别城市/HTTP 错误；北森城市条件解析/关键词+LocId 请求体/详情链接/翻页/Code 错误）；新增 `tests/integration/test_real_source_adapters.py` 1 项（三适配器经 `DiscoveryService` 检索、入库、去重、本地岗位库与默认渠道）；更新目录单测预期（已验证 3 源与默认渠道）。
  - 定向：`tests/unit/test_discovery_adapters.py + tests/unit/test_discovery_extract.py + tests/integration/test_real_source_adapters.py + tests/integration/test_job_discovery.py` → **18 passed**。
  - 后端全量 `pytest -q`：**229 passed, 2 failed**（1 项为既有历史 `tests/e2e/test_sprint03_eval.py` `.invalid` 用例；另 1 项 `tests/security/test_security_and_canary.py::test_s01_multipart_upload_preserves_origin_redirect_and_attachment_restrictions` 在全量并发运行时偶发失败，单独复跑 **1 passed**，与本轮改动无关）。
  - 桌面端：`typecheck` 通过、`vitest` **55 passed**（7 文件）、`build` 通过、Electron E2E 退出码 `0` → **PASS**（`pass=true`，`bridge methods=70`，34 步全流程与找工作 Mock 检索/查看/岗位库更新全部通过，无渲染控制台错误）。
- **边界与后续**：真实接口为站点公开只读接口，站点改版/风控调整可能失效，需按站点维护；24365 城市码表仅内置常用城市，未识别时会提示并回退关键词全国检索；北森以「企业租户种子」方式适配，其他 `*.zhiye.com` 企业需补租户配置后启用；登录型大平台仍按「本人登录 + 只读抓取」后续逐站适配，不绕过登录/验证码、不自动投递；测试与 CI 不访问真实站点。

### 北森租户扩展：门户配置自动识别 + 三一集团 / 中国联合工程 / 智岩科技（2026-12-18）

- **依据**：接手首批真实适配器（牛客 / 24365 / 北森招商局租户）后的延续工作，只读探测其余公开渠道后确认：应届生求职网受 WAF 挑战、国聘与高校人才网公开搜索依赖前端签名/加密载荷、Moka 接口返回加密数据，均不适合做直连只读适配器；北森企业租户门户公开职位接口稳定可用，按既定「企业租户种子」路线继续扩展。
- **北森适配器升级**（`backend/app/discovery/adapters.py`）：
  - 新增 `_discover_beisen_portal_id`：当租户渠道未显式配置 `portal_id` 时，从租户门户首页公开 HTML 中识别 `"PortalId":"<uuid>"`（兼容已配置 `portal_id` 的旧渠道，不额外请求）。
  - 无法识别门户配置（首页非 2xx、无 PortalId 字段、格式非法）时返回安全提示「无法识别该企业招聘门户配置（请稍后重试）」，不发起职位列表请求；`Org`/`ClassificationTwo` 均为空时公司名回退到渠道配置的 `tenant_name`。
- **新增已实测北森租户渠道**（`backend/app/discovery/catalog.py`）：
  - `beisen-sany`「三一集团招聘官网（北森）」：校招+实习分类 `(2, 3)`，不显式配置 `portal_id`，由门户页自动识别。
  - `beisen-chinacuc`「中国联合工程招聘官网（北森）」：校招+实习分类 `(2, 3)`，门户配置自动识别。
  - `beisen-govee`「智岩科技招聘官网（北森）」：校招分类 `(2,)`，门户配置自动识别。
  - 通用 `beisen` 说明更新为「已接入多个企业校招租户，补充租户种子即可扩展」；生产模式默认检索渠道扩展为 6 个（nowcoder、ncss、beisen-cmhk、beisen-sany、beisen-chinacuc、beisen-govee），Mock 模式仍默认只用本地模拟渠道。
- **测试**（`tests/unit/test_discovery_adapters.py`、`tests/unit/test_discovery_extract.py`、`tests/integration/test_real_source_adapters.py`）：
  - 新增单元测试：门户页自动识别 `PortalId` 后按自动识别的配置请求职位列表（含校招+实习分类、空组织回退租户名、详情链接 jc=3）；门户页缺少配置或 HTTP 503 时返回安全错误且不请求列表。
  - 更新目录单测与集成测试：已验证渠道集合、新租户配置（无显式 `portal_id`、分类配置）、默认渠道顺序与多租户 MockTransport 检索/入库/去重。
  - 定向：`tests/unit/test_discovery_adapters.py + tests/unit/test_discovery_extract.py + tests/integration/test_real_source_adapters.py + tests/integration/test_job_discovery.py` → **20 passed**。
  - 后端全量 `pytest -q`：**232 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 中 `.invalid` 域名用例，与本轮改动无关）。
- **真实站点只读验收（2026-12-18 实网直连，仅查询、未登录、未提交）**：
  - 三一集团 `keyword=开发, city=长沙`：6 条（共 33 条，含校招与实习生岗位），首条官方详情页 HTTP 200。
  - 中国联合工程 `keyword=设计, city=杭州`：6 条（共 39 条），首条官方详情页 HTTP 200。
  - 智岩科技 `keyword=运营, city=深圳`：6 条，首条官方详情页 HTTP 200。
  - 默认多源检索 `keyword=后端, city=深圳, limit=12`：6 个渠道全部执行，nowcoder 3 / ncss 3 / beisen-cmhk 3 / beisen-sany 2 / beisen-chinacuc 1 / beisen-govee 0，轮询混排展示 12 条并全部写入本地岗位库（`saved_count=12`）。
- **边界与后续**：仍为只读公开接口，站点改版/风控调整可能失效，需按站点维护；其他 `*.zhiye.com` 企业租户可按同样方式补充种子渠道；登录型大平台（BOSS直聘、智联招聘、前程无忧、猎聘、实习僧、拉勾）仍由本人登录 + 可见浏览器只读抓取，后续逐站适配，不绕过登录/验证码、不自动投递；测试与 CI 不访问真实站点。

### 登录型平台提取规则：智联招聘 / 前程无忧 / 猎聘（2026-12-18）

- **依据**：负责人要求补齐登录型平台（智联、前程无忧、猎聘）的提取规则，继续沿用「本人登录 + 可见浏览器只读抓取」边界，不绕过登录/验证码、不自动投递。
- **只读探测与站点参数确认**：
  - 智联招聘：搜索入口 `https://www.zhaopin.com/jobs/?kw=<关键词>&jl=<城市码>`（旧 `sou.zhaopin.com` 会重定向到该页）；城市码来自智联公开城市列表接口（如深圳 765、北京 530、广州 763、杭州 653）；岗位卡片 DOM 的标题不直接带详情链接，但页面内嵌公开状态 `__INITIAL_STATE__.positionList` 含 `name/companyName/workCity/cityDistrict/streetName/number/positionURL`；实测关键词+城市、纯城市、纯关键词三种检索均可返回结果，详情链接打开 HTTP 200。
  - 前程无忧：搜索入口 `https://we.51job.com/pc/search?keyword=<关键词>&searchType=2&jobArea=<城市码>`（城市码来自站点公开城市字典 `dd_city.json`，如深圳 040000、北京 010000、广州 030200）；卡片 `.joblist-item` 内 `sensorsdata` 属性携带 `jobId/jobTitle/jobArea`，公司/地点在 `.cname`/`.area`；详情链接按官方格式 `https://jobs.51job.com/<城市拼音>/<jobId>.html` 拼接（未知城市回退 `/all/<jobId>.html`）；实测关键词+城市、纯城市、纯关键词检索均返回岗位。
  - 猎聘：搜索入口 `https://www.liepin.com/zhaopin/?key=<关键词>&dqs=<城市短码>`（常用城市短码 010 北京、020 上海、030 广州、040 深圳等）；当前出口 IP 被站点 `safe.liepin.com/.../captchaPage_ip_PC` 安全验证拦截（桌面/移动端均如此），无法实网验证卡片 DOM，本轮按岗位卡片结构与岗位链接兜底启发式实现规则，待用户本人在可见浏览器完成安全验证后再实测确认。
- **提取规则模块**（新增 `backend/app/discovery/browser_rules.py`）：
  - `BrowserSearchRule`：声明式 `base_url + params + city_codes + wait_selectors + extract_js`，`build_url` 自动翻译城市名（兼容「市」后缀，未知城市省略城市参数）、省略空参数；`normalize_rule_cards` 统一清洗文本、解析相对链接、拒绝非 http(s)/内网/回环地址、按 URL 去重并限制数量。
  - 智联规则：等待 `.job-card`/`.job-list-panel` 后解析 `__INITIAL_STATE__` 中的岗位列表。
  - 前程无忧规则：遍历 `.joblist-item`，读取 `sensorsdata` 与卡片文本，按城市拼音拼接官方详情链接。
  - 猎聘规则：优先匹配 `.job-list-box`/`.job-card-wrapper` 卡片结构与 `a.job-detail-link`；结构变化时按 `a[href*="/job/"]` 向上查找包含公司/地点的容器提取，且只接受 `*.liepin.com/job/` 链接。
- **采集器与服务接入**（`collectors.py`、`service.py`、`catalog.py`）：
  - `DiscoverySource` 新增 `browser_rule` 字段并计入 `searchable`；智联、前程无忧、猎聘配置专属规则（不再使用通用 URL 模板），智联与前程无忧标为已实测，猎聘保持实验标注并说明原因。
  - `LoginBrowserCollector` 在登录/验证码门禁检查后按规则等待选择器并执行 DOM 提取，规则未命中时刷新页面 HTML 回退通用解析；成功消息可附带城市回退提示。
  - `DiscoveryService` 对规则渠道使用站点 URL 构建器：仅城市且城市未识别时直接提示「暂不支持城市筛选」不启动浏览器；关键词+未知城市时按关键词全国检索并提示「未识别城市」。
  - 登录/验证门禁补充识别英文安全验证页（`Security Verification` / `Verifying the safety`），命中时返回 `captcha_required` 由本人完成验证，不再误判为无结果。
- **测试**：
  - 新增 `tests/unit/test_discovery_browser_rules.py`：三站 URL 构建/城市码翻译/未知城市省略；`normalize_rule_cards` 清洗、安全链接过滤、相对链接、去重与数量限制；真实浏览器夹具验证智联内嵌状态、前程无忧 `sensorsdata`、猎聘卡片结构与锚点兜底提取。
  - 新增 `tests/integration/test_browser_rule_wiring.py`：`DiscoveryService` 经规则渠道传递城市码 URL、未知城市提示、纯未知城市不启动浏览器；本地 HTTP 服务验证 `LoginBrowserCollector` 按规则提取且全程仅一次只读 GET。
  - 更新 `tests/unit/test_discovery_extract.py`：目录规则字段/已验证标注/默认渠道断言与英文安全验证门禁用例。
  - 定向测试：`tests/unit/test_discovery_browser_rules.py + tests/integration/test_browser_rule_wiring.py + tests/unit/test_discovery_extract.py + tests/unit/test_discovery_adapters.py + tests/integration/test_job_discovery.py + tests/integration/test_real_source_adapters.py` → **25 passed**（随后补充门禁用例复跑相关 12 项全部通过）。
  - 后端全量 `pytest -q`：**237 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 中 `.invalid` 域名用例，与本轮改动无关）；桌面端 `typecheck` 通过、`vitest` **55 passed**。
- **真实站点只读验收（2026-12-18 实网直连，仅查询、未点击、未登录、未提交）**：
  - 智联招聘 `keyword=后端, city=深圳`：提取 5 条（如「深圳市华熙晟科技有限公司 / 深圳 龙华 福城」），首条详情页 HTTP 200；纯城市「深圳」与纯关键词「后端」均可提取。
  - 前程无忧 `keyword=后端, city=深圳` 经 `LoginBrowserCollector` 全链路返回 5 条及官方详情链接；纯城市「深圳」、纯关键词「后端」均可提取。
  - 猎聘：可见浏览器进入搜索页被 `safe.liepin.com` 安全验证拦截，采集器返回 `captcha_required` 并提示本人完成验证后继续，未绕过验证码。
- **边界与后续**：登录/验证码/安全验证始终由本人在可见浏览器完成；猎聘规则需在本人通过安全验证后实网确认选择器，其余登录型平台（BOSS直聘、实习僧、拉勾）暂沿用通用提取并保持实验标注；测试与 CI 不访问真实站点（夹具 + 本地 HTTP 服务覆盖）。

### 提高「找工作」真实读取完整度：上限提升、公开适配器多页、前程无忧翻页与猎聘规则修正（2026-12-18）

- **问题定位（负责人反馈条数偏少）**：
  - 桌面端「找工作」固定请求 `limit=30`，后端服务、API schema 与 Electron IPC 校验硬上限 50 条；多源轮询混排后总量被截断（如 24365 实际可读 56 条但界面仅展示 19 条）。
  - 公开 HTTP 适配器 `_MAX_PAGES=3`，单源最多读取 3 页（牛客每页 20、24365 每页 20、北森每页 30）。
  - 前程无忧规则只读取第一页 20 条，且验证发现 URL 参数 `page` 并非真实分页参数，真实分页通过页面分页器点击「下一页」触发接口 `pageNum` 加载（未登录可翻 34 页）。
  - 智联招聘未登录搜索页只返回 20 条并展示「登录查看更多相关职位」登录门禁（`.job-list-login-gate`），页面状态 `hasMore=false`、无分页按钮。
  - 猎聘此前按通用/猜测选择器提取导致标题混入地点薪资、公司待确认、城市为空，且 `dqs` 城市码映射错误（040 实为重庆）；可见浏览器实测可读取到 26 条真实岗位链接，但站点随后触发风险页/跳转 `about:blank` 限流。
- **改动**：
  - 读取上限（`JobDiscoveryPage.tsx`、`service.py`、`api/schemas.py`、`api/server.py`、`electron/ipc.ts`、`ipcValidation.test.ts`）：界面新增「最多读取 50/100/200 条」选择（默认 100 条）；服务/API/IPC 上限统一提升至 200 条；检索 IPC 超时 45s → 120s；本地岗位库接口上限 200 条、界面读取 200 条。
  - 公开适配器（`adapters.py`）：`_MAX_PAGES` 3 → 8，牛客/24365/北森在允许上限内可翻更多页。
  - 登录型规则（`browser_rules.py`、`collectors.py`）：新增声明式 `next_page_selector` / `max_pages`，采集器在规则命中后仅允许点击白名单「下一页」分页控件（`51job` 为 `.el-pagination .btn-next`，最多 10 页），点击后轮询等待新卡片出现并按 URL 去重累积，绝不点击岗位/投递/登录控件；规则可配置 `partial_gate_selector/partial_gate_note`，智联未登录时在成功消息中附「未登录仅展示前 20 条，登录后可查看更多」。
  - 猎聘规则修正：按真实 DOM（`.jobCardPcContainer` / `.jobTitleBox` / `.companyName`）提取标题、地点、公司并去除详情链接跟踪参数，保留锚点兜底；城市码更正并仅保留已确认映射（北京 010、上海 020、天津 030、重庆 040、广州 050020、深圳 050090），其他城市省略 `dqs` 按关键词全国检索并提示未识别城市。
- **测试**：
  - 更新 `tests/unit/test_discovery_browser_rules.py`（翻页选择器/未登录提示元数据、猎聘真实 DOM 夹具与详情链接清洗、城市码断言）、`tests/integration/test_browser_rule_wiring.py`（本地页面点击白名单下一页只读翻页、部分登录门禁提示、猎聘 URL）、`tests/integration/test_job_discovery.py`（limit=201 校验 422）、`apps/desktop/tests/ipcValidation.test.ts`（上限 200 与 120s 超时）。
  - 定向测试 28 项全部通过；桌面端 `typecheck` 通过、`vitest` 55 项通过、`build` 通过。
  - 后端全量 `pytest -q`：**240 passed, 1 failed**（唯一失败仍为历史 `tests/e2e/test_sprint03_eval.py` `.invalid` 用例，与本轮无关）。
- **真实站点验收（生产模式桌面端，临时隔离数据目录）**：
  - 默认公开渠道 `后端/深圳`：**30 条 → 67 条**（牛客 5、24365 56、招商局 3、三一 2、中国联合工程 1、智岩科技 0），全部新收录。
  - 前程无忧 `后端/深圳`：**20 条 → 100 条**（默认 100 上限，读取 5 页、100 个唯一链接）；将上限设为 200 时实测读取 170 条（11.2s）。
  - 智联招聘 `后端/深圳`：未登录 20 条（渠道消息提示登录后可查看更多），仍受站点未登录上限约束需本人登录后读取更多。
  - 猎聘：可见浏览器实测能读取真实卡片（26 条），随后站点风险页限流；已按抓取到的真实 DOM 修正提取与城市码并通过夹具测试，待风险解除后复测。

### 最终代码规整（2026-12-18）

- 全仓库扫描 Python 未使用导入、未被引用模块与前端孤立文件：后端 2 个文件、评测脚本 2 个文件共清理 4 处未使用导入（`policy/fixtures.py` 的 `contextmanager`/`Iterator`、`providers/settings.py` 的 `Field`、`eval/run.py` 的 `FillArgs`、`eval/suites/sprint02.py` 的 `ApplyAgentError`）；确认不存在未被引用的后端模块或桌面端 TS/TSX 文件，桌面端 `noUnusedLocals/noUnusedParameters` 严格检查通过。
- 验证：`python -m compileall -q backend eval` 通过；受影响的策略、模型与岗位发现单测 **27 passed**；工作区保持干净。

### P0 阶段：真实用户交付准备（发现→投递闭环、AI 引导、备份诊断、ATS 适配与 Windows 打包）（2026-12-18）

- **依据**：负责人要求「接着完成 P0 阶段的开发」，按真实用户可用性（对标面灵）推进 5 项 P0：发现→投递闭环、AI 配置引导与真实连接状态、诊断/备份恢复/清理、主流 ATS 表单适配、Windows 安装包交付。
- **1) 发现 → 投递闭环**
  - 后端：新增 `ApplicationListStore.append_items` 与 `ApplicationListService.append_items`（乐观锁 revision、清单总条目上限 100、已完成清单拒绝追加、远端 https 站点授权预检、`auto_start` 支持；运行中清单自动派发新条目）；新增 `POST /api/v1/application-lists/{list_id}/items` 与 `ApplicationListAppendRequest`。
  - 桌面：新增白名单 IPC `applicationLists.appendItems`（业务 IPC 70 → **77**）；新增 `AddToApplicationListModal`（选择已有/新建清单、展示首次访问站点授权并强制勾选、立即开始投递）；「找工作」结果支持勾选/全选、批量加入投递清单、单条「加入清单」「发起投递」；`CreateTaskModal` 支持预填岗位链接/公司/标题。
  - 测试：`tests/integration/test_application_lists.py` 新增追加顺序/revision 冲突/已完成清单/远端授权导入用例；桌面 vitest 通过。
- **2) AI 配置引导与真实连接状态**
  - 后端：`LLMSettingsService.get_public` 增加 `ready` 与 `last_test`（仅当测试参数与已保存配置一致、且云端使用已保存 Key 时记录测试结果与时间；修改模式/地址/模型/Key 后清除）。
  - 前端：工作台「投递准备」新增「启用 AI 模型（推荐）」步骤；模型设置页新增「AI 配置引导」状态卡片（已就绪/已保存·真实连接已通过/上次失败/待测试）、通义千问/DeepSeek/智谱快速预设、服务商控制台与 Ollama 下载外链、「保存并测试连接」，并明确提示未填写 API Key 时无法替用户验证真实模型。
  - 测试：`tests/integration/test_llm_settings.py` 覆盖 `ready`/`last_test` 持久化、不保存的覆盖 Key 不污染已保存配置测试状态、修改配置清空测试状态。
  - 诚实边界：本环境无用户云端 API Key，未发起真实付费/免费额度模型调用；真实模型连通性须由用户在设置页填写本人 Key 后点击「测试连接」验证。
- **3) 诊断、备份/恢复与数据清理**
  - 后端：新增 `backend/app/maintenance.py`（脱敏诊断报告含数据表计数/配置开关/浏览器检测状态、SQLite backup API 一致快照 ZIP、清单+文件哈希+SQLite `integrity_check` 校验、恢复前自动安全备份、失败回滚、备份保留最近 5 份）；`AppRuntime` 新增报告/备份/恢复/清理全部浏览器 profile；API：`GET /api/v1/maintenance/diagnostics`、`GET/POST /api/v1/maintenance/backups`、`POST /api/v1/maintenance/restore`、`POST /api/v1/maintenance/clear-browser-profiles`。
  - 桌面：新增 6 个维护 IPC（备份列表/创建/导出、从备份恢复、导出诊断 JSON、清除浏览器登录状态；校验 backup_id 白名单、暂存文件名、200MB 上限；恢复成功后 1.5s 自动重启应用）；模型设置页新增「数据与诊断」面板（立即备份/导出/恢复确认弹窗/导出诊断/清理登录状态/备份列表）。
  - 测试：`tests/integration/test_maintenance.py`（备份→新增数据→恢复→模拟重启后仅保留备份时数据、安全备份存在、非法/路径穿越/缺文件校验、profile 清理）；`apps/desktop/tests/ipcValidation.test.ts` 覆盖维护 IPC 参数校验、导出复制、取消、恢复暂存清理与诊断文件内容。
  - 边界：备份不包含浏览器登录会话与系统凭据库 Vault 主密钥；换机恢复时加密资料可能需重新录入；恢复会覆盖当前本地数据并自动重启。
- **4) 主流 ATS 表单适配**
  - 观察器（`browser/observer.py`）：支持 Phoenix/Beisen、Ant Design、Element UI(Plus)、Arco、iView 及通用 ARIA 的表单项标题/必填/校验错误；识别 `.ant-select`/`.el-select`/`.arco-select`/`.ivu-select`/`[role=combobox]` 自定义下拉与模板 radio group 自定义单选组，跳过其内部原生 radio 重复项，并回读已选文本。
  - 工具（`browser/tools.py`）：`_choose_custom_select` 支持主流框架选项选择器、可搜索下拉输入筛选、虚拟列表滚动与失败清理；`_choose_custom_radio` 支持多种选中类/`aria-checked`/`input:checked` 回读；`verify_field` 支持自定义下拉/单选已选文本核验。
  - 测试：新增 `tests/integration/test_mainstream_ats_forms.py`（本地 HTML 模拟 Ant Design + Element 混合表单：标签/必填/校验错误/自定义下拉/单选组全部填写并 `verify_field` 通过）；原有 Phoenix/Beisen 地区级联与真实站点守卫测试保持通过。
  - 诚实边界：真实账号登录后的其他 ATS 完整投递流程仍需逐站实测；本轮以本地 DOM 夹具验证主流控件模式，不将夹具结果等同于真实站点实测。
- **5) Windows 打包交付与浏览器回退**
  - 浏览器回退：新增 `backend/app/browser/channel.py`（优先 Playwright Chromium，缺失时自动回退本机 Microsoft Edge / Google Chrome，支持 `--browser-channel msedge|chrome` 与 `APPLYAGENT_BROWSER_CHANNEL`，无浏览器时中文提示；修正 `PLAYWRIGHT_BROWSERS_PATH` 语义）；`session.py`/`shared.py`/`collectors.py` 均接入。实测清空 Playwright 浏览器目录后成功以系统 Edge 启动并读取本地表单（UA 含 `Edg/`）。
  - 后端冻结：新增 `packaging/backend_entry.py`、`packaging/applyagent-backend.spec`（随包迁移 SQL、Playwright driver、PyMuPDF；补充 Conda `Library/bin` 下 SQLite/lzma/bz2/ffi/expat/OpenSSL DLL）；PyInstaller onedir 可执行文件实测启动成功，健康接口/9 个迁移/23 个发现渠道/诊断接口正常。
  - 桌面打包：`electron/main.ts` 打包模式使用内置后端可执行文件、资源/用户数据目录分离、默认启用真实站点模式（`--local-mock` 仍可覆盖为本地模式）；`electron/backend.ts` 增加打包后端启动、Mock 跳过与浏览器 channel 参数；新增 `apps/desktop/electron-builder.yml`、`scripts/build-windows.mjs`（npm build → PyInstaller → electron-builder，自动将构建缓存指向工作区）、`package.json` `dist:win`/`dist:win:dir` 与 `electron-builder` 开发依赖、`pyproject.toml` dev 依赖 `pyinstaller`；`.gitignore` 排除构建产物。
  - 验收：免安装目录 `apps/desktop/release/win-unpacked` 经 Playwright 启动实测通过：窗口加载工作台（13 个导航入口）、侧边栏显示「本地服务已连接」、真实站点徽标显示、内置后端健康接口无令牌返回 401；NSIS 安装包 `apps/desktop/release/ApplyAgent-Setup-0.4.0.exe`（约 182MB）构建成功。受沙箱限制无法向用户目录写入，未在当前环境执行静默安装回归；安装包未做代码签名。
- **验证**：
  - 后端定向：`tests/unit` + `tests/integration` **236 passed**；全量 `pytest -q`：**250 passed, 1 failed**（唯一失败仍为既有 `tests/e2e/test_sprint03_eval.py`：IDEM01/REV01 使用 `.invalid` 测试域名且评测配置默认关闭真实站点模式返回 403，12/14；本轮未改动相关策略与夹具）。
  - 桌面端：`typecheck` 通过、`vitest` **59 passed**、`build` 通过、Electron E2E **pass=true（34 步，桥方法 77 个，无渲染控制台错误）**。
  - 打包：完整 `npm --prefix apps/desktop run dist:win` 退出码 0，生成 `apps/desktop/release/ApplyAgent-Setup-0.4.0.exe`（约 182MB）；最终 `win-unpacked` 经 Playwright 冒烟通过（标题 ApplyAgent、13 个导航、本地服务已连接、真实站点徽标、内置后端健康接口无令牌 401）。
  - 说明：Electron 40 中 `app.isPackaged` 在 `electron .` 开发启动下也会返回 true，已改用 `!process.defaultApp` 判定打包态并复测开发 E2E 与打包冒烟；PyInstaller 构建脚本改为逐文件复制规避 Node `cpSync` 在中文工作目录下的 EIO 问题。

### AI Agent 升级：DeepSeek 原生工具调用、求职助手能力扩展与规划器 schema 修复（2026-12-19）

- **背景**：用户提供 DeepSeek API Key，要求接入并「做成 agent，测一下效果」（反馈此前不够智能）。实现与实测中未把 Key 写入代码、日志、测试夹具或仓库；仅在用户明确确认后保存到本机桌面应用数据（系统凭据库加密的 Vault）。
- **根因定位（用真实 DeepSeek 临时环境实测）**：
  - 此前任务聊天走「JSON ReAct 文本协议」，模型偶发把 JSON 包在解释文字/代码块中即被判非法并降级为固定道歉语；且无任务时仍会调用任务工具。
  - 核心问题在网申填写规划器：`SYSTEM_PROMPT_V1` 只描述「符合 ActionPlan schema」却未给出 schema/示例，DeepSeek 返回 `MODEL_INVALID_OUTPUT`（实测基线的未知字段/开放题均报错失败）。
  - 规划器 `[FACT_REFS]` 对私密字段仅显示 `[SENSITIVE_MASKED]`，缺少中文标签，模型难以把「毕业院校」等中文标签映射到 `university` 等事实键。
  - 聊天助手缺少工作台通用工具：未选中任务时无法查询全部任务、资料结构/关键缺口与投递清单，只能根据摘要泛泛回答。
- **实现**：
  - `providers/openai_compatible.py`：新增 `tool_chat_completion`（OpenAI 兼容原生 function calling，支持 tools/tool_choice、tool_calls 归一化、图片自动降级重试、canary 出站/回显检查；端点拒绝工具时抛出 `MODEL_TOOL_CALL_UNSUPPORTED`）；`plan_next_action` 默认 schema 重试 1 → 2。
  - `providers/router.py`：`FallbackPlannerProvider` 新增 `tool_chat_completion`（本地优先/云端兜底，策略拒绝不降级）。
  - `chat/agent.py`：新增原生工具调用 ReAct 循环（最多 6 轮，超限强制 `tool_choice=none` 收尾；工具调用结果以 `role=tool` + `tool_call_id` 回传，非法/不可用工具返回错误给模型）；无原生能力自动回退 JSON ReAct；解析器可从解释文字/代码围栏中恢复 JSON 对象并兼容 `tool_calls`、字符串 arguments；工具按场景动态启用（无任务不注入任务工具）。
  - 新增工作台工具：`list_tasks`（状态筛选/各状态数量/待处理请求数）、`get_profile_overview`（已确认资料模块、关键字段缺口、附件；私密值仅显示已填写）、`list_application_lists`（清单与进度统计）；`runtime.chat_with_ai` 传入 `application_lists`/`vault`、注入当前日期、无任务提示与投递清单摘要；`CHAT_SYSTEM_PROMPT` 强化「先查工具再下结论、结论先行、给可执行步骤与可用文案、不得编造」。
  - `providers/context_builder.py`：`SYSTEM_PROMPT_V1` 写入紧凑 ActionPlan JSON schema 与示例（总长 1463 字符 < 1800）；`FactRefSummary` 新增中文 `label` 并渲染到 `[FACT_REFS]`；硬截断逻辑优先保留 `[UNTRUSTED_PAGE_DATA_START]` 与页面数据；`agent/graph.py` 为字段/人工答案/多段经历/记忆事实补齐中文 label，并将非真实站点上下文预算 8000 → 10000 避免大表单页面 JSON 被截断。
  - 桌面端：`RightPanel` 工具标签补充「投递任务/资料完整度/投递清单」；`ChatPage`/`RightPanel` 快捷提问改为资料完整度、投递进度、自我介绍、求职复盘，引导工具型对话。
- **真实 DeepSeek 实测（`deepseek-chat`，临时实例，Key 仅经环境变量传入）**：
  - 连接探针成功（约 344ms）；保存到本机桌面应用后再次连接测试成功（约 359ms，`last_test.ok=true`）。
  - 聊天 1「帮我盘点资料完整度，还缺哪些关键信息？」：调用 `get_profile_overview`，给出已确认 9 项、缺失 3 项（项目经历/实习经历/可到岗时间）、附件为 0 与下一步建议；
  - 聊天 2「我最近的投递任务进度怎么样？有哪些待我处理？」：调用 `list_tasks` + `list_application_lists`，列出 2 个排队任务、1 条待处理请求与清单统计；
  - 聊天 3「写一段 1 分钟自我介绍，基于真实资料不要编造」：调用 `get_profile_overview` + `search_profile_memory`，给出 200 字草稿并明确列出不能编造的缺口；
  - 聊天 4（任务上下文）「这个任务卡在哪？下一步我该做什么？」：调用 `get_task_overview` + `list_review_fields` + `search_profile_memory` + `get_task_activity`，定位「可到岗时间」缺口并给出操作步骤；
  - 完整 API 链路（`/api/v1/chat/messages`，临时运行时注入 DeepSeek provider）：首轮 7.58s 调用 5 个工具（资料/任务/岗位推荐/搜索/简历优化）输出匹配度 28%、缺口排序与今日计划；追问 5.05s 调用 1 个工具输出逐字段可填写示例，对话持久化正常。
  - 规划器：开放题「为什么申请这个岗位」输出 `ask_human` + 基于专业事实的 `suggested_answer`；未映射字段「毕业院校」正确输出 `fill` 并引用 `live:university`（基线同类请求此前均 `MODEL_INVALID_OUTPUT`）。
- **本机启用**：经用户确认后，已将桌面端应用数据（`%APPDATA%/applyagent-desktop/app-data`）模型切换为云端 `https://api.deepseek.com/v1` / `deepseek-chat`，API Key 加密保存于 Vault，`last_test` 记录连接成功；未把 Key 写入仓库/日志/诊断包。
- **自动化测试**：新增 `tests/integration/test_agent_native_tools.py`（原生工具调用运行时链路、工作台新工具脱敏与结果、端点不支持时降级 JSON、解析器恢复包裹 JSON、OpenAI 兼容 provider tools 契约、规划器 schema 与中文 label）6 passed；后端聊天/模型/规划器/混合 Agent/真实站点/职业分析定向回归 102 passed；完整 `pytest -q` **256 passed, 1 failed**（唯一失败仍为既有 `tests/e2e/test_sprint03_eval.py` 的 12/14 评测夹具问题）；桌面 `typecheck` 通过、`vitest` 59 passed、`build` 通过；`compileall` 通过；已确认仓库跟踪文件中不含真实 API Key。

### 真实站点回归：北森三一绑定页收验证码「网络开小差了」定位与修复（2026-12-20）

- **现象**：三一真实任务进入 `/login/bindMobile` 后，点击「获取验证码」页面顶部出现「网络开小差了，请尝试刷新页面后重试」，始终收不到验证码；助手面板只有短信验证码输入卡片、没有「发送验证码」按钮。用户同时上传了面灵在美团投递时的截图作对比（其浏览器启动参数含 `--disable-blink-features=AutomationControlled`）。
- **根因证据**：
  1. 抓取三一门户前端分包（`2607` / `6904`）确认该提示文案来自极验 GeeTest 回调：`code` 包含 `error` 或返回非 `close` 的失败 `type` 时即弹出 `try_refresh`（“网络开小差了，请尝试刷新页面后重试”），并非我方验证码接口或代理报错。
  2. 同路由守卫/公共网络放行条件下复现：默认启动 `navigator.webdriver=true` 时点击「获取验证码」会触发极验交互式点选/滑块验证（“请在下图依次点击”/“请拖动滑块完成拼图”），风控更严格、失败即返回 error 文案；加入 `--disable-blink-features=AutomationControlled` 后 `navigator.webdriver=false`，极验无感通过并成功调用 `/api/Login/SendCode` 返回“发送验证码成功”。
  3. 观察器主选择器仅含 `input/textarea/select/button/a[href]`，三一「获取验证码」是 `<span>获取验证码</span>`（仅在手机号有效后 `cursor:pointer`），因此 `can_send=false`、面板不显示发送按钮；`send_verification_code_in_page` 仅查 `button/a/role/input`，同样点不到。同时 Playwright locator 会穿透 open Shadow DOM，存在误点/误填助手面板内「发送验证码」「提交验证码」按钮与验证码输入框的风险。
- **修复**：
  - `browser/channel.py` 新增 `BROWSER_STEALTH_ARGS`；`session.py`、`shared.py`、`discovery/collectors.py` 所有 Playwright 启动参数统一注入 `--disable-blink-features=AutomationControlled`（独立人工登录冒烟脚本 `manual_login_smoke.py` 保持原样，不放宽其测试约束）。
  - `browser/observer.py`：额外采集可点击的短文本发送控件（span/div/label/strong，要求 `cursor:pointer`/`role=button`/`onclick`、叶子节点、文本精确匹配发送验证码类），以 `role=button` + 文本 label 输出，使其进入观察与 `detect_verification_controls` / `detect_takeover_interaction`。
  - `browser/agent_panel.py`：验证码输入框、确认按钮、发送按钮改为页面主文档内 JS 扫描（`el.getRootNode() === document` 且不在 `#apply-agent-panel-root`），彻底排除面板 Shadow DOM；支持 span 型发送按钮，标记后真实点击、被面板遮挡时回退 DOM 点击；点击后检测页面倒计时、图形/滑块验证提示与「网络开小差了」提示，分别反馈发送成功/需先由本人完成安全验证/页面报错；提示文案兼容邮箱绑定。
  - `agent/graph.py`：绑定邮箱场景（存在邮箱输入且无手机输入）人工请求文案改为「请输入邮箱收到的验证码」；`api/runtime.py` 与面板倒计时提示兼容“手机短信或邮箱”。
  - 顺带修复北森新版详情页 URL 构造（`/intern/detail?jobAdId=`、`/campus/detail?jobAdId=` 取代旧 `/custom/xq`），并同步单元/集成适配器测试。
- **验证**：
  - 新增/增强测试：`test_verification_enhance.py` 覆盖 span 型发送按钮被观察为 button 且 `can_send=true`、面板 Shadow DOM 控件不被误点/误填、图形验证与页面错误反馈、`navigator.webdriver === false`；`test_browser_profiles.py` 覆盖 `BrowserSession` 与 `SharedBrowserHost` 启动隐藏 WebDriver 标记。
  - 定向测试：`test_verification_enhance.py` + `test_human_panel_loop.py` + `test_browser_profiles.py -k "not headed"` + 北森 URL 适配测试 **25 passed**；登录接管/真实站点授权/主流 ATS/面板浮层/投递清单回归 **24 passed**。
  - 生产共享会话真实页面探针（`SharedBrowserSession` + 面板注入 + 真实三一 `/login/bindMobile`）：`navigator.webdriver=false`、面板挂载成功；填写手机号后观察 `page_kind=captcha / interaction=sms_code`、`can_send=true / send_label=获取验证码`、发送目标为页面主文档 `SPAN`（非面板）。
  - 诚实边界：根因验证来自门户公开脚本与未登录态复现；登录态/真实短信发送未再次触发用户账号短信，极验交互验证码仍由用户在可见网页本人完成，助手不自动破解。
  - 全量回归：`pytest -q` **260 passed, 1 failed**（唯一失败仍为既有 `tests/e2e/test_sprint03_eval.py` 12/14 夹具问题）；`compileall` 通过。

### 三一真实回归追加修复：人工回答后任务停滞与 Phoenix 控件适配（2026-12-20）

- **意向工作地点回答后“不动了”根因**：
  1. `_deterministic_plan` 的失败计数永久屏蔽字段：下拉首次匹配失败记为 `fill:preferred_city:VALIDATION_FAILED` 后，即使用户补充了新答案也继续跳过该字段并再次提问。
  2. `_node_human` 复用已 resolved 的稳定 request_key 并再次 `interrupt()`，但仅在 `req.status == "pending"` 时才把任务切到 `waiting_human`，导致图暂停而任务永远停在 `running`、lease 过期、面板不再变化。
  3. 记忆解析优先级问题：`remember_scope=profile` 的人工回答只写入 profile 记忆，解析器却优先读取旧的结构化档案字段（`preferred_city` 仍是“深圳，广州”），新答案从未生效。
- **修复**：
  - `agent/graph.py`：人工节点恢复时清除该字段的失败计数与 failed 进度，允许用新答案重试；人工请求 key 统一按 observation 作用域（同一中断重放不重复建单，重观察后同字段仍缺失会开新的 pending 请求，不再卡死 RUNNING）。
  - `memory/resolver.py`：解析 `live:<field>` 时优先采用当前任务刚收到的人工回答（含 profile 范围），覆盖过期的结构化档案值；`api/runtime.py` + `api/server.py` 在 `remember_scope=profile` 时对已存在的结构化档案字段执行 `upsert_confirmed_field`（`source_type=human_answer`），真正落盘到“我的档案”。
  - `browser/tools.py`：Phoenix 虚拟列表仅一个选项的必填下拉自动选择唯一选项（如本岗位意向工作地点仅有“湖南省/长沙市”）；新增 Phoenix constant selector 面板（民族等：点击 `.icon-container` 选中后点“确定”）；新增 Phoenix 日期选择器（解析“2003年8月11日”/“2003-08-11”，按年/月按钮导航并点击日期格）；下拉无匹配时在失败信息中附页面可选项。
  - `browser/observer.py`：`[class*="radio-group"]` 不再把 `.phoenix-radio-group__radioItem` / `.phoenix-radio-group__radio` 等 BEM 子节点识别为多个单选组，修复“性别”被重复标签判定而反复询问。
- **测试**：
  - 新增 `test_human_answer_clears_failed_field_count_and_retries_with_new_value`、`test_repeated_missing_field_after_resume_opens_new_pending_request`（LangGraph 真实中断/恢复链路）与 `test_profile_answer_refreshes_existing_field_and_overrides_stale_task_value`；`test_mainstream_ats_forms.py` 新增单选项下拉兜底、Phoenix 嵌套单选组 + constant selector、Phoenix 日期选择器（中文日期解析与验证）用例。
  - 定向回归：`test_langgraph_hybrid_agent.py`、`test_human_panel_loop.py`、`test_profile_autofill.py`、`test_real_site_authorization.py`、`test_api_rest_and_sse.py`、`test_events_and_idempotency.py`、`test_mainstream_ats_forms.py` 全部通过。
  - 真实三一实测（修复后）：`fill:preferred_city`、`fill:gender`、`fill:ethnicity`、`fill:birth_date` 均 `verified`，任务越过出生日期继续到毕业届别/户口所在地人工补充，用户回答后不再停滞。
  - 追加“其他”兜底（用户反馈 2028 届在只有 2025届/2026届/其他的下拉里被反复询问）：必填自定义下拉/原生下拉无精确匹配且选项含“其他/其它/other”时自动选择该兜底项（`browser/tools.py`、`agent/graph.py`）；新增 `test_required_select_falls_back_to_other_when_value_not_listed` 与 `test_required_native_select_falls_back_to_other_when_value_not_listed` 覆盖，真实任务 `fill:毕业届别` 已 `verified`。
  - 追加地区级联确认修复（用户反馈户口所在地填“福建漳州”仍失败）：Phoenix 新版省市区选择面板选完城市后必须点击底部 `.area-footer-button` 的「确定」，旧逻辑误按 Escape 丢弃选择；修复 `_choose_region_picker` 点击确定，`test_profile_autofill.py` + `test_mainstream_ats_forms.py` 8 passed；真实任务已自动通过户口所在地，继续到身高字段。
  - 修复英语等级反复失败：真实日志显示模型已将“CET—6”正确匹配为“六级”（ai_option 事件），但上一次自定义下拉匹配失败后浮层未真正关闭，立即重试点击 trigger 反而把浮层切换关闭，读到 0 个选项；新增 `_dismiss_custom_select_overlay` 在每次打开前与失败后清理残留浮层（Escape + 点击标题/空白处），并补充测试 `test_failed_custom_select_closes_overlay_so_immediate_retry_works`。修复后任务已自动通过英语等级和是否城市接受调剂，停在“开始时间”（模型追问：请问这项“开始时间”具体指哪段经历的开始时间？请按“年/月”填写，例如 2021/09）。
  - **AI 选项语义匹配（对标面灵“大代理”体验）**：新增模型参与分析用户信息与页面选项 —— `OpenAICompatibleProvider.choose_option`（DeepSeek/OpenAI 兼容，严格 JSON，仅接受页面真实选项原文并拒绝编造项；`FallbackPlannerProvider` 同步委托）；`HybridLangGraphAgent._llm_option_match_plan` 在必填下拉/自定义选择无精确匹配且有真实可选项时，把公开字段的用户确认值与页面选项交给模型做语义等价/类别归属判断，模型选定后以 `FillArgs.option_label` 填充并校验；私有/机密字段永不发给模型，模型已选过仍失败则回退人工避免循环；新增 `action.started / operation=ai_option` 任务事件并在面板展示“AI 分析选项：字段 → 选择（理由）”。本机 DeepSeek 实测：2028届→其他、预备党员→中共党员、全日制→全国普通高等院校全日制（约 0.6s/次）。新增单测/集成测试覆盖 provider 校验、公开字段匹配、私有字段屏蔽、已失败回退与事件记录。
  - **缺失字段的模型追问话术与建议**：新增 `OpenAICompatibleProvider.suggest_missing_field`（`FallbackPlannerProvider` 委托）：把缺失字段名、页面路径与脱敏后的已确认资料摘要交给模型，生成自然友好的中文追问（附单位/格式示例，如“身高请填写厘米数，例如 175”“户口所在地按省/市格式，如 福建省/漳州市”），并仅在资料可确定时给出 `suggested_answer`（仅作为面板建议、绝不自动填入或绕过用户确认；无法确定必须留空且禁止编造）。`_llm_missing_field_update` 接入 `_plan_node_body` 全部人工兜底路径（缺失字段、模型异常/停止/准备提交被必填门禁拒绝/点击守卫），并在模型 `choose_option` 返回 `ask_human` 时复用其追问话术；新增 `action.started / operation=ai_question` 面板步骤“AI 正在组织追问：字段”。本机 DeepSeek 实测：身高→“请问您的身高是多少呢？请填写厘米数，例如 175。”（无建议值）；户口所在地→“请按省/市格式填写，例如 福建省/漳州市”（模型明确判断籍贯≠户口所在地，不给建议值）；英语等级→“例如 CET-6、雅思 6.5、专业八级”。新增 provider 与图流程测试；相关回归 `test_langgraph_hybrid_agent/human_panel_loop/real_site_authorization/mainstream_ats_forms` **25 passed**。

### Agent v2、万能岗位表导入、后台桌面通知与 5 栏导航全量回归整理（2026-12-21）

- **范围**：对 `feat/s05-gate-c` 工作区累积的 66 个未提交改动/新文件执行全量前后端测试、静态隐私与密钥审计、回归修复及原子提交整理：
  1. **万能岗位表/文档导入（`backend/app/discovery/doc_parser.py`、`adapters.py`、`catalog.py`、`service.py`、`tests/integration/test_doc_job_importer.py`）**：只读解析飞书文档/多维表格、腾讯文档、GitHub README 及本地 Excel（含单元格超链接）/ CSV / Markdown，增量去重入库并将提取到的「内推码」存为岗位作用域记忆（`referral_code`）。
  2. **区块级智能表单感知与页面原地修改工具桥（`backend/app/agent/form_blocks.py`、`tool_core.py`、`graph.py`、`browser/*`、`chat/*`、`memory/*`、`providers/*`、`tasks/*`、`api/*` 及 4 份新集成测试）**：将扁平控件归组为结构化区块（如 `教育经历 #1 [硕士]`）、按学历与时间交叉关联奖项/论文/项目、支持 AI 原地查看/修改页面字段与增删条目（不刷新不丢数据，保留强制提交拦截与回读核验）、支持 AI 深度重解析简历与手动核验解除。
  3. **桌面端 5 栏主导航、岗位表导入页与后台任务系统通知（`apps/desktop/**`）**：侧边栏收拢为「工作台 / 找工作 / 投递中心 / 我的资料 / 设置」5 大主导航 + `HubTabsBar.tsx` 二级页签（移除旧独立 `CareerPage.tsx`）、新增 `JobSheetImportPage.tsx`、新增后台多任务系统级弹窗提醒 `taskNotifier.ts` + `taskNotifier.test.ts`；Preload 白名单业务桥由 77 项扩展至 **81 项**（新增 `importDiscoveryDoc`、`importDiscoveryFile`、`aiReparseResume`、`onNotificationSelectTask`）。
- **本轮全量验证中发现并修复的 3 处回归问题**：
  1. `backend/app/chat/agent.py`（`_tool_list_review_fields`）：区分「当前任务还没有生成提交前审核清单」与「历史旧清单已失效或已消耗」，同时保留引导调用 `page_observe` 的提示，修复 `test_agent_requires_task_and_rejects_unsupported_review_filter`。
  2. `eval/suites/sprint03.py`（`_case_idem01_same_key`、`_case_idem01_conflict`、`_case_rev01`）：为 `.invalid` 合成评测域名显式配置 `real_site_pilot=True, real_site_allowed_origins=("https://careers.example.invalid",)`（与 `test_api_rest_and_sse.py` 对齐，不削弱生产默认拒绝策略），彻底清零历史遗留的 `test_sprint03_eval.py` 12/14 失败。
  3. `apps/desktop/scripts/e2e-electron.mjs`：适配 5 栏主导航 + `HubTabsBar` 跳转、更新白名单桥方法断言为 **81 项**、将已移除的 `CareerPage` 替换为 `career` 桥接调用校验 + `JobSheetImportPage` 渲染验证、更新 `VerifyOnlyCard` 新文案断言（`防止重复投递` / `打开原岗位网页核对`）。
- **全量真实验证结果（修复后）**：
  - 静态编译与隐私/密钥扫描：`.venv\Scripts\python.exe -m compileall -q backend eval` → 退出码 `0`；全改动文件 API Key / 真实个人隐私扫描 → **0 泄漏**。
  - Sprint 03 独立评测：`.venv\Scripts\python.exe -m eval.run --suite sprint03` → 退出码 `0` → **14 / 14 passed（failed: 0, skipped: 0, not_run: 0）**（已刷新 `eval/reports/sprint03_report.{md,json}`）。
  - 后端全量回归：`.venv\Scripts\python.exe -m pytest -q` → 退出码 `0` → **301 passed, 0 failed, 0 skipped**（耗时 `419.64s`）。
  - 桌面端全套检查：`npm --prefix apps\desktop run typecheck`（退出码 `0`）、`npm --prefix apps\desktop run test`（退出码 `0`，**8 files / 60 passed**）、`npm --prefix apps\desktop run build`（退出码 `0`）、`npm --prefix apps\desktop run test:e2e`（退出码 `0`，81 个桥方法、全链路 GUI 闭环、待核验故障注入、零 canary/token 泄漏与退出清理全通过）。
- **当前状态**：已在 `feat/s05-gate-c` 上按模块拆分为 4 个原子提交，工作区干净；未擅自合并 `main`，未重新构建安装包（如需包含本批改动的最新 `.exe` 安装包，可随后执行 `npm --prefix apps\desktop run dist:win`）。
