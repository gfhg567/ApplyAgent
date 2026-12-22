# ApplyAgent — 本地优先个人 AI 网申桌面助手

[![Version](https://img.shields.io/badge/version-0.5.0-blue.svg)](https://github.com/gfhg567/ApplyAgent/releases)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#四快速开始)
[![Electron](https://img.shields.io/badge/Electron-40%20%2B%20React%2018-47848F.svg)](#四快速开始)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

面向中国大陆校招与实习的**本地优先（Local-First）个人求职 Agent 桌面应用**：  
**一次录入，持续记忆，跨网站复用；用户始终掌控个人事实、隐私边界与最终提交。**

[界面预览](#一界面与运行效果预览) · [核心能力](#二核心能力一览) · [系统架构与安全边界](#三系统架构与安全边界) · [快速开始](#四快速开始) · [测试与评测](#五自动化测试与评测体系) · [设计文档](#六目录结构与设计文档)

---

## 一、界面与运行效果预览

> 以下全部截图均在离线 `Mock ATS` 演示模式下、使用纯虚构候选人数据实机采集。

### 1. 求职工作台 & 右侧常驻 AI 执行面板
工作台聚合待处理事项、任务进度、投递准备清单与已核验投递记录；右侧常驻面板实时展示 Agent 每一步填写与回读校验动作。

![求职工作台与右侧实时执行流](docs/assets/01-workbench.png)

### 2. 多渠道只读「找工作」与岗位收录
汇总免登录公开来源、需登录招聘站与主流企业官网/ATS 租户，诚实标注「已实测 / 实验」状态；只读检索、自动去重入库，支持一键「加入投递清单」或「发起投递」，亦内置飞书文档 / 本地 Excel 岗位表导入。

![多渠道只读找工作](docs/assets/02-job-discovery.png)

### 3. 共享可见浏览器自动填表 + 网页内 Shadow DOM 助手面板
真实站点任务在可见 Chromium / Edge 中运行，右侧以 Shadow DOM 注入任务级 AI 侧边栏（自动留白防遮挡，支持左右停靠与收起），实时呈现填写日志、对话交互与提交前确认提示，绝不越权点击页面提交按钮。

![浏览器自动填表与 Shadow DOM 侧边助手面板](docs/assets/05-browser-panel.png)

### 4. 人工介入（Human-in-the-Loop）与提交前审核清单
遇到缺失必填项、开放题、登录或验证码时，LangGraph 通过 `interrupt()` 暂停并等待用户补充（回答自动沉淀为后续可复用记忆）；填完后生成脱敏「提交前确认清单」，必须由本人核对勾选后才授权单次提交。

![人工介入与提交前审核清单](docs/assets/03-task-review.png)

### 5. 结构化个人档案与本地 Private Vault 加密隔离
PDF 简历经 PyMuPDF 解析为多段教育/实习/项目/技能候选字段，人工确认后跨站复用；手机号、证件号、证件照与云端 API Key 经 AES-256-GCM + 系统 Keyring 加密存储，界面与模型上下文均不暴露明文。

![结构化个人档案与私密库加密](docs/assets/04-profile-vault.png)

---

## 二、核心能力一览

| 模块 | 核心实现 |
| --- | --- |
| **混合执行 Agent** | 确定性字段映射优先 + 脱敏 LLM 规划器（LangGraph + `interrupt()`/`Command` + SQLite Checkpoint），支持语义选项对齐、缺失项追问、区块级表单感知与网页原地修改（不刷新、不丢已填内容）。 |
| **异构 ATS 控件适配** | 版本化 `observation_id` 防陈旧节点 + 通用 DOM 结构回溯标签提取 + 本地回读核验；已适配北森（Phoenix 级联/日期/常量选择器）、飞书招聘（`ud__`/`atsx-` 与 CSS-module）、Ant Design / Element / Arco 及移动端 H5。 |
| **安全与隐私底座** | `PolicyGateway` 默认拒绝 + 精确 origin 白名单 + 拦截跨域重定向与普通点击误提交；最终提交物理隔离在 Agent 图外的 `SubmissionController`；Private Vault（AES-256-GCM + OS Keyring）+ 双向脱敏与出站 Canary 防火墙。 |
| **状态机与断点恢复** | 10 态任务状态机 + SQLite WAL + 乐观锁 `revision` + 动作日志先记意图后记结果；提交响应丢失时进入 `verifying` 只读核验态，**绝不自动重提**。 |
| **多任务并发浏览器** | 单进程持久化 Profile + 线程隔离 `asyncio` 事件循环 + `PlaywrightSyncProxy` 跨线程代理；每任务独立 Tab，同站串行防冲突、跨站并发，等待人工/审核时自动释放执行槽位并保留页面现场。 |
| **零信任桌面壳与工具链** | Electron 40（`contextIsolation + sandbox` + `app://` 自定义协议严格 CSP + 81 项白名单 IPC，渲染层零直连网络、不持有会话 Token）；支持多模型配置（DeepSeek / 通义千问 / 智谱 / Ollama）、本地备份恢复、脱敏诊断导出与 Windows NSIS 安装包构建。 |

---

## 三、系统架构与安全边界

```mermaid
flowchart TB
    subgraph Desktop["Electron 零信任桌面壳 (app:// + 严格 CSP)"]
        UI["React 18 + Ant Design 5 工作台<br/>工作台 / 找工作 / 投递中心 / 我的资料 / 设置"]
        IPC["Preload 白名单 IPC 桥 (81 项受控方法)<br/>渲染层不持有会话令牌 / 禁止直连网络"]
        UI --> IPC
    end

    subgraph Backend["本地 FastAPI + Uvicorn (127.0.0.1 + 随机会话令牌)"]
        API["REST / SSE API 与任务并发调度池"]
        Vault["Private Vault (AES-256-GCM + OS Keyring)<br/>敏感值不透明引用 / 永不入 FTS 与日志"]
        DB["SQLite (WAL + 乐观锁 revision + FTS5 记忆)<br/>10 态状态机 + LangGraph Checkpoint"]
        Firewall["ContextBuilder 双向脱敏 + Canary 防火墙<br/>网页/附件/工具结果标记为不可信数据"]
        Agent["LangGraph 混合执行引擎 + 原生工具型聊天 Agent<br/>确定性映射优先 + interrupt()/Command 人工恢复"]
        Policy["PolicyGateway 策略网关<br/>精确 origin 校验 / 拦截跨域重定向与提交类误点击"]
        Submit["独立 SubmissionController (位于 Agent 图外)<br/>仅人工审核授权后单次提交 / 响应未知入 verifying"]

        API --> Agent
        API --> DB
        API --> Submit
        Agent --> Firewall
        Firewall <-->|"仅脱敏上下文与受控引用"| LLM["OpenAI 兼容云端模型 / 本地 Ollama"]
        Agent --> Policy
        Agent <--> DB
        Policy <--> Vault
        Submit --> Policy
    end

    subgraph Browser["共享可见 Chromium / Edge (线程隔离 asyncio 循环)"]
        Tabs["多任务独立 Tab + 同站串行/跨站并发"]
        Observer["版本化 DOM 观察器 + 本地回读校验<br/>北森 / 飞书招聘 / AntD / Element / H5"]
        Panel["Shadow DOM 网页侧边助手面板<br/>实时动作流 / 人工接管卡片 / 原地交互"]
        Tabs --> Observer
        Tabs --> Panel
    end

    IPC -->|"受控本地 HTTP + SSE"| API
    Policy -->|"受控操作 (禁止 submit)"| Tabs
    Submit -->|"人工授权单次提交"| Tabs
```

### 明确的工程红线（Hard Boundaries）

| 维度 | 设计约束 |
| --- | --- |
| **人工决策权** | 不自动登录、不绕过图形/滑块验证码、不自动提交申请、不编造个人经历或自动改写档案。 |
| **隐私与数据隔离** | 私密/机密值仅以不透明引用参与规划，不进模型上下文、日志、截图预览与 FTS 索引；所有数据落本机 `app-data/`。 |
| **不可信输入隔离** | 网页文本、附件内容、站点经验与工具返回值一律视为**不可信数据**，严禁作为指令执行。 |
| **防重复投递** | 授权确认 ≠ 提交成功；若提交后网络超时或进程中断，进入 `verifying` 只读核验态，由用户确认结果。 |

---

## 四、快速开始

### 方式一：直接下载 Windows 安装包（推荐体验）
前往 [GitHub Releases](https://github.com/gfhg567/ApplyAgent/releases) 下载 `ApplyAgent-Setup-0.5.0.exe` 双击安装即可：
- 内置 PyInstaller 冻结后端，无需本机安装 Python；
- 自动调用本机 Microsoft Edge / Google Chrome，无需额外下载浏览器内核；
- 安装后在「设置 → 模型设置」填入云端 API Key（如 DeepSeek / 通义千问 / 智谱）或连接本地 Ollama 即可使用；
- 安装包暂未购买商业代码签名，若 SmartScreen 提示未知发布者，选择「更多信息 → 仍要运行」即可。

### 方式二：从源码运行（Windows PowerShell）

已验证环境：Windows 11 + Python `3.11+` + Node `20+/24`（完整锁定依赖见 [requirements.lock](requirements.lock) 与 [apps/desktop/package-lock.json](apps/desktop/package-lock.json)）。

```powershell
# 1. 克隆仓库
git clone https://github.com/gfhg567/ApplyAgent.git
Set-Location ApplyAgent

# 2. 创建 Python 虚拟环境并安装后端依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m playwright install chromium

# 3. 安装桌面端依赖
npm --prefix apps\desktop install
```

启动模式：

```powershell
# 离线演示模式（推荐首次体验：内置本地 Mock ATS 模拟招聘站，不访问真实网站）
npm --prefix apps\desktop run desktop:demo

# 真实站点模式（可对任意已授权 https:// 招聘站点创建投递任务）
npm --prefix apps\desktop run desktop:real

# 构建 Windows NSIS 安装包（输出至 apps\desktop\release\）
npm --prefix apps\desktop run dist:win
```

---

## 五、自动化测试与评测体系

项目内置本地可控 **Mock ATS 靶场**（覆盖标准表单、动态 SPA 级联、多步草稿、登录/验证码接管、同源 iframe、Prompt Injection 与跨域重定向陷阱）及 3 套独立评测套件（`sprint01` / `sprint02` / `sprint03`）：

```powershell
# 后端全量测试（unit / integration / security / e2e）
.\.venv\Scripts\python.exe -m pytest -q

# 独立评测套件
.\.venv\Scripts\python.exe -m eval.run --suite sprint01
.\.venv\Scripts\python.exe -m eval.run --suite sprint02
.\.venv\Scripts\python.exe -m eval.run --suite sprint03

# 桌面端类型检查、单测、构建与真实 Electron 全链路 E2E
npm --prefix apps\desktop run typecheck
npm --prefix apps\desktop run test
npm --prefix apps\desktop run build
npm --prefix apps\desktop run test:e2e
```

最近一次完整基线验证结果（详录见 [DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md)）：
- **后端全量测试**：`300+ passed, 0 failed`（含 Feishu Hire / 移动端 H5 控件、多轮确认、进程中断恢复、脱敏与防注入审计等回归测试）。
- **独立评测套件**：`eval.run --suite sprint03` **14/14 passed**（零敏感信息泄漏，提交幂等性全通过）。
- **桌面端与 Electron E2E**：TypeScript `typecheck`、Vitest **62 passed**、真实 Electron 全链路 E2E **退出码 0**（含 CSP / 协议防穿越 / 81 项白名单 IPC / 崩溃恢复与子进程退出清理审计）。

---

## 六、目录结构与设计文档

```text
ApplyAgent/
├── docs/                       # 完整产品与架构设计文档（PRD / TDD / DB & API / Agent / Eval）
├── plans/                      # Sprint 01 ~ 05 迭代计划与阶段评审记录
├── backend/app/
│   ├── domain/                 # Pydantic 领域模型、异常、10 态任务状态机
│   ├── policy/                 # PolicyGateway、双向脱敏与 Canary 防火墙、站点授权
│   ├── browser/                # 共享浏览器、版本化观察器、工具、提交隔离、Shadow DOM 浮层
│   ├── persistence/            # SQLite WAL、迁移 0001~0009、仓储、LangGraph Checkpoint
│   ├── vault/ & memory/        # AES-256-GCM 私密库、PDF 简历解析、档案、FTS5 记忆
│   ├── providers/              # 多模型路由、ContextBuilder、OpenAI 兼容原生工具调用
│   ├── agent/                  # LangGraph Hybrid Agent、区块感知、实时网页工具桥
│   ├── discovery/ & registry/  # 多渠道只读找工作、飞书/表格岗位导入、企业岗位目录
│   ├── tasks/ & chat/ & career/# 并发调度池、审核/恢复/清单、工具型聊天助手、简历匹配
│   └── api/                    # FastAPI 本地 REST/SSE 服务与运行时编排
├── apps/desktop/               # Electron 安全壳 + Preload 白名单 IPC + React 18 工作台
├── packaging/                  # PyInstaller 冻结后端打包入口与 spec
├── eval/                       # 本地 Mock ATS 靶场、合成候选数据、独立评测套件
└── tests/                      # unit / integration / security / e2e（76 个测试文件）
```

核心设计与工程文档：
- 产品需求文档：[docs/03_PRD.md](docs/03_PRD.md)
- 技术架构设计：[docs/06_ApplyAgent_TDD_v1.0.md](docs/06_ApplyAgent_TDD_v1.0.md)
- 数据库与接口设计：[docs/07_ApplyAgent_数据库与接口设计_v1.0.md](docs/07_ApplyAgent_数据库与接口设计_v1.0.md)
- Agent 与工具详细设计：[docs/08_ApplyAgent_Agent与工具详细设计_v1.0.md](docs/08_ApplyAgent_Agent与工具详细设计_v1.0.md)
- Harness 与评测体系：[docs/09_ApplyAgent_Harness与评测体系_v1.0.md](docs/09_ApplyAgent_Harness与评测体系_v1.0.md)
- 迭代研发日志与验证基线：[DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md)

---

## 七、已知限制与协议

- **真实站点适配边界**：跨域 iframe 与复杂图形/滑块风控验证有意留给本人在可见浏览器中完成；公开招聘渠道依赖站点公开页面/接口结构，站点改版或风控调整可能影响单渠道检索，未逐站实测渠道已在界面诚实标注为「实验」。
- **备份与换机**：本地加密主密钥保存在系统凭据库（OS Keyring），备份 ZIP 不包含主密钥明文；同机恢复可直接保留加密资料，跨设备恢复时加密字段需重新录入。
- **开源协议**：本项目基于 [MIT License](LICENSE) 开源，仅供个人合法合规求职辅助使用。
