# ApplyAgent — 本地优先个人 AI 网申桌面助手

[![Version](https://img.shields.io/badge/version-0.5.0-blue.svg)](#)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#三环境准备windows-powershell)
[![Electron](https://img.shields.io/badge/Electron-40%20%2B%20React%2018-47848F.svg)](#三环境准备windows-powershell)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

面向中国大陆校招与实习的**本地优先**个人求职 Agent 桌面应用：**一次录入，持续记忆，跨网站复用；用户掌控事实、隐私及最终提交**。

- **安全边界内置于架构**：`PolicyGateway` 权限网关（默认拒绝 + 精确 origin 白名单）+ `SubmissionController` 独立于 Agent 图之外，登录、验证码与最终提交始终由本人确认，绝不自动提交、不绕过验证码、不编造个人经历。
- **确定性 + LangGraph 混合执行**：确定性规则映射优先，复杂字段与选项对齐交由脱敏 LLM 规划；结合 `interrupt()`/`Command`、10 态 SQLite WAL 状态机与乐观锁实现断点恢复及提交响应丢失只读核验（`verifying` 态防重复投递）。
- **本地加密隐私隔离**：AES-256-GCM + OS Keyring 本地 Private Vault，配合双向脱敏与出站 Canary 防火墙，确保私密字段原文不进入 LLM 上下文、日志及 SQLite FTS5 索引；网页内容、附件与工具结果均视为**不可信数据**而非指令。
- **异构 ATS 表单适配与并发可见浏览器**：版本化 DOM 观察、通用结构回溯标签识别与本地回读核验（适配北森、飞书招聘、Ant Design / Element 及移动端 H5），单进程多标签共享浏览器 + 网页内 Shadow DOM 实时交互面板。
- **零信任桌面壳与工程评测闭环**：Electron（`contextIsolation + sandbox` + 自定义 `app://` 协议 CSP + 81 项白名单 IPC）+ PyInstaller/NSIS Windows 打包 + 自研本地 Mock ATS 靶场与 360+ 自动化测试。

## 系统架构与安全边界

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

## 一、已实现功能总览

### 1. 浏览器自动化与安全底座
- **共享 Chromium 多标签并发**：线程隔离的浏览器事件循环 + 每任务独立标签页；同站点任务串行、允许并发配置；任务在 `waiting_human` / `review` / `paused` 时释放执行槽位并保留页面现场。
- **安全策略网关 `PolicyGateway`**：默认拒绝、精确 origin 白名单、真实站点按授权 origin 放行公共 HTTPS 子资源、拦截跨域重定向与危险上传；普通点击严格禁止提交类控件，最终提交只存在于独立的 `SubmissionController` / `IsolatedSubmitter`。
- **可靠执行**：版本化 `observation_id` 过期检测、DOM 指纹校验、填写/选择本地回读验证、动作日志先记意图后记结果、SQLite WAL + 乐观锁 `revision`、10 态任务状态机、跨库 checkpoint 对账与启动恢复。
- **本地 Mock ATS 与独立评测**：普通表单、动态 SPA 联动、多步草稿、安全陷阱页、登录/验证码接管页、可展开表单、同源 iframe 表单、门户搜索页、岗位发现列表/详情页（含需登录变体）等；配套单元/集成/安全/E2E 测试。

### 2. 简历、个人档案、加密私密库与持续记忆
- **PDF 简历解析**：PyMuPDF 提取中文文本与页码证据，识别基本信息、教育/实习/项目/获奖等多段经历，以及教育经历起止年月（如 `2021.09-2025.06`，`2025.09 —至今` 仅解析开始时间、不编造结束时间）；纯图片简历提示手动补充，重复导入不覆盖已确认字段；已上传简历无需重新上传，解析结果会按需只读重解析供填表与 AI 分析使用。
- **版本化个人档案**：逐项确认/批量确认简历字段，支持多段教育、家庭成员、实习/工作、项目、获奖、意向城市/方向等，乐观锁防止并发覆盖。
- **Private Vault**：AES-256-GCM（随机 96-bit nonce + AAD）加密敏感字段与附件，密钥保存在系统 Keyring；私密/机密值不进入 FTS、不显示明文、不发送给模型原文。
- **AI 记忆**：SQLite FTS5 trigram 检索，支持 `task_only` / `job_scope` / `profile` 作用域、过期时间、冲突显式处理、自动记录人工回答并跨任务复用；删除联动清理 Vault/FTS 并失效审核快照。
- **企业岗位目录**：企业搜索/分类/行业/有效性筛选、岗位导入与规范化去重、重复投递 409 预警。

### 3. 找工作：多渠道网申岗位只读检索
- **页面体验**：侧边栏「发现与记录 → 找工作」；输入关键词/城市并勾选渠道，搜索栏可选择最多读取 50/100/200 条（默认 100 条，后端上限 200 条），结果列表展示岗位、公司、地点、批次与来源，点击「查看」经 Electron 主进程校验后由系统浏览器直接打开官方岗位链接（仅 http/https，生产模式拒绝内网/回环/带凭据链接；本地演示模式仅放行回环 Mock 地址）。
- **渠道覆盖**：免登录公开来源（应届生求职网、牛客网校招、国聘、24365、高校人才网、高校就业信息网）、登录型来源（BOSS直聘、智联招聘、前程无忧、猎聘、实习僧、拉勾）、ATS 平台与企业官网（北森、Moka、用友大易、牛客企业站、智联/前程企业站、自建校招官网）；本地 Mock 模式额外提供免登录/需登录两个本地模拟渠道用于演示与自动化验证。
- **已实测真实接入**（标「已实测」，生产模式默认检索这些渠道并轮询混排）：**牛客网（校招）**（只读调用牛客校招公开检索接口，支持关键词/城市/翻页）、**24365 国家大学生就业服务平台**（只读调用官网职位列表公开接口，支持关键词与主要城市代码过滤）、**北森企业招聘门户租户**——**招商局集团**（`cmhk.zhiye.com`）、**三一集团**（`sany.zhiye.com`，校招+实习）、**中国联合工程**（`chinacuc.zhiye.com`，校招+实习）、**智岩科技**（`govee.zhiye.com`），只读调用北森招聘门户公开职位接口，支持关键词/城市筛选/翻页；适配器可从租户门户页自动识别门户配置，后续补充租户种子即可扩展其他企业。
- **其余真实渠道诚实标注**：未逐站实测的渠道标记为「实验」——搜索入口与页面解析（JSON-LD `JobPosting` + 通用岗位链接启发式）可能因站点改版、登录墙或反爬失败；ATS 平台无统一搜索入口时提示打开官网或到「企业岗位」维护入口，不伪造结果。
- **登录型来源**：勾选后才启动独立可见 Chromium（专用持久化 profile `job-discovery`），只做 GET 导航与 DOM 只读解析，不填表、不点击、不提交；检测到登录/验证码时返回「需登录/需验证」并保持窗口打开，由本人扫码/输入后点击「已完成登录，继续搜索」复用会话。内置**智联招聘、前程无忧、猎聘**专属提取规则：把关键词与常用城市名称转换为各站官方城市代码直达搜索结果页，并从渲染后的岗位卡片/页面内嵌公开数据中提取岗位（智联读取页面公开状态 `__INITIAL_STATE__`、前程无忧读取卡片数据属性并拼接官方详情链接、猎聘读取岗位卡片结构与岗位链接并清理跟踪参数，规则未命中时回退通用解析）。前程无忧支持点击站点分页「下一页」只读翻页（最多 10 页）；智联未登录时站点仅展示前 20 条并出现「登录查看更多」提示，会在渠道消息中如实说明；猎聘支持北京/上海/天津/重庆/广州/深圳市码，因站点安全验证与访问限制暂标「实验」。智联与前程无忧已实测（关键词、城市筛选、纯城市/纯关键词检索及智联详情页）。
- **只读与收录**：检索结果经 URL 安全校验与文本清洗后去重写入本地岗位库（`source=discovery:<渠道>`），可在「本地岗位库」标签再次查看；检索本身不自动创建任务、不自动填表或提交、不绕过登录/验证码。
- **发现 → 投递闭环**：每条结果支持「加入清单」「发起投递」，也可勾选多条「批量加入投递清单」。弹窗可选择加入已有清单或新建清单，展示目标网站授权状态并需勾选本人授权（首次访问的 https 站点），可选立即开始投递；「发起投递」会打开预填岗位链接/公司/岗位名称的新建任务弹窗，仍遵循人工登录/验证码/审核提交边界。
- **接口**：`GET /api/v1/discovery/sources`、`POST /api/v1/discovery/search`、`GET /api/v1/discovery/jobs`；投递清单追加条目 `POST /api/v1/application-lists/{list_id}/items`。

### 4. 模型接入与 LangGraph 混合执行 Agent
- **模型设置与配置引导**：支持未启用 / 本地（Ollama / LM Studio）/ 云端（OpenAI 兼容）/ 本地优先 + 云端兜底；设置页提供「AI 配置引导」三步说明、通义千问 / DeepSeek / 智谱一键预设、控制台与 Ollama 下载外链、「保存并测试连接」；仅当对已保存配置测试时记录上次真实连接结果与时间（修改配置/模式会清除），未测试前明确提示不宣称模型可用；云端 API Key 经 Private Vault 加密保存。
- **脱敏上下文与防火墙**：`ContextBuilder` 双向脱敏、预算裁剪、出站 canary 防火墙；严格 `ActionPlan` schema 禁止 `submit`、任意脚本与越权操作。
- **LangGraph Hybrid Agent**：确定性字段映射优先，未映射/复杂控件交脱敏模型规划；`interrupt()`/`Command` 管理人工等待与恢复；独立 `verify_ready_for_review` 门禁阻止过早审核；支持多步翻页、Phoenix/Beisen 自定义下拉与地区选择器、自定义单选、文件上传、找回已填草稿并回读核验。
- **主流 ATS 表单适配**：观察器/工具已支持 Phoenix/Beisen、Ant Design、Element UI/Plus、Arco、iView 及通用 ARIA 表单：识别框架表单项标题/必填/校验错误，自定义下拉（含可搜索筛选、虚拟列表滚动、单选项/“其他”兜底、Phoenix constant selector 与日期选择器、省市区级联确认）与自定义单选组（`.phoenix-radio-group` / `.ant-radio-group` / `.el-radio-group` / `[role="radiogroup"]` 等）的点击选择、回读核验与 `verify_field` 校验；长标签/重复标签/同源 iframe 规则保持适用。
- **AI 语义选项分析、简历上下文与缺失字段追问**：必填下拉/选择器无精确匹配时，已配置的大模型（DeepSeek/OpenAI 兼容）会基于用户已确认的公开信息与页面真实可选项做语义匹配（如 2028届→其他、预备党员→中共党员、全日制→全国普通高等院校全日制），选择结果必须是页面选项原文并回读校验，面板展示“AI 分析选项：字段 → 选择（理由）”；缺失必填字段时模型会生成自然追问话术（含单位/格式示例，如身高厘米、户口所在地省/市）以及仅基于已确认资料的建议值（**绝不自动填入**，仍需用户在面板确认，资料无法确定时留空、禁止编造）；模型分析同时注入从最新简历解析出的脱敏公开事实（教育经历起止时间、项目/实习经历等），重复的“开始时间/结束时间”按教育经历顺序自动绑定 `edu_1/edu_2`（含 `2025.09 —至今` 的在读经历），用户回复“简历上有，你自己看”等元指令不会被当作字段值保存；私有/机密字段不发送给模型，无把握或已尝试失败则回退人工确认。
- **真实站点模式**：开发模式通过 `--real-site-pilot`（桌面 `desktop:real`）启用；打包安装后的桌面应用默认启用真实站点模式。创建任务时确认站点授权；授权站点记录可查看/撤销；撤销后需重新授权才能创建任务。浏览器优先使用 Playwright Chromium，未安装时自动回退到本机 Microsoft Edge / Google Chrome（可通过 `--browser-channel msedge|chrome` 强制指定）；任务浏览器启动统一隐藏 WebDriver 自动化标记，降低站点风控（如极验 GeeTest）误判，验证码仍始终由本人在可见浏览器完成。

### 5. 人工接管、审核与提交闭环
- **登录/验证码人工接管**：登录页、图形验证码由本人在可见浏览器完成后确认；短信/邮箱验证码可在右侧卡片/网页浮层中由本人输入（仅一次性填入页面，不落库/日志/记忆），支持识别并点击页面「发送验证码/获取验证码」按钮（含北森等非 `<button>` 的可点击文本控件）与 60 秒倒计时；点击后若页面弹出图形/滑块验证，会提示先在可见网页中由本人完成验证再重试；助手面板自身 Shadow DOM 内控件不会被误点/误填；验证码页面永不采集输入值的预览/哈希。
- **落地页守卫与 `goto` 恢复**：已登录访问 `/login?goto=...` 被重定向到门户/搜索页时自动跟随同源已授权 `goto` 目标；若仍落在首页/搜索页，不会误判为申请表单进入审核，而是请求人工在可见浏览器中打开正确申请页面后确认。
- **投递清单**：批量粘贴岗位链接创建清单，自动校验/去重/标记无效条目，队列复用任务调度器，支持开始/暂停/跳过/重试/排序与进度展示。
- **提交前审核**：生成脱敏审核清单（字段、附件摘要、页面指纹）；必须本人核对并授权后由独立控制层提交；授权 ≠ 提交成功；响应丢失进入 `verifying` 只读核验且绝不自动重提。

### 6. 桌面端（Electron + React + Ant Design）
- **安全桌面壳**：`app://applyagent` 自定义协议 + 严格 CSP，`contextIsolation + sandbox`、禁用 Node/新窗口/外部导航/权限请求；preload 仅暴露 **81 个白名单业务 IPC 方法**（含找工作检索、飞书/本地表格岗位导入、AI 简历重解析、后台任务系统通知跳转、校验后的外链打开、备份/恢复/诊断导出与浏览器登录状态清理），主进程严格校验参数并映射固定本地路由，渲染层不持有会话令牌、不直接访问网络。
- **Windows 打包交付**：`npm --prefix apps/desktop run dist:win` 依次构建前端/主进程、用 PyInstaller 冻结本地后端为独立可执行文件、用 electron-builder 生成 NSIS 安装包（默认输出 `apps/desktop/release/ApplyAgent-Setup-<version>.exe`，`dist:win:dir` 仅生成免安装目录）。安装版主进程自动定位内置后端、使用用户数据目录保存数据，默认开启真实站点模式；浏览器按「Playwright Chromium 优先、本机 Edge/Chrome 兜底」策略启动，无需随安装包分发 ~700MB 浏览器内核。
- **业务页面（5 大主导航 + 二级页签）**：工作台（总览 / AI 助手）、找工作（全网搜岗 / 飞书与本地表格导入 / 企业与岗位库）、投递中心（投递任务 / 批量清单 / 待我处理 / 已投递记录）、我的资料（我的简历 / 个人档案 / AI 记忆）、设置（模型设置与数据诊断）；无占位页；内置后台任务系统级右下角弹窗提醒（`taskNotifier`），点击通知直接切到需要处理的公司任务。
- **右侧常驻 AI Agent 面板**：任意页面可用，打开任务后按时间线混合展示 Agent 实时动作与任务级对话；支持区块级表单感知（`form_blocks.py`）与原地页面操作工具桥（`tool_core.py`，不刷新、不丢失已填内容）；待处理请求以卡片直接嵌入对话（登录/验证码/缺失字段/开放题）；网页内 Shadow DOM 浮层在真实站点任务标签页右侧同步展示动作与对话。
- **对话内任务控制**：识别「暂停/继续/取消/重试/查看进度/提交拦截」等确定性指令；提交类请求永久拒绝并提示需本人审核授权。

### 7. AI Agent 工具与智能能力
- **AI 求职助手 Agent（原生工具调用）**：对支持 OpenAI tools 的模型（DeepSeek / 通义千问等）优先使用**原生 function calling**（一次可并行多个工具、最多 6 轮工具调用 + 强制收尾）；模型端点不支持工具调用时自动回退 JSON ReAct 协议。解析器可恢复被解释文字/代码块包裹的 JSON 与 `tool_calls` 别名；工具结果统一标记为不可信数据并脱敏；系统提示注入当前日期、本地脱敏摘要与投递清单概览。
- **工具按场景动态注入**：
  - 工作台通用（无需选中任务）：`get_profile_overview`（已确认资料结构、关键字段缺口、附件清单；私密值只显示已填写，不返回原文）、`list_tasks`（投递任务与各状态数量/待处理请求）、`list_application_lists`（投递清单进度）、`search_profile_memory`、`analyze_job_match`、`optimize_resume`、`recommend_jobs`。
  - 任务对话（选中任务时）：`get_task_overview`、`list_review_fields`、`get_task_activity`、`get_current_page`、`get_page_screenshot`、`scroll_page`、`control_task`（仅暂停/继续/取消/重试，需用户当前消息明确意图，不能提交或审核通过）。
- **网申填写规划器（LLM Planner）**：系统提示内置 ActionPlan 严格 JSON schema 与示例（`fill` / `select` / `click` / `upload` / `ask_human` / `ready_for_review` / `stop`）；`[FACT_REFS]` 增加中文 `label`（如「毕业院校」「学校」），在私密值掩码的情况下仍能把未映射字段准确映射到已确认事实；无合适事实或主观开放题时输出 `ask_human` 并附基于已确认事实的草稿供用户确认。Planner schema 校验默认重试 2 次。
- **站点经验库**：`site_experiences` 表按 origin 沉淀脱敏表单形态、安全翻页/展开/新增按钮与登录/验证码提示；注入规划器 `[SITE_EXPERIENCE]`、任务对话上下文与概览工具；提供只读接口 `GET /api/v1/site-experiences`。
- **安全展开/新增条目/翻页**：新增 `expand_section` 意图，自动点击「展开更多/查看更多」类安全按钮；当已确认资料存在多段经历时点击「添加教育经历」类安全按钮（每个标签只点一次防循环）；「下一步/下一页/前往审核」沿用安全点击与站点经验沉淀。
- **同源 iframe 表单**：观察器聚合主文档与同源 iframe（跨域/data/about:srcdoc 不读取）的字段/错误/登录提示，定位自动切换到所属 frame；`get_current_page` 同样读取同源 iframe 文本与控件。
- **截图视觉理解**：对话工具 `get_page_screenshot` 在内存中截取视口 JPEG（不落盘），截图前临时模糊遮挡所有输入框/文本域/下拉/可编辑区域；登录/密码页或页面可见文本命中敏感 canary 时跳过；以 OpenAI 兼容多模态消息附给模型，不支持图片输入的模型自动降级文本占位重试；仅文本工具结果不回传 base64。
- **简历/JD 匹配**：基于已确认公开资料与 profile 范围公开记忆的确定性五维评分（技能/岗位方向/教育背景/工作地点/经历亮点），输出命中/缺失关键词及证据字段、差距与建议；内置技能词表与别名归一化（Golang→Go、K8s→Kubernetes、LLM→大模型等）。
- **简历优化建议**：档案模块检查、按优先级排序的优化建议、缺失关键词提示、STAR 逐项提示，以及仅由已确认事实拼接的「自我评价草稿」（仅可复制，不自动写回）。
- **岗位推荐**：对本地企业岗位库逐岗评分排序，输出去重理由、命中关键词、缺口、已有任务标记、画像依据与搜索关键词。

### 8. 数据与诊断（模型设置页）
- **本地备份**：一键创建一致快照 ZIP（SQLite backup API 备份业务库/检查点 + 加密资料库文件 + 模型设置；不含 API Key 明文、浏览器登录会话与系统凭据库密钥），保留最近 5 份，可导出到任意位置。
- **从备份恢复**：选择备份文件后先校验清单/文件哈希/SQLite 完整性，自动创建恢复前安全备份，停止后台任务与检查点后替换数据，失败自动回滚；恢复完成自动重启应用。同机同一系统用户可保留加密资料，换机恢复时加密资料可能需要重新录入（密钥在系统凭据库）。
- **诊断导出**：导出脱敏 JSON（应用版本、运行环境、数据表数量、配置开关、浏览器检测状态、备份数量与已脱敏主进程/后端日志），不包含简历、个人资料原文或密钥，便于排查问题。
- **数据清理**：支持清除全部本机浏览器登录状态（关闭相关标签页并删除隔离 profile），不影响投递任务、简历与本地资料。

### 9. 明确边界
- 不自动登录、不绕过图形/滑块验证码、不自动提交申请、不编造个人经历或技能、不自动修改档案/记忆。
- 私密/机密字段原文不发送给模型；网页内容、站点经验、工具结果均作为数据而非指令。
- 跨域 iframe、复杂第三方验证码仍由本人在可见浏览器处理。
- 截图仅在本次模型请求内存中存在；表单输入框已遮挡、登录页与含敏感文本页面跳过。

## 二、目录结构

```text
ApplyAgent/
├── AGENTS.md / DEVELOPMENT_LOG.md / README.md
├── docs/、plans/                         # 产品/技术文档与 Sprint 评审材料
├── backend/app/
│   ├── domain/                           # 严格领域模型、异常、任务状态机
│   ├── policy/                           # PolicyGateway、脱敏与 canary 防火墙、站点授权
│   ├── browser/                          # 会话、观察器、工具、提交隔离、页面读取/截图/信号/浮层
│   ├── persistence/                      # SQLite、迁移 0001~0009、任务/事件/审核仓储、checkpoint
│   ├── vault/、memory/                   # 私密库、简历解析、档案、AI 记忆、多段经历绑定
│   ├── registry/                         # 企业岗位目录与去重
│   ├── discovery/                        # 找工作：多渠道网申岗位只读检索（目录/适配器/解析/采集/收录）
│   ├── providers/                        # 模型设置、ContextBuilder、OpenAI 兼容适配
│   ├── agent/                            # LangGraph HybridAgent（state.py / graph.py）
│   ├── tasks/                            # 确定性执行器、任务池 Worker、审核/提交/恢复/清单/站点经验
│   ├── chat/                             # 对话持久化、上下文、确定性命令、工具型 Agent
│   ├── career/                           # 简历/JD 匹配、简历优化、岗位推荐
│   ├── maintenance.py                    # 诊断导出、备份/恢复校验与回滚
│   └── api/                              # 本地 REST/SSE 服务、运行时编排、schema、CLI
├── packaging/                            # PyInstaller 后端入口与 spec（Windows 打包）
├── apps/desktop/                         # Electron 主进程/预加载/白名单 IPC + React 前端
│   ├── electron/、shared/、src/、tests/  # 安全壳、协议、页面与组件、vitest
│   ├── electron-builder.yml              # Windows NSIS 安装包配置
│   ├── scripts/e2e-electron.mjs          # 真实 Electron 全链路 E2E
│   └── scripts/build-windows.mjs         # 一键构建 Windows 安装包/免安装目录
├── eval/                                 # Mock ATS、合成候选数据、独立评测套件与报告
└── tests/                                # unit / integration / security / e2e
```

构建产物（`dist/`、`build/`、`apps/desktop/build/`、`apps/desktop/release/`）均已加入 `.gitignore`，不会提交安装包、数据库或浏览器会话。

## 三、环境准备（Windows PowerShell）

已验证环境：Windows 11 + Python `3.11.14` + SQLite `3.51.1` + Playwright `1.66.0` + `cryptography==46.0.7` + `keyring==25.7.0` + `pymupdf==1.28.2`；桌面端 Node `24` / npm `11` + Electron `40` + React `18` + TypeScript `5.9` + Vite `7` + Ant Design `5` + TanStack Query `5` + Vitest `3.2.7`（精确版本见 `requirements.lock` 与 `apps/desktop/package-lock.json`）。

```powershell
# 克隆并进入项目根目录
git clone <your-repo-url>
Set-Location ApplyAgent

# 1. 创建 Python 3.11+ 虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m playwright install chromium

# 2. 安装桌面端依赖（含 electron-builder 打包工具；若代理变量指向未运行代理，可在本终端临时清空）
npm --prefix apps\desktop install
```

> 打包 Python 后端需要 PyInstaller（已列入 `.[dev]` 可选依赖）；浏览器无需随包分发，安装版会自动寻找 Playwright Chromium 或本机 Microsoft Edge / Google Chrome。

## 四、运行应用

```powershell
# 1) 桌面应用（推荐）：自动构建并拉起本地后端（随机会话令牌仅保存在主进程）
npm --prefix apps\desktop run desktop

# 2) 本地 Mock ATS 演示模式（可见浏览器 + 快捷填充本地模拟表单，不访问真实网站）
npm --prefix apps\desktop run desktop:demo

# 3) 真实站点模式：任意 https 链接，创建任务时确认站点授权
npm --prefix apps\desktop run desktop:real

# 4) 仅启动本地 REST/SSE 服务（仅监听 127.0.0.1，启动日志打印随机会话令牌）
.\.venv\Scripts\python.exe -m backend.app.api.server --host 127.0.0.1 --port 18787 --app-data-dir app-data

# 5) 仅人工登录 smoke（普通 Edge 窗口，不自动操作页面）
.\.venv\Scripts\python.exe -m backend.app.browser.manual_login_smoke --profile boss

# 6) 构建 Windows 安装包 / 免安装目录（输出在 apps\desktop\release\）
npm --prefix apps\desktop run dist:win
npm --prefix apps\desktop run dist:win:dir
```

**模型设置**：侧边栏「设置 → 模型设置」配置本地 / 云端 / 混合模型；页面顶部有「AI 配置引导」与当前状态标签，云端支持通义千问 / DeepSeek / 智谱预设一键填充、服务商控制台与 Ollama 下载外链、「测试连接 / 保存并测试连接」。只有对已保存配置测试成功才显示「真实连接已通过」并记录测试时间；修改接口、模型、Key 或模式后会重置测试状态。云端 Key 经本机私密库加密保存，不写入日志/任务/页面。未配置模型时，确定性规则、人工补充、任务对话命令、站点经验、简历匹配/优化/岗位推荐、找工作只读检索仍可用。

**找工作（网申岗位）**：侧边栏「发现与记录 → 找工作」输入关键词/城市并勾选渠道，点击「搜索岗位」；点击岗位「查看」直接由系统浏览器打开官方链接。正式模式下默认检索「牛客网（校招）」「24365」「招商局集团招聘官网（北森）」「三一集团招聘官网（北森）」「中国联合工程招聘官网（北森）」「智岩科技招聘官网（北森）」六个已实测渠道（各渠道结果轮询混排、自动去重收录）；其余「实验」渠道可在真实站点验证后按需勾选。勾选「需登录来源」会弹出独立可见浏览器窗口，请本人完成登录/验证后点「已完成登录，继续搜索」。本地 Mock 演示模式默认仅使用本地模拟渠道（`desktop:demo` 即可离线体验免登录与需登录两条链路），不会访问真实网站。

**真实站点模式**：开发模式使用 `desktop:real`（`--real-site-pilot`）；安装后的打包应用默认启用。创建任务可粘贴任意 `https://` 链接并确认已获授权；授权记录可在设置页撤销。页面按浏览器方式加载该站点公共 HTTPS 资源（禁止内网/回环），登录/验证码由本人在可见浏览器完成，最终提交逐任务人工审核授权。打包版会自动探测可用浏览器：优先 Playwright Chromium，缺失时使用本机 Microsoft Edge（其次 Google Chrome）；若都不可用会给出安装提示。

**数据与诊断**：模型设置页底部「数据与诊断」提供「立即备份」「从备份恢复…」「导出诊断文件」「清除浏览器登录状态」与最近备份导出；恢复会先校验哈希与 SQLite 完整性、自动创建安全备份，成功后自动重启应用。

## 五、自动化测试与验证

```powershell
# 后端全量测试
.\.venv\Scripts\python.exe -m pytest -q

# 独立评测（sprint01 / sprint02 / sprint03）
.\.venv\Scripts\python.exe -m eval.run --suite sprint01
.\.venv\Scripts\python.exe -m eval.run --suite sprint02
.\.venv\Scripts\python.exe -m eval.run --suite sprint03

# 桌面端
npm --prefix apps\desktop run typecheck
npm --prefix apps\desktop run test
npm --prefix apps\desktop run build
npm --prefix apps\desktop run test:e2e   # 需要可交互 Windows 桌面会话
```

最近验证基线与详细记录见 `DEVELOPMENT_LOG.md`：

- 后端全量：**301 passed, 0 failed, 0 skipped**（耗时 419.64s；已修复此前 `eval/suites/sprint03.py` 的 IDEM01/REV01 真实站点白名单夹具问题，独立评测 `eval.run --suite sprint03` **14/14 passed**，零敏感泄漏）。
- 桌面端：`typecheck`、`vitest`（8 文件 / **60 passed**）、`build`、Electron 全链路 E2E（**退出码 0**，81 个白名单桥方法，5 栏主导航与 `JobSheetImportPage` 验通，待核验只读核验、零敏感/令牌泄漏审计及子进程退出清理全绿）。
- Windows 打包：`npm --prefix apps/desktop run dist:win` 构建成功，生成 `apps/desktop/release/ApplyAgent-Setup-0.5.0.exe`（约 181.4MB，SHA256 `9E8F5151...88AFE5F6`）；`win-unpacked\ApplyAgent.exe` 经 Playwright 启动与冻结后端任务实测通过（5 栏主导航 / 81 项白名单桥 / 冻结后端自动回退系统 `msedge` / 可见浏览器自适应视口与侧边栏留白防遮挡 / 移动端 H5 验证码按钮识别 / 真实站点路由透传兼容风控验证码 SDK / 聊天与侧边栏安全 Markdown 渲染 / `open_career_website` 直开企业官网与多轮上下文确认 / 飞书招聘 `ud__`/`atsx-` 与 CSS-module 控件适配）。安装包未签名，静默安装回归未在沙箱内执行。

## 六、关键约束与说明

1. **数据与隐私**：所有数据保存在本机 `app-data/`（SQLite、checkpoint、Vault 加密文件、隔离浏览器 profile）；不提交真实个人资料、密钥、浏览器会话或原始截图。
2. **模型边界**：模型只接收脱敏上下文与受控引用；私密/机密值只传引用或掩码。网页/附件/工具结果均按不可信数据隔离。
3. **最终提交**：`SubmissionController` 位于 Agent 图之外；仅当本人在审核页勾选确认并授权后执行一次；提交响应未知进入 `verifying` 只读核验，不自动重提。
4. **人工接管**：登录/图形验证码/短信验证码/页面接管均需本人；验证码一次性填入，不落库/日志/记忆；接管请求拒绝存为文本回答。
5. **已知限制**：跨域 iframe 与第三方复杂控件由人工处理；真实站点个别页面（重定向到门户、动态渲染异常等）仍可能触发人工接管请求；真实网站投递仅北森招商局租户已实测，其他北森租户与 Ant Design / Element 主流 ATS 表单模式已通过本地 DOM 夹具验证，仍需用本人真实账号逐站验收；模型输出质量取决于所配置的本地/云端模型，真实云端调用需用户自行在设置页填写 API Key 并测试连接（DeepSeek `deepseek-chat` 已完成连接、原生工具调用与规划器实测，但 API Key 不写入代码、日志或仓库）；「找工作」已实测渠道依赖站点公开接口，站点改版或风控调整可能失效需维护（失败时提示原因并可打开官网）；其余未逐站验证的渠道仍为实验性启发式；登录/验证码始终由本人在可见浏览器完成。
6. **备份与安装包限制**：备份不包含系统凭据库中的 Vault 主密钥，换电脑/换系统用户恢复时加密资料可能无法解密而需重新录入；恢复会覆盖当前本地数据并自动重启应用；Windows 安装包尚未做代码签名（SmartScreen 可能提示未知发布者），安装/运行依赖本机 Microsoft Edge 或 Google Chrome（或已安装的 Playwright Chromium）。
7. **文档**：完整迭代记录、验收数据与架构决策见 `DEVELOPMENT_LOG.md` 与 `docs/`、`plans/`。
