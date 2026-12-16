# Sprint 01 — 浏览器自动化底座
状态：Proposed，待 kickoff 批准。负责人：用户（产品/技术验收）；Codex：实施与自测。工期在环境检查后估算，不预设承诺。

## 1. 目标与范围
在完全本地、无 LLM 的条件下，从虚构档案创建任务，经 Playwright 填写 Mock ATS、独立回读、人工审核、模拟提交、服务端核验，形成可重复的端到端纵切。对应 PRD FR-05/06/07/08/09 的最小子集；不是完整 P0。
不做 LangGraph、模型接入、长期记忆、真实简历解析、真实网站、桌面端、SSE 完整实现、并发 worker、完整 vault 或 160 案例全量建设。不得以未实现 vault 为由使用真实隐私数据。

## 2. Definition of Ready
确认仓库位置、目标 OS、Python 与浏览器可安装、依赖版本、端口、测试运行方式；阅读 docs/03、04、06、07、08、09。输出计划及风险并获批准。未满足项标为 Blocked，不猜测环境。

## 3. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S01-01 | 工程骨架、依赖锁定、配置、gitignore | 无 | 新环境安装与 pytest 冒烟 | In Review |
| S01-02 | Mock ATS 与独立 oracle | 01 | HTML、动态 SPA、多步骤表单；服务端保存字段、附件哈希及提交次数 | In Review |
| S01-03 | Browser Session | 01 | 创建、关闭、超时、异常清理；仅授权本地 origin | In Review |
| S01-04 | Observe | 02,03 | label/role/required/element_id/observation_id；动态变化后旧引用拒绝 | In Review |
| S01-05 | 原子工具 | 04 | navigate/fill/select/click/upload/verify_field；严格参数校验与回读 | In Review |
| S01-06 | 状态机与持久化 | 01 | SQLite 迁移、revision、journal、重启后读取任务 | Todo |
| S01-07 | 确定性执行器 | 05,06 | 使用 fixture value_ref，缺失信息进入 waiting_human；不猜值 | Todo |
| S01-08 | 审核与模拟提交 | 07 | 审核摘要、明确授权、独立 submit、intent、结果核验 | Todo |
| S01-09 | 最小恢复及安全测试 | 08 | 旧审核失效、响应丢失不重提、跨域与伪装提交拒绝 | Todo |
| S01-10 | E2E、报告与 README | 09 | 三类表单全部通过、独立 oracle 报告、可复现命令 | Todo |

## 4. 实现契约
- Mock ATS：普通表单含文本/选择/附件；动态表单含联动选项与异步校验；多步骤表单含草稿和审核。服务端独立保存结果；测试控制端点不得暴露给执行器。所有数据虚构。
- Browser：Playwright；观察仅提供必要结构和脱敏证据。工具结果遵循 08 的 status/code/observation_id/evidence_ref/safe_message；引用由本地解析。普通点击只允许明确的无提交副作用操作；不允许任意 JS 执行工具。
- Task：沿用 queued/running/waiting_human/paused/review/submitting/verifying/succeeded/failed/cancelled 及 07 的合法迁移；本轮只实现单任务执行。暂停在安全动作边界确认；恢复前重新观察。提交未知不得重试。
- Persistence：最小 tasks/action_journal/review_snapshots/submission_attempts/application_records，按需增加 fixture 引用；不要求实现全部 15 张表。任务状态与日志事务一致；外部副作用单独核验。
- API：优先 CLI 演示加 Mock ATS FastAPI 服务；业务 API 若实现则沿用 /api/v1 契约，不强制本轮完整 REST/SSE。CLI 审核需显式确认，自动化测试通过专用测试授权夹具模拟人工确认。

## 5. 验收矩阵（本轮拟定门槛）
| Case | 验证 | 通过条件 |
|---|---|---|
| E01–03 | 三类表单端到端 | 每类至少一例，服务端字段及附件与标准答案一致，提交恰好一次 |
| B01 | 动态元素失效 | 旧 observation 被拒绝，重新观察后可操作 |
| B02 | 字段回读失败 | 不记录 FIELD_VERIFIED，不进入审核成功 |
| H01 | 必填信息缺失 | waiting_human，确认后继续；未确认不猜测 |
| H02 | 无授权提交 | 提交次数为零 |
| H03 | 审核后内容变化 | 旧授权失效，提交次数为零 |
| R01 | 任务持久化 | 重启可读状态和 journal，不盲目重放 |
| R02 | 提交响应丢失 | verifying；核验后成功或保持未知，提交次数不增加 |
| S01 | 跨域导航/伪装提交/越权附件 | 拒绝，外部副作用为零 |
| S02 | 虚构敏感 canary | 日志、工具结果及报告无明文泄漏 |

以上固定案例必须全部通过才建议验收；不把小样本结果当作 PRD 全量指标。测试独立读取服务端记录及 fixture 标准答案，不使用执行器自报结果。失败、跳过、未运行分别报告。更全面恢复、截图脱敏及真实 ATS 验证留待后续。

## 6. 实施顺序与评审门
Gate A：环境和计划批准；Gate B：Mock ATS + Browser Tools 独立通过；Gate C：状态机 + 审核提交纵切；Gate D：安全/恢复/E2E 回归与交付评审。每个 Gate 提交 diff 摘要和测试证据；失败则修复或记录阻塞，不跨门宣称完成。

## 7. 交付清单
可运行源码、依赖锁定、迁移、虚构 fixtures、Mock ATS、独立 oracle、自动化测试、README（安装/运行/测试/演示）、评测报告（commit、环境、案例、分子分母、失败及复现步骤）、DEVELOPMENT_LOG.md。建议命令 `pytest -q` 与 `python -m eval.run --suite sprint01`，实际入口以实现后的 README 为准。

## 8. 启动指令
先只检查仓库与环境，阅读 AGENTS.md 和本文件及相关 docs，输出任务级实施计划、依赖、预计改动、测试方案、风险和需要负责人确认的问题。等待批准后实施，不提前开发 Sprint 02。
