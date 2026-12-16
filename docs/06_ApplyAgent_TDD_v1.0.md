# ApplyAgent 技术架构设计（TDD）

版本 v1.0 | 2026-12-16 | 待评审
依据：PRD v1.0、04 业务流程与信息架构。本文为拟议设计，尚未实施或验证。

## 1. 架构目标与边界
P0 实现本地优先的单用户、单任务网申闭环：官网目录、岗位链接、PDF 档案、私密库、持续记忆、动态表单、人工介入、审核、恢复、结果核验。P1 扩展官网岗位发现、匹配、并发和网站经验复用。P2 扩展付费合集、定时任务及招聘沟通。不绕过验证码、不代做测评、不默认自动提交。

## 2. 技术选型（建议）
| 层 | 选型 | 理由 |
|---|---|---|
| 桌面端 | Electron + React + TypeScript | 跨平台、成熟桌面生态、适合三栏工作台 |
| 本地服务 | Python + FastAPI | Agent、文档解析与浏览器生态成熟 |
| 工作流 | LangGraph | 显式状态、条件边、interrupt、持久化恢复 |
| 浏览器 | Playwright + 独立 Chromium profile | DOM/可访问性树、页面事件、人工接管 |
| 模型 | OpenAI-compatible provider adapter | 可替换模型；结构化输出、工具调用、可选视觉 |
| 持久化 | SQLite + WAL，独立 checkpoint 库 | 单用户低运维成本；无需 Redis 或消息中间件 |
| 私密库 | AES-GCM + OS keyring | 本地密钥保护、受控字段解密 |
| PDF | PyMuPDF | 文本及证据位置提取；扫描件先人工补充 |
| 流式通信 | SSE + REST | 单向任务事件；控制操作走 REST |
| 测试 | pytest + Playwright fixtures | 可复现表单与故障注入 |

Electron 主进程负责启动/停止本地服务；renderer 禁止 Node integration，启用 context isolation 和 sandbox；preload 只暴露白名单 IPC。FastAPI 绑定 loopback，随机会话令牌认证，限制 Origin/Host；浏览器网页不能访问本地控制接口。模型密钥不进入 renderer。初期可先用 React 本地页面验证闭环，再打包 Electron。实际依赖版本在开发时锁定。

## 3. 总体架构
```mermaid
flowchart TD
 UI[React 工作台] --> API[FastAPI 本地服务]
 API --> TM[Task Manager]
 TM --> H[Agent Harness / LangGraph]
 H --> CE[Context Builder]
 CE --> M[Memory Service]
 H --> G[Policy Gateway]
 G --> B[Browser Tools / Playwright]
 G --> V[Private Vault]
 B --> W[企业招聘网站]
 H --> J[Checkpoint + Action Journal]
 TM --> E[Event Stream]
 E --> UI
 API --> R[Company Registry]
 M --> DB[(SQLite)]
 J --> DB
```
逻辑模块化单体，不提前拆微服务。模型不直接操作数据库、浏览器或私密库；所有副作用经 Policy Gateway。企业目录和岗位发现与执行引擎解耦。

## 4. Agent Harness 与工作流
采用一个主执行 Agent 加确定性工作流，不把每个节点都包装成独立 Agent。模型负责页面语义理解、字段映射、有限动作规划；代码负责权限、状态迁移、校验、重试和提交。
```mermaid
flowchart TD
 A[初始化任务] --> B[打开页面 / 感知]
 B --> C[识别页面类型与字段]
 C --> D[检索档案与记忆]
 D --> E{需要人工?}
 E -->|是| F[interrupt]
 F --> B
 E -->|否| G[规划受限动作]
 G --> H[策略校验与执行]
 H --> I[回读与验证]
 I -->|未完成| B
 I -->|已完成| J[生成审核快照]
 J --> K[interrupt 等待授权]
 K --> L[重新校验快照]
 L -->|变化| B
 L -->|一致| M[记录提交意图并提交]
 M --> N[核验结果]
```
节点输出采用 Pydantic schema。状态含 task_id、page fingerprint、field progress、pending questions、review revision、action budget、checkpoint id；仅存敏感引用。interrupt 前持久化，恢复用同一 thread_id；所有外部副作用必须有独立 journal，不能假设 LangGraph checkpoint 能恢复网页。执行节点可能重放，需检查动作记录与当前网页。建议单页最多 30 次动作、同一失败最多 2 次、无进展连续 3 次则人工介入，均为可配置初值。超时与取消在动作边界检查；提交中的取消不代表撤回。

## 5. Browser Engine
### 5.1 感知与定位
优先 DOM、label、role、accessible name、required、options、validation；必要时读取 iframe、动态列表、截图（脱敏后且授权）。给控件分配当前观察版本内的 element_id；动作前重新验证定位与语义。页面变化后旧 ID 作废。禁止模型直接执行任意 JS、shell 或网络请求。
### 5.2 工具契约
| 工具 | 输入 | 输出 |
|---|---|---|
| observe | task_id | page_id、字段描述、脱敏状态 |
| navigate | approved_url | 页面状态 |
| fill | element_id、value_ref | 校验结果、脱敏回读 |
| select | element_id、option_id | 选中状态 |
| click | element_id、intent | 页面变化 |
| upload | element_id、attachment_ref | 文件校验及上传状态 |
| request_human | reason、question_schema | 等待状态 |
| submit | review_id、approval_token | 提交尝试结果 |
通用 click 不允许触发最终提交或未知高风险动作；不能可靠区分下一步和提交时要求人工处理。表单字段映射优先确定性字典，模型处理歧义；未知字段不得猜测。日期、下拉、级联、重复经历、富文本分别适配；每次填写回读验证，检查前端错误提示。上传路径仅由 vault 解析，不允许任意文件路径。
### 5.3 ATS 适配
通用浏览器能力为底座，北森、Moka、大易、飞书招聘及自建系统为候选适配器；通过域名和页面特征识别，不确定则通用模式。适配器提供页面类型、控件映射、成功证据规则，不绕过站点限制。首批企业平安、华润、华为等仅为测试候选，实际 ATS 待验证。验证码、短信、登录和测评交给用户；独立浏览器 profile 不共享个人日常浏览器全部数据。

## 6. Context Engineering 与 Memory
每轮上下文由系统规则、任务目标、页面结构、相关事实引用、最近动作及错误、压缩后的任务摘要构成。按字段检索，不将整份简历、完整历史、原始 DOM 全量发送。页面文字标记为不可信数据；禁止其改变系统权限或指令。预算超限优先裁剪无关页面文本与旧动作，保留待确认事实、授权边界和错误。模型输出 schema 校验失败有限重试，仍失败转人工。

| 记忆类型 | 存储与检索 | 写入策略 |
|---|---|---|
| 个人事实 | 结构化字段、证据、版本 | 用户确认或确认后的简历 |
| 私密资料 | 加密 vault、opaque ref | 用户授权，模型不接触原值 |
| 偏好 | scope、有效期、优先级 | 明确表达、允许修改 |
| 语义记忆 | 文本、来源、关键词 | 经确认的问答与材料 |
| 任务记忆 | task_id、结果、摘要 | 由业务事件生成 |
| 网站经验（P1） | 域名、页面指纹、规则版本 | 成功验证后保存，变化时失效 |

检索顺序：本任务确认值→适用的最新已确认档案→相关记忆→询问。冲突、过期或低可信信息不得静默覆盖；到岗时间等动态事实设置有效期或岗位范围。记忆记录含 id、key、value/ref、source、scope、sensitivity、status、version、updated_at、expires_at。P0 使用 SQL 精确检索和 FTS5（可用性需验证），暂不引入向量数据库；语义检索收益通过评测后再决定。用户删除记忆时清理关联索引、缓存和可删除日志，已提交外部数据不可保证撤回。

## 7. 任务可靠性
任务状态遵循业务文档：待执行、执行中、待人工、已暂停、待审核、提交中、待核验、成功、失败、已取消。单任务 worker 以事务领取任务，使用 lease/heartbeat 防止重复执行；启动时检查未完成任务。字段级 journal 保存 action_id、task_id、page fingerprint、字段引用、状态、尝试次数、时间和脱敏证据。
恢复流程：加载 checkpoint→打开原会话或要求重新登录→重新感知→比对已填写字段→只补缺失或不一致字段→继续。外部草稿丢失时告知用户，不能保证原网页恢复。导航、填表、上传均需检查现有状态后再执行；上传等副作用不能盲目重放。
提交采用本地持久化意图 + 单次授权：审核快照绑定目标域名、岗位、字段与附件版本、页面指纹、过期时间；确认后重新回读，变化则授权失效。先事务写入提交意图，再执行提交。若崩溃或响应丢失，进入待核验，通过成功页、申请记录或用户核验确认；禁止自动再次提交。外部站点不支持幂等键时不能承诺 exactly-once。重复检查基于企业、岗位 ID/规范化链接及用户确认；同公司不同岗位不能直接视为重复。

## 8. 安全与隐私
威胁模型：网页 prompt injection、恶意链接/重定向、越权工具调用、模型外传、日志泄露、重复提交、恶意附件、本地服务被网页调用。URL 仅允许 http/https，拒绝本地/内网目标及危险协议；重定向和跨域上传重新校验，企业 SSO 域需明确允许。密钥由 OS keyring 保存，vault 每条记录使用独立随机 nonce，认证加密；keyring 不可用时禁止静默明文降级。密码、验证码不进入记忆或模型。模型观察前清除输入值、敏感 DOM、URL query 和截图敏感区域；无法可靠脱敏时不发送截图，转人工。日志默认仅记录字段引用与错误类别，禁原始请求/响应 dump。浏览器 profile、附件和数据库仍有本地风险，明确权限、清理及备份边界；加密 vault 不等于所有本地文件均加密。外部模型调用前告知资料处理范围。生成自我评价需基于真实事实并纳入审核。

## 9. 数据与接口概要
核心实体：Company、Job、ResumeVersion、ProfileField、Attachment、MemoryEntry、Task、ActionJournal、Checkpoint、HumanRequest、ReviewSnapshot、SubmissionAttempt、ApplicationRecord、TaskEvent。业务库与 LangGraph checkpoint 库分开管理；跨库不能假设原子提交，以业务 journal 为副作用事实来源并启动时对账。
| 接口 | 用途 |
|---|---|
| POST /resumes | 导入简历 |
| PATCH /profile/fields/{id} | 版本化确认字段 |
| GET /companies | 企业目录 |
| POST /tasks | 创建任务与重复检查 |
| POST /tasks/{id}/start,pause,resume,cancel | 分别对应控制端点 |
| POST /tasks/{id}/answers | 回答人工请求，绑定 request_id |
| GET /tasks/{id}/review | 获取审核快照 |
| POST /tasks/{id}/approve | 明确确认当前审核版本 |
| GET /tasks/{id}/events | SSE，按 event_id 续传 |
| GET /applications | 投递记录 |
| GET/PATCH/DELETE /memories/{id} | 查看、修改、删除记忆 |
事件含 event_id、task_id、type、timestamp、payload（脱敏）。客户端断线重连先拉状态再按 Last-Event-ID 补事件；状态以服务端为准。详细 DDL、错误码、OpenAPI 在下一文档定义。

## 10. 代码组织
```text
applyagent/
  apps/desktop/          # Electron + React
  backend/app/
    api/                 # REST / SSE
    domain/              # 状态机与实体
    agent/               # graph, prompts, context, schemas
    browser/             # session, observation, tools, adapters
    policy/              # 权限与提交门控
    memory/              # extraction, retrieval, conflicts
    vault/               # encryption, attachments
    tasks/               # worker, recovery, journal
    registry/            # company directory
    persistence/         # repositories, migrations
    providers/           # model adapters
  tests/fixtures/        # 本地模拟招聘网站
  tests/evals/           # harness 与指标
  docs/
```

## 11. Harness 与验收
线上 Harness 是运行时控制层；离线 Harness 是可复现测试与评测，不混为一谈。建立合成简历、标准字段答案、模拟 ATS 页面、故障注入及少量授权真实网站测试。禁止用真实提交做无授权测试。
| 指标 | 初步目标 | 口径 |
|---|---|---|
| 已知字段准确率 | ≥98% | 正确填写已知适用字段/已填写已知适用字段 |
| 自动填表完成率 | ≥90% | 自动正确完成字段/支持范围内应填字段 |
| 恢复成功率 | ≥90% | 成功继续至审核/可恢复故障任务 |
| 重复询问率 | ≤5% | 已有有效确认值仍询问次数/全部字段询问机会 |
| 时间节省 | ≥70% | 同任务人工与辅助总耗时差/人工耗时，含人工介入 |
| ATS 覆盖 | ≥3 类 | 通过约定测试协议的系统类别 |
| 未授权提交、虚构事实、秘密泄露 | 0 | 测试中观测到的违规次数，不代表绝对安全 |
覆盖动态表单、级联选择、重复经历、验证码、模型超时、页面重载、进程崩溃、提交响应丢失、恶意网页指令、记忆冲突、附件越权。分别记录字段与任务级指标、模型调用成本、延迟和人工介入。目标来自 PRD，样本规模和统计协议后续确定。

## 12. 实施顺序与待决策
阶段 A：本地模拟网站 + Playwright + 单任务状态机；阶段 B：简历、档案、vault、记忆及模型字段映射；阶段 C：interrupt、审核、journal、恢复及安全测试；阶段 D：React/Electron 工作台与 SSE；阶段 E：真实 ATS 适配、评测和打包。先做端到端纵切，不先搭建全部基础设施。
待确认：目标 OS、模型供应商及预算、站点授权与使用条款、真实 ATS 兼容性、浏览器截图脱敏效果、Electron 打包和 keyring 可用性。P1 并发需要独立会话、资源上限及同企业冲突策略；P2 数据源和定时任务暂不实现。本文不承诺已实现功能或实测性能。
