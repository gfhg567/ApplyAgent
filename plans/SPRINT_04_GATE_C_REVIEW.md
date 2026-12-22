# Sprint 04 Gate C 评审材料 — 人工介入与审核、简历档案、记忆/企业岗位/投递记录与完整 GUI 闭环
状态：Gate C 已实现并自测，**In Review 待负责人验收**；分支 `feat/s04-gate-c`（基于 `feat/s04-gate-b` 的 `22aba82`，Gate B 已验收）。日期：2026-12-16。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 交付范围（对照 `plans/SPRINT_04.md`）
- **S04-03 人工介入与投递审核**：待处理任务队列（待人工/待审核/待核验）；逐项回答表单（`remember_scope` 显式三档选择 + 作用域说明、敏感级别、幂等键防重复、409 刷新提示），全部回答后自动重新排队并继续执行；脱敏审核清单（目标企业/岗位、页面路径、目标域名、审核版本与摘要、过期时间、字段表、服务端回显摘要、附件、原始脱敏 JSON）；必须勾选核对后「确认授权提交」并明确「授权已接受 ≠ 提交成功」；审核快照 `invalid`/过期/已授权分别提示且不提供授权按钮；`verifying` 提供只读核验入口。
- **S04-04 我的简历与个人档案**：PDF 上传（字节经主进程 multipart 转发）、解析状态与待确认字段、重复导入差异预览、逐项/批量确认；档案脱敏展示、修订弹窗（乐观锁 `expected_revision`、409 版本冲突提示且不覆盖、敏感级别、可选有效期）。
- **S04-05 AI 记忆、企业岗位与投递记录**：记忆 FTS5 搜索、类型/状态筛选、分页、新建/编辑/删除、冲突「接受新值 / 保留旧值」；企业目录筛选/新增、岗位按企业筛选/导入；投递记录结果筛选、回执与脱敏凭证展开、跳转任务。
- **清理**：移除全部占位页（`ComingSoonPage.tsx` 已删除），全部业务页面均使用真实后端数据。

## 2. 桌面运行命令
```powershell
Set-Location <path-to-ApplyAgent>
npm --prefix apps\desktop run desktop        # 标准本地模式
npm --prefix apps\desktop run desktop:demo   # 本地 Mock ATS 演示模式（完整流程演示）
```
完整体验路径：我的简历上传并确认 → 个人档案修订 → 投递任务中心创建多步任务（选择简历版本、开始执行）→ 人工介入与审核回答并选择「长期保存」→ 核对脱敏审核清单并勾选授权提交 → 投递记录查看结果 → AI 记忆查看/检索/编辑/删除/冲突处理 → 创建第二个任务验证记忆复用不再询问。

## 3. 界面与交互实现摘要
- 统一三栏布局与既有设计基线（Ant Design 5 定制主题、无渐变/装饰卡片、真实数据驱动）；右侧任务协作面板持续展示当前任务状态、实时事件与协作提示。
- 人工审核页：左侧待处理任务列表、右侧状态条 + 回答卡片/审核清单/核验/状态反馈 + 最近事件；授权按钮仅在勾选确认后可用；审核清单字段默认展示脱敏回读（`masked_preview`），原始 JSON 也可展开查看但同样已由后端脱敏。
- 档案/记忆/简历表单均带明确错误反馈（409 / 版本冲突 / 校验失败 / 不支持文件等），保存成功自动刷新关联查询（工作台/任务/记忆/简历/档案）。
- 人工回答成功后前端自动调用 `start` 恢复执行（后端 API 保持回答后回 `queued` 的独立语义）；若自动继续失败会保留回答并提示可在任务详情点击「开始执行」。
- 所有演示/测试数据均为合成数据；页面 DOM 经 E2E 断言不含私密 canary 值（`CANARY-ID-9988776655`、`13900001234`）与会话令牌。

## 4. 实际界面截图（Electron 窗口 1424×861）
位于 `apps/desktop/artifacts/screenshots/`（本地运行产物，已 gitignore，可直接打开）：
- `gate-c-01-resume-pending.png`：我的简历（解析结果与待确认字段、差异提示、批量确认）。
- `gate-c-02-profile.png`：个人档案（脱敏值、版本与修订入口）。
- `03-task-detail-queued.png` / `04-task-detail-waiting-human.png`：任务详情（初始与待人工，含实时时间线与人工请求列表）。
- `gate-c-03-human-answer.png`：人工介入与投递审核（回答表单、记忆保存范围与敏感级别）。
- `gate-c-04-review.png`：脱敏审核清单与授权确认区。
- `gate-c-05-approved-result.png`：授权后提交结果已核验成功状态。
- `gate-c-06-applications.png`：投递记录（已核验成功与回执）。
- `gate-c-07-memories.png`：AI 记忆列表（含人工回答沉淀的 `available_date`）。
- `gate-c-08-memory-reuse.png`：第二任务直接进入待审核（0 人工请求，验证记忆复用）。
- `gate-c-10-stale-review.png`：审核快照失效提示（记忆变更触发失效，授权按钮消失）。
- `gate-c-09-companies.png`：企业岗位目录（含已导入企业与岗位）。
- `01-workbench.png` / `02-tasks.png`：最终工作台与投递任务中心。
- E2E 断言摘要：`apps/desktop/artifacts/gate-c-e2e-summary.json`（含步骤、安全断言、`memoryReuse`、`firstTaskFinal`、子进程清理与布局尺寸）。

## 5. 测试报告
| 检查项 | 命令 | 退出码 | 结果 |
|---|---|---|---|
| TypeScript 类型检查 | `npm --prefix apps/desktop run typecheck` | 0 | 通过（renderer + electron） |
| 前端构建 | `npm --prefix apps/desktop run build` | 0 | 通过（Vite + tsc） |
| 前端/桥接单测 | `npm --prefix apps/desktop run test` | 0 | **17 passed / 4 files** |
| Electron 全链路 GUI E2E | `npm --prefix apps/desktop run test:e2e` | 0 | **PASS**（见下方明细与 `gate-c-e2e-summary.json`） |
| 后端全量回归 | `.venv/Scripts/python.exe -m pytest -q` | 0 | **77 passed**（259.27s）。首次回归中既有安全用例 `test_s01_multipart_upload_preserves_origin_redirect_and_attachment_restrictions` 因固定 `wait_for_timeout(150)` 在繁忙机器上偶发未及时观测到重定向拦截事件；单独复跑通过，并将该断言改为有界轮询（最长 2s）后重新全量回归 77 passed |
| 独立评测回归（Sprint 01/02/03） | `.venv/Scripts/python.exe -m eval.run --suite sprint01`（依次 02、03） | 0 | **12/12 + 15/15 + 14/14** 全部通过（报告已刷新，敏感泄漏 0） |

### Electron 全链路 E2E 断言明细
1. **启动与安全**：真实 Electron 40 加载 `app://applyagent/index.html`；33 个业务白名单方法无通用转发键；无 `require`/`process`；CSP 实际阻断 `fetch`；DOM 无 `Bearer `；无未预期 console error。运行环境 `local-mock`（本地 FastAPI + Mock ATS）。
2. **简历上传与确认**：通过原生文件输入上传合成中文 PDF（纯虚构数据 + canary）→ 解析成功并展示待确认字段 → 点击「全部确认」→ 档案字段全部确认；DOM 零 canary。
3. **个人档案与 409**：确认敏感字段仅显示 `[SENSITIVE_MASKED]`；打开 `preferred_city` 修订弹窗后，经桥并发更新该字段为「上海」，再在弹窗保存「杭州」→ 弹窗出现 `VERSION_CONFLICT` 提示且保留并发值「上海」；关闭后再次修订为「深圳」成功。
4. **任务执行与 409/校验**：创建多步表单任务（绑定已上传简历版本）→ 开始执行 → 状态推进至待人工（28 条事件、人工请求出现）；经桥用过期 revision 调 `startTask` 返回 `409 VERSION_CONFLICT`；`../secrets` 形态 ID 被主进程校验拒绝 `INVALID_INPUT`。
5. **人工回答与自动续跑**：人工页填写 `available_date=2027-03-01`，选择「长期保存」并提交 → 自动继续执行 → 进入待审核并展示脱敏审核清单（字段/附件/摘要）。
6. **审核授权与提交核验**：勾选核对声明 → 点击「确认授权提交」→ 后端返回授权已接受并由 SSE 推进 → 任务状态 `succeeded`（最终 revision 7，审核快照 `consumed`），页面显示「提交结果已核验成功」。
7. **投递记录**：投递记录页出现该岗位 `verified_success` 记录与回执。
8. **AI 记忆**：`available_date=2027-03-01` 已沉淀并可被 FTS5 搜索命中；GUI 新建 `self_intro` → 搜索命中 → 编辑为「云原生后端」→ 删除后列表消失；同 `mem_key=preferred_city` 冲突写入（上海 vs 北京）出现「冲突待确认」条目，点击「保留旧值」后冲突消解。
9. **记忆跨任务真实复用**：创建第二个多步任务并开始执行 → 直接进入待审核，`pending_request_count=0` 且人工请求 0 条（未再次询问 `available_date`）。
10. **审核快照失效**：在第二任务待审核期间写入新记忆 → 审核快照失效；人工页刷新后显示「审核快照已失效」且「确认授权提交」按钮数量为 0；随后在待审核状态取消任务成功。
11. **企业岗位与重复投递**：企业目录显示已导入的「本地模拟企业」，岗位列表显示已导入岗位；再次创建同一申请链接触发「检测到可能重复投递」警告并跳转已有任务。
12. **清理与回归**：关闭 Electron 后后端与 Mock ATS 进程均退出、端口释放；默认窗口 1424×861 无横向溢出（侧栏 216px / 右侧面板 344px）；renderer 无未预期 console error。

## 6. Gate C 验收对照
- ✅ **UI04 人工介入与审核**：待回答请求展示、`remember_scope` 显式选择、回答后自动推进、脱敏审核清单、勾选授权、「授权已接受 ≠ 提交成功」），审核快照失效提示与授权禁用（E2E 全链路覆盖）。
- ✅ **UI05 简历/档案/记忆**：PDF 上传、批量确认、过期 revision 409 提示不覆盖、记忆 CRUD / FTS5 / 冲突处理、记忆在后续任务真实复用、全程零私密明文（E2E 覆盖）。
- ✅ **UI06 模拟提交与结果查询**：GUI 完成授权→提交→成功→投递记录；`verifying` 只读核验入口与不自动重提 UI 已实现，但「响应丢失→待核验→核验成功」真实故障注入的 GUI 端到端断言留待 Gate D。
- ✅ **UI01/UI02/UI03 回归**：桌面一条命令启动/子进程清理、重复投递、409、SSE 实时时间线（主进程流管理器单测覆盖 `Last-Event-ID` 重连去重；E2E 观察 28 条事件实时推进）。
- ✅ **SEC-UI02 基础项**：私密 canary 在简历/档案/人工/审核/记忆/投递页面 DOM 均未出现；preload 白名单 33 方法无通用转发；CSP 阻断直连；无 Node 全局。
- ⏳ **Gate D 待补**：Electron 全面安全加固（CSP/导航/新窗口/权限/协议边界与恶意 IPC 入参测试）、`verifying` 真实故障注入 E2E、安装包相关评估与最终交付验收。

## 7. 已知边界与遗留
1. `verifying` 状态下的只读核验界面已实现，但真实「提交响应丢失」故障注入需要 Mock ATS/Worker 侧配合，安排在 Gate D 的完整安全与故障回归中。
2. 人工回答后自动继续执行由前端编排（回答返回 `queued` 后自动 `start`）；若自动 `start` 失败，回答已保存并给出明确提示，可在任务详情手动开始。
3. 审核快照失效（记忆/档案变更导致 `review_snapshots.status=invalid`）时任务不会自动重新审核，页面明确提示需取消后重新创建投递（或按界面提示处理）；这与当前后端状态机一致。
4. 本轮不产出安装包；Electron 全面安全加固与最终文档验收在 Gate D。
5. 工作区 `eval/fixtures/files/synthetic_resume.pdf` 与 `unauthorized_secret.txt` 存在历史 EOL 脏标记，未纳入提交。
6. 回归稳定性：本次将既有安全用例中的固定 150ms 等待改为有界轮询（最长 2s），解决繁忙主机上的偶发时序抖动；未改变任何断言标准或产品代码。

## 8. 进入 Gate D 的建议计划（待批准）
- **S04-06 Electron 全面安全加固**：审查并收紧 `webPreferences`（如打包态禁用 devTools/保持 sandbox）、CSP 头与 `app://` 协议路径校验、导航/新窗口/权限拒绝、外部协议白名单；为 IPC 各通道补充恶意入参/越界/超大载荷校验测试。
- **S04-07 自动化与安全回归**：补齐 `verifying` 故障注入 GUI E2E（提交响应丢失→待核验→只读核验成功且绝不自动重提）；重复点击幂等按键端到端断言；全产物/DOM canary 与令牌零泄漏审计；子进程清理与多窗口边界；完整回归 pytest + eval + typecheck/vitest/E2E。
- **S04-08 演示脚本、文档与交付验收**：更新 README/DEVELOPMENT_LOG/SPRINT_04 验收记录、演示步骤与复现命令，评估安装包需求与限制（本轮默认不产出安装包，如负责人要求另行实施）。
- **评审请求**：请负责人确认 Gate C 交付范围与测试结果，批准后进入 Gate D。
