# ApplyAgent 数据库与 API 接口设计

版本 v1.0 | 2026-12-16 | 待评审
依据：PRD v1.0、04 业务流程与信息架构、06 TDD v1.0。本文为拟议实现契约，不代表已部署。

## 1. 范围与原则
P0 单用户、单执行任务、本地优先。SQLite WAL 业务库与 LangGraph checkpoint 库独立；REST 控制、SSE 推送。企业官网目录与岗位执行解耦；自动发现、并发、网站经验为 P1，付费岗位源为 P2。数据库不保存浏览器密码、验证码或模型原始请求。业务 journal 是外部副作用的事实来源，checkpoint 不能恢复网页本身。

## 2. 存储布局
```text
app-data/
  business.sqlite        # 业务数据及事件
  checkpoints.sqlite     # LangGraph 持久化，独立生命周期
  vault/                 # 加密附件及私密值
  browser-profile/       # 独立 Chromium 会话
```
OS keyring 保存加密密钥，不进入数据库。目录限制当前用户访问；浏览器 profile 可能包含站点会话，不能视为已加密。备份使用 SQLite backup API，不直接复制活跃 WAL 文件；备份需包含一致的附件清单，恢复后重新核验未完成任务。所有连接开启 foreign_keys、busy_timeout，WAL 在初始化配置；短事务，不在事务中等待模型或网页。采用版本化 SQL migration，升级前备份，失败停止启动。

## 3. 实体关系
```mermaid
erDiagram
 COMPANY ||--o{ JOB : publishes
 JOB ||--o{ TASK : targets
 RESUME_VERSION ||--o{ TASK : uses
 TASK ||--o{ ACTION_JOURNAL : records
 TASK ||--o{ HUMAN_REQUEST : asks
 TASK ||--o{ REVIEW_SNAPSHOT : reviews
 REVIEW_SNAPSHOT ||--o{ SUBMISSION_ATTEMPT : authorizes
 TASK ||--o{ TASK_EVENT : emits
 TASK ||--o| APPLICATION_RECORD : produces
 PROFILE_FIELD ||--o{ PROFILE_REVISION : versions
```
附件、记忆、档案通过受控引用关联；不得通过模型生成的任意路径读取文件。

## 4. 数据字典
ID 使用 UUID 文本；事件 ID 使用递增整数；时间 UTC ISO 8601，客户端本地化。JSON 字段由 Pydantic 校验。以下为逻辑 schema，物理迁移需实现并测试。

| 表 | 主要字段（除 id 外） | 约束与用途 |
|---|---|---|
| companies | name, category, career_url, ats_hint, verified_at, source | 官方入口核验时间；ATS 未知允许 null |
| jobs | company_id, external_id, title, apply_url, canonical_key, location, source, observed_at | canonical_key 唯一；链接可能过期 |
| resume_versions | attachment_id, status, extracted_ref, created_at | 原始版本不可变；解析结果待确认 |
| attachments | vault_ref, display_name, mime, size, sha256, status | 文件引用，不存任意路径；哈希仅本地 |
| profile_fields | field_key, entity_key, current_revision_id | field_key + entity_key 唯一；重复教育/经历使用 entity_key |
| profile_revisions | field_id, version, value_ref, source_type, source_ref, status, updated_at, expires_at | field_id + version 唯一；确认后才可用 |
| memory_entries | key, kind, value_ref, scope_json, source_ref, sensitivity, status, version, expires_at, updated_at | 版本化更新；过期、冲突不自动采用 |
| tasks | job_id, resume_version_id, state, revision, thread_id, lease_owner, lease_until, checkpoint_ref, control_request, error_code, created_at, updated_at | thread_id 唯一；revision 乐观锁 |
| action_journal | task_id, action_key, observation_id, page_fingerprint, field_ref, operation, status, attempt_no, evidence_json, created_at | task_id + action_key + attempt_no 唯一；证据脱敏 |
| human_requests | task_id, kind, question_schema, status, answer_ref, remember_scope, created_at, resolved_at | 单次回答，绑定请求 ID |
| review_snapshots | task_id, revision, target_origin, digest, manifest_ref, status, expires_at | task_id + revision 唯一；绑定字段与附件版本 |
| submission_attempts | task_id, review_id, status, intent_at, result_at, evidence_ref | review_id 唯一；提交意图先落库 |
| application_records | task_id, job_id, result, submitted_at, evidence_ref | task_id 唯一；只有核验成功才标成功 |
| task_events | event_id, task_id, type, payload_json, created_at | 按 task_id,event_id 索引；事件脱敏 |
| api_idempotency | route, request_key, request_digest, response_ref, expires_at | route + request_key 唯一；同 key 不同请求返回冲突 |

私密值使用 vault opaque ref；普通确认事实可由受控存储读取。FTS5 只索引允许检索的非私密语义文本，不索引私密值、原始简历或完整聊天。删除记忆需清除索引、缓存及可删除历史；不能撤回已提交外部信息。保留策略需用户可配置，初版不默认永久保存调试数据。

## 5. 关键 DDL 示例
以下是任务与提交核心的可实施 SQL 片段，依赖第 4 节其余实体先迁移；不是完整 migration。
```sql
CREATE TABLE tasks (
 id TEXT PRIMARY KEY,
 job_id TEXT NOT NULL REFERENCES jobs(id),
 resume_version_id TEXT REFERENCES resume_versions(id),
 state TEXT NOT NULL CHECK(state IN ('queued','running','waiting_human','paused','review','submitting','verifying','succeeded','failed','cancelled')),
 revision INTEGER NOT NULL DEFAULT 0,
 thread_id TEXT NOT NULL UNIQUE,
 lease_owner TEXT, lease_until TEXT,
 checkpoint_ref TEXT, control_request TEXT, error_code TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX idx_task_state ON tasks(state, created_at);
CREATE TABLE review_snapshots (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 revision INTEGER NOT NULL, target_origin TEXT NOT NULL,
 digest TEXT NOT NULL, manifest_ref TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','approved','invalid','consumed')),
 expires_at TEXT NOT NULL, UNIQUE(task_id, revision)
);
CREATE TABLE submission_attempts (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 review_id TEXT NOT NULL UNIQUE REFERENCES review_snapshots(id),
 status TEXT NOT NULL CHECK(status IN ('intent','verified_success','verified_failure','unknown')),
 intent_at TEXT NOT NULL, result_at TEXT, evidence_ref TEXT
);
CREATE TABLE task_events (
 event_id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES tasks(id),
 type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX idx_events_task ON task_events(task_id,event_id);
```
任务领取使用 BEGIN IMMEDIATE，检查全局执行槽及 lease，再以 revision 条件更新。单任务槽由 worker 管理；待人工任务可释放执行槽，但恢复必须重新领取。lease 过期不直接授权重放提交。所有业务状态变化和对应事件在同一事务写入。跨 checkpoint 库通过启动对账恢复，不承诺跨库原子性。

## 6. 任务状态机
| 状态 | 允许迁移 |
|---|---|
| queued | running, cancelled |
| running | waiting_human, paused, review, failed, cancelled |
| waiting_human | queued, cancelled |
| paused | queued, cancelled |
| review | queued（修改或失效）, submitting, cancelled |
| submitting | verifying, succeeded, failed（有明确失败证据） |
| verifying | succeeded, failed（有明确失败证据） |
| failed | queued（确认可安全重试）, cancelled |
| succeeded / cancelled | 终态 |
暂停/取消请求先写 control_request，worker 在安全动作边界确认，不能声称立即停止外部操作。提交中或待核验禁止普通取消与重试。人工接管后必须重新观察网页。失败不等于没有提交；证据不足保持 verifying。

## 7. REST API 契约
基址 `/api/v1`，loopback 随机会话令牌；Host/Origin 校验。JSON UTF-8。变更请求带 expected_revision（适用时）及 Idempotency-Key（创建、回答、审批等）；冲突返回 409。附件上传 multipart，大小、类型、实际文件内容校验。列表 cursor 分页，默认 30、最大 100。

| 方法与路径 | 请求要点 | 返回 |
|---|---|---|
| GET /companies | category,q,cursor | 企业列表 |
| GET /jobs | company_id,cursor | 已导入岗位，不承诺自动发现 |
| POST /resumes | PDF multipart | 201，resume_id, parse_status |
| GET /resumes/{id} | — | 解析状态与待确认字段 |
| GET /profile/fields | scope | 脱敏档案及版本 |
| PATCH /profile/fields/{id} | value 或受控引用, expected_revision | 新版本 |
| POST /attachments | multipart | attachment_id |
| GET /memories | kind,status,cursor | 脱敏记忆列表 |
| GET/PATCH/DELETE /memories/{id} | 修改带 expected_revision | 详情/更新/删除结果 |
| POST /tasks | apply_url, resume_version_id | 201，task_id,state,revision |
| GET /tasks | state,cursor | 任务列表 |
| GET /tasks/{id} | — | 状态、进度、待办 |
| POST /tasks/{id}/start | expected_revision | 202，接受调度 |
| POST /tasks/{id}/pause | expected_revision | 202，接受暂停请求 |
| POST /tasks/{id}/resume | expected_revision | 202，重新排队 |
| POST /tasks/{id}/cancel | expected_revision | 202，接受取消请求 |
| POST /tasks/{id}/retry | expected_revision | 202，仅明确安全失败 |
| GET /tasks/{id}/requests | — | 待人工请求 |
| POST /tasks/{id}/answers | request_id,answer,remember_scope,expected_revision | 202，保存确认并重新排队 |
| GET /tasks/{id}/review | — | 当前审核版本、字段和附件清单 |
| POST /tasks/{id}/approve | review_id,digest,expected_revision | 202，接受授权，不等于提交成功 |
| POST /tasks/{id}/verify | expected_revision | 202，触发核验，不执行提交 |
| GET /tasks/{id}/events | Last-Event-ID | SSE |
| GET /applications | company_id,cursor | 已核验投递记录 |

### 7.1 创建任务示例
```json
{"apply_url":"https://careers.example.org/jobs/123","resume_version_id":"resume-demo"}
```
```json
{"task_id":"task-demo","state":"queued","revision":0,"duplicate_warning":null}
```
URL 规范化不能随意删除可能影响岗位识别的参数；日志和模型上下文去除敏感 query。重复判断优先企业+外部岗位 ID，其次经过验证的规范链接。发现疑似重复返回冲突并要求用户确认，不把同公司所有岗位视为重复。

### 7.2 人工回答示例
```json
{"request_id":"req-demo","answer":"2027年3月","remember_scope":"task_only","expected_revision":4}
```
remember_scope 支持 task_only、job_scope、profile（明确长期确认）。动态事实默认 task_only，长期保存时可设有效期。私密答案走本地受控通道，不进入模型或 SSE。重复回答同一请求不创建第二条记忆。

### 7.3 错误协议
```json
{"error":{"code":"REVIEW_STALE","message":"审核内容已变化，请重新审核","retryable":false,"trace_id":"trace-demo"}}
```
| HTTP | 业务码示例 |
|---|---|
| 400 | INVALID_URL, INVALID_INPUT |
| 401/403 | AUTH_REQUIRED, POLICY_DENIED |
| 404 | RESOURCE_NOT_FOUND |
| 409 | STATE_CONFLICT, VERSION_CONFLICT, DUPLICATE_APPLICATION, REVIEW_STALE, IDEMPOTENCY_CONFLICT |
| 413/415 | FILE_TOO_LARGE, UNSUPPORTED_FILE |
| 422 | VALIDATION_ERROR |
| 503 | VAULT_UNAVAILABLE, WORKER_UNAVAILABLE |
模型或浏览器异步错误通过任务事件呈现，不把原始堆栈或网页内容返回 UI。

## 8. SSE 协议
Content-Type: text/event-stream；事件 ID 持久化，客户端按 ID 去重。服务端按 task_id 查询大于 Last-Event-ID 的事件，先补历史再继续查询新事件，避免订阅窗口丢事件。心跳使用 SSE 注释（建议 15 秒，可配置）。断线后先 GET 任务快照（含 last_event_id），再从该游标恢复；事件裁剪后游标失效则重新同步快照。事件不是命令，客户端不能据此直接执行提交。
```text
id: 105
event: human.requested
data: {"task_id":"task-demo","revision":4,"timestamp":"2026-12-16T03:00:00Z","payload":{"request_id":"req-demo","kind":"missing_field","field_label":"可到岗时间"}}

```
事件类型：task.created、task.state_changed、action.started、action.verified、action.failed、human.requested、human.resolved、memory.updated、review.ready、review.invalidated、submission.intent、submission.unknown、submission.verified。payload 只含必要引用、状态、脱敏摘要；禁止原始 DOM、截图、验证码、身份证号、模型原始输出。

## 9. 可靠提交与恢复
1. 生成审核 manifest：目标 origin、岗位、字段版本、附件版本、声明、页面指纹；规范化序列化并计算 digest，设置有效期。
2. 用户审批绑定 review_id、digest、任务 revision；本地服务生成内部单次授权，模型不能生成或获取授权令牌。
3. worker 重新感知并核对 manifest，变化即失效并重新审核。核对通过后事务消费授权、写 submission_attempt intent、更新 submitting 与事件。
4. 执行专用 submit 工具一次，核验成功页或申请记录。响应丢失、崩溃或证据不足转 verifying，不自动再提交。
5. 启动对账检查未完成 intent、过期 lease、journal 未验证动作和 checkpoint；外部页面状态优先于历史推断。普通填表重新回读，只补缺失字段；上传需确认已有附件。
外部招聘网站不支持幂等键时无法保证 exactly-once；本地幂等仅防止重复命令，不能证明外部没有提交。

## 10. 安全与数据生命周期
AES-GCM 每条记录随机 nonce，密钥 OS keyring，关联数据绑定记录 ID 与版本；keyring 不可用禁止明文降级。模型仅接收必要事实及私密引用，浏览器工具在策略校验后本地解密并填写。截图、DOM、URL、工具错误及 checkpoint 同样经过脱敏；无法可靠脱敏则转人工。Electron renderer 不接触密钥，IPC 白名单，外部网页禁止访问本地服务。限制危险协议、内网目标、重定向及跨域上传。删除任务或资料前检查引用关系，已核验投递可保留最小记录；清理附件、FTS、缓存、备份需有明确策略。日志保留周期、文件大小限制、审核有效期均为待测试配置，不在本阶段写死。

## 11. 测试与验收
| 测试 | 预期 |
|---|---|
| 两次并发 start | 仅一个 worker 领取 |
| 重复 POST 同 key | 返回同结果，不创建重复任务 |
| 同 key 不同请求 | 409 |
| 过期 revision 修改 | 409，无静默覆盖 |
| 回答重复发送 | 单次确认与记忆写入 |
| 私密值写入日志/FTS/SSE | 测试失败，阻止发布 |
| 审核后修改字段 | 旧授权失效 |
| 提交点击后崩溃 | 待核验，不重放 |
| 浏览器关闭后恢复 | 重新感知、比对字段 |
| SSE 断线重连 | 补齐事件并去重 |
| checkpoint 与业务库不一致 | 按 journal 对账，必要时人工 |
| migration 失败 | 停止启动，保留可恢复备份 |

## 12. 实施与待决策
先实现 migration、repository、状态机与事件事务；再实现 vault、档案和记忆；随后实现 REST/SSE、journal、审批与恢复；最后接入 Agent 与 UI。正式 OpenAPI 由 FastAPI schema 生成并做契约测试。本文提供逻辑数据字典、核心 DDL 片段和接口约定，尚未生成完整可运行 migration 或 OpenAPI 文件，也未实测数据库、真实 ATS、keyring、FTS5 兼容性。后续需确定目标 OS、数据保留策略、字段本体、附件限制及审核有效期。
