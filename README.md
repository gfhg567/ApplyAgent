# ApplyAgent — 本地优先浏览器自动化底座（Sprint 01）

> 面向中国大陆校招与实习的本地优先网申助手。本仓库当前交付 **Sprint 01 浏览器自动化底座**：在完全本地、无 LLM、纯虚构个人资料的条件下，跑通 **Mock ATS（普通 HTML / 动态 SPA / 多步骤表单）→ 页面感知（Observe）→ 确定性填表与本地回读 → 缺失必填人工介入（`waiting_human`）→ 脱敏审核快照与明确授权 → 独立单次提交 → 服务端核验与崩溃恢复** 端到端闭环。

## 1. 当前范围与边界

- **已实现（Sprint 01）**：
  - 本地 FastAPI Mock ATS（普通 HTML、动态 SPA 联动与异步校验、多步骤草稿与审核、安全陷阱页、回执页与申请记录页）及独立服务端真值存储与 `Sprint01Oracle` 判定器。
  - Playwright 浏览器会话管理、默认拒绝策略网关（`PolicyGateway`）、导航/XHR 3xx 跨域重定向拦截、浏览器级防绕过提交拦截脚本与受控附件校验。
  - 脱敏感知（`PageObserver`）与版本化 `observation_id`/`element_id`/`option_id` 过期失效检测（B01）。
  - 严格参数校验的原子工具（`observe`/`navigate`/`fill`/`select`/`click`/`upload`/`verify_field`）与强制本地哈希回读（B02）。
  - SQLite（WAL + 外键 + `BEGIN IMMEDIATE` + `backup()`）6 张核心表幂等迁移、严格 `07_DB` §6 状态机、乐观锁 `revision`、先 intent 后 outcome 的脱敏 `action_journal` 与启动崩溃恢复对账（`RecoveryManager`）。
  - 无 LLM 确定性执行器（缺失必填项绝不猜测，进入 `waiting_human`）与物理隔离的 `IsolatedSubmitter` / `SubmissionController`。
  - 支持有界面 Chromium 的 CLI 演示与独立 12 案例评测运行器（`python -m eval.run --suite sprint01`）。
- **明确不在 Sprint 01 范围**：
  - 不接入外部大模型（LLM）、LangGraph、长期记忆系统、真实简历 PDF 解析、OS Keyring/AES-GCM 完整 Vault、桌面端（Electron/React）、完整 REST/SSE 或多任务并发。
  - 不访问任何真实企业招聘网站，不使用任何真实个人隐私资料。

## 2. 目录结构

```text
ApplyAgent/
├── AGENTS.md
├── DEVELOPMENT_LOG.md
├── README.md
├── pyproject.toml
├── requirements.lock
├── docs/                                # 03/06/07/08/09 产品与技术设计文档
├── plans/SPRINT_01.md                   # Sprint 01 计划与验收矩阵
├── backend/app/
│   ├── config.py                        # 运行配置（loopback、超时、慢动作、代理绕过）
│   ├── domain/                          # 严格 Pydantic 模型、异常、10 态任务状态机
│   ├── policy/                          # PolicyGateway、受控虚构夹具解析、RedactionGuard
│   ├── browser/                         # BrowserSession、PageObserver、BrowserTools、IsolatedSubmitter
│   ├── persistence/                     # SQLiteDatabase、版本化迁移器、6 表 TaskStore
│   ├── tasks/                           # DeterministicTaskExecutor、ReviewManager、SubmissionController、RecoveryManager
│   └── api/cli.py                       # 可视化 CLI 演示入口（含人工补充与显式提交确认）
├── eval/
│   ├── mock_ats/                        # 本地 FastAPI Mock ATS（三类表单 + 安全陷阱 + 回执/记录页）
│   ├── fixtures/                        # 纯虚构候选人档案、合成 PDF 简历与越权测试文件
│   ├── faults/crash_worker.py           # 真实进程 os._exit 崩溃测试工作进程
│   ├── oracles/sprint01_oracle.py       # 独立服务端判定器与敏感 canary 泄漏扫描器
│   ├── reports/                         # 评测输出报告（sprint01_report.md / .json）
│   └── run.py                           # `python -m eval.run --suite sprint01`
└── tests/
    ├── unit/                            # 状态机、PolicyGateway、脱敏与配置单元测试
    ├── integration/                     # Mock ATS、Session、Observe、原子工具、持久化、执行器、审核提交
    ├── security/                        # S01（含 multipart 安全验证）与 S02（DB/WAL/日志 canary 审计）
    └── e2e/                             # 5 类真实进程终止恢复测试与 CLI/评测运行器 E2E
```

## 3. 环境准备（Windows PowerShell）

> 已验证运行环境：Windows 11 + Python `3.11.14` + SQLite `3.51.1`（WAL/FK/FTS5）+ Playwright `1.66.0`。

```powershell
# 1. 进入项目根目录
Set-Location D:\网申助手\ApplyAgent

# 2. 创建独立虚拟环境（如本机无全局 python，请使用已验证的 Python 3.11 路径）
C:\Users\admin\.conda\envs\torch311\python.exe -m venv .venv

# 3. 安装项目及测试依赖（精确锁版本见 requirements.lock）
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 4. 安装 Playwright 独立 Chromium（不共享个人日常浏览器）
.\.venv\Scripts\python.exe -m playwright install chromium
```

> **代理提示**：代码已默认强制本地 `127.0.0.1` 回环直连（绕过 `HTTP_PROXY` / `HTTPS_PROXY`），无需手动关闭系统代理即可运行本地测试与演示。

## 4. 运行可视化 CLI 演示（有界面浏览器模式）

以下命令会在本机回环地址启动 Mock ATS，并弹出**可见 Chromium 浏览器窗口**，慢动作（默认 `350ms`）直观展示：**打开页面 → 自动填表与上传虚构简历 → 缺失必填项暂停等待人工输入（`waiting_human`）→ 展示脱敏审核快照并等待 `[y/N]` 明确确认 → 独立单次提交 → 跳转回执页并核验 `/applications` 列表**。

```powershell
Set-Location D:\网申助手\ApplyAgent

# 推荐：完整多步骤演示（含缺失“可到岗时间”人工补充 + 审核确认 + 模拟提交 + 申请记录核验）
.\.venv\Scripts\python.exe -m backend.app.api.cli --form multistep --require-missing --headed --slow-mo 400 --pause-after-ms 2000

# 其他表单演示（普通 HTML 表单 / 动态 SPA 联动表单）
.\.venv\Scripts\python.exe -m backend.app.api.cli --form standard --headed --slow-mo 350
.\.venv\Scripts\python.exe -m backend.app.api.cli --form dynamic --headed --slow-mo 350
```

操作提示：
1. 当终端提示 `请输入 [可到岗时间]（直接回车使用示例值 2027-03-01）:` 时，输入任意日期或直接回车继续；
2. 抵达第 3 步审核页后，终端会打印脱敏摘要与 `digest`，输入 `y` 并回车执行单次模拟提交，输入 `n` 或直接回车则取消（外部提交次数为 `0`）。

## 5. 运行自动化测试与独立评测（Windows PowerShell）

```powershell
Set-Location D:\网申助手\ApplyAgent

# 1. 运行全量自动化测试（单元 + 集成 + 安全 + 真实进程崩溃恢复 + E2E）
.\.venv\Scripts\python.exe -m pytest -q

# 2. 按分层单独运行
.\.venv\Scripts\python.exe -m pytest tests/unit tests/integration -v
.\.venv\Scripts\python.exe -m pytest tests/security -v
.\.venv\Scripts\python.exe -m pytest tests/e2e -v

# 3. 运行 Sprint 01 独立评测套件（生成 eval/reports/sprint01_report.md 与 .json）
.\.venv\Scripts\python.exe -m eval.run --suite sprint01
```

## 6. 已知问题与后续演进约束

1. **ADR-004 同步 Playwright API 线程隔离风险**：Sprint 01 为单任务 CLI 底座，采用 Playwright Sync API 以规避 Windows 异步事件循环冲突。后续接入异步 FastAPI、LangGraph 或 P1 多任务并发时，禁止在异步协程中直接调用 Sync API，须通过独立专用工作线程/进程隔离，或迁移至 Playwright Async API（并在 Windows `ProactorEventLoop` 下重验）。
2. **`multipart/form-data` 重定向检测边界**：因 Chromium CDP `route.fetch()` 无法透传文件型 multipart FormData，已授权目标的 multipart POST 通过 `route.continue_()` 发送原体以保证二进制附件完整，并由 `PolicyGateway` 前置校验上传目标 URL、附件白名单/路径边界/魔数，同时通过 `page.on("response")` 监测 3xx `Location` 越权跳转。
3. **模拟环境与真实网站边界**：Mock ATS 三类表单仅用于可重复验证底座逻辑，不等价于北森、Moka、大易或企业自建真实 ATS；真实网站适配、验证码人工接管与反爬合规将在后续迭代逐站实测。
4. **安全存储边界**：Sprint 01 仅使用纯虚构测试数据与内存脱敏守卫（`RedactionGuard`），尚未集成 AES-GCM + OS Keyring Vault，严禁在当前版本中录入任何真实个人隐私资料。
