# ApplyAgent — 本地优先个人 AI 网申助手

面向中国大陆校招与实习的本地优先求职 Agent：**一次录入，持续记忆，跨网站复用；用户掌控事实、隐私及最终提交**。

- 本地 FastAPI + SQLite + Playwright 共享浏览器，所有数据保存在本机。
- 任意已授权的 `https://` 招聘网站均可创建投递任务；AI 负责理解表单、填写、翻页与处理页面变化。
- 登录、图形/滑块验证码、最终提交必须由本人完成；助手绝不绕过验证码、不自动提交、不编造个人经历。
- 网页内容、附件内容、模型工具结果均视为**不可信数据**，不是指令。

## 一、已实现功能总览

### 1. 浏览器自动化与安全底座
- **共享 Chromium 多标签并发**：线程隔离的浏览器事件循环 + 每任务独立标签页；同站点任务串行、允许并发配置；任务在 `waiting_human` / `review` / `paused` 时释放执行槽位并保留页面现场。
- **安全策略网关 `PolicyGateway`**：默认拒绝、精确 origin 白名单、真实站点按授权 origin 放行公共 HTTPS 子资源、拦截跨域重定向与危险上传；普通点击严格禁止提交类控件，最终提交只存在于独立的 `SubmissionController` / `IsolatedSubmitter`。
- **可靠执行**：版本化 `observation_id` 过期检测、DOM 指纹校验、填写/选择本地回读验证、动作日志先记意图后记结果、SQLite WAL + 乐观锁 `revision`、10 态任务状态机、跨库 checkpoint 对账与启动恢复。
- **本地 Mock ATS 与独立评测**：普通表单、动态 SPA 联动、多步草稿、安全陷阱页、登录/验证码接管页、可展开表单、同源 iframe 表单、门户搜索页、岗位发现列表/详情页（含需登录变体）等；配套单元/集成/安全/E2E 测试。

### 2. 简历、个人档案、加密私密库与持续记忆
- **PDF 简历解析**：PyMuPDF 提取中文文本与页码证据，识别基本信息、教育/实习/项目/获奖等多段经历；纯图片简历提示手动补充，重复导入不覆盖已确认字段。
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
- **只读与收录**：检索结果经 URL 安全校验与文本清洗后去重写入本地岗位库（`source=discovery:<渠道>`），可在「本地岗位库」标签再次查看；不创建投递任务、不自动填表或提交、不绕过登录/验证码。
- **接口**：`GET /api/v1/discovery/sources`、`POST /api/v1/discovery/search`、`GET /api/v1/discovery/jobs`。

### 4. 模型接入与 LangGraph 混合执行 Agent
- **模型设置**：支持未启用 / 本地（Ollama / LM Studio）/ 云端（OpenAI 兼容）/ 本地优先 + 云端兜底，支持连接测试；云端 API Key 经 Private Vault 加密保存。
- **脱敏上下文与防火墙**：`ContextBuilder` 双向脱敏、预算裁剪、出站 canary 防火墙；严格 `ActionPlan` schema 禁止 `submit`、任意脚本与越权操作。
- **LangGraph Hybrid Agent**：确定性字段映射优先，未映射/复杂控件交脱敏模型规划；`interrupt()`/`Command` 管理人工等待与恢复；独立 `verify_ready_for_review` 门禁阻止过早审核；支持多步翻页、Phoenix/Beisen 自定义下拉与地区选择器、自定义单选、文件上传、找回已填草稿并回读核验。
- **真实站点模式**：`--real-site-pilot` 下创建任务时确认站点授权；授权站点记录可查看/撤销；撤销后需重新授权才能创建任务。

### 5. 人工接管、审核与提交闭环
- **登录/验证码人工接管**：登录页、图形验证码由本人在可见浏览器完成后确认；短信验证码可在右侧卡片/网页浮层中由本人输入（仅一次性填入页面，不落库/日志/记忆），支持点击页面「发送验证码」按钮与 60 秒倒计时；验证码页面永不采集输入值的预览/哈希。
- **落地页守卫与 `goto` 恢复**：已登录访问 `/login?goto=...` 被重定向到门户/搜索页时自动跟随同源已授权 `goto` 目标；若仍落在首页/搜索页，不会误判为申请表单进入审核，而是请求人工在可见浏览器中打开正确申请页面后确认。
- **投递清单**：批量粘贴岗位链接创建清单，自动校验/去重/标记无效条目，队列复用任务调度器，支持开始/暂停/跳过/重试/排序与进度展示。
- **提交前审核**：生成脱敏审核清单（字段、附件摘要、页面指纹）；必须本人核对并授权后由独立控制层提交；授权 ≠ 提交成功；响应丢失进入 `verifying` 只读核验且绝不自动重提。

### 6. 桌面端（Electron + React + Ant Design）
- **安全桌面壳**：`app://applyagent` 自定义协议 + 严格 CSP，`contextIsolation + sandbox`、禁用 Node/新窗口/外部导航/权限请求；preload 仅暴露 **70 个白名单业务 IPC 方法**（含找工作检索与校验后的外链打开），主进程严格校验参数并映射固定本地路由，渲染层不持有会话令牌、不直接访问网络。
- **业务页面**：求职工作台、AI 助手、求职规划、找工作、投递任务中心、任务详情、投递清单、人工介入与审核、我的简历、个人档案、AI 记忆、企业岗位、投递记录、模型设置；无占位页。
- **右侧常驻 AI Agent 面板**：任意页面可用，打开任务后按时间线混合展示 Agent 实时动作与任务级对话；待处理请求以卡片直接嵌入对话（登录/验证码/缺失字段/开放题）；网页内 Shadow DOM 浮层在真实站点任务标签页右侧同步展示动作与对话。
- **对话内任务控制**：识别「暂停/继续/取消/重试/查看进度/提交拦截」等确定性指令；提交类请求永久拒绝并提示需本人审核授权。

### 7. AI Agent 工具与智能能力
- **任务对话工具**（JSON ReAct 循环，最多 4 轮工具调用 + 收尾，非法输出安全降级，工具结果统一标记不可信数据）：
  - 任务/清单：`get_task_overview`、`list_review_fields`、`get_task_activity`、`get_current_page`、`get_page_screenshot`、`scroll_page`、`search_profile_memory`、`control_task`（仅暂停/继续/取消/重试，需用户当前消息明确意图，不能提交或审核通过）。
  - 求职规划：`analyze_job_match`、`optimize_resume`、`recommend_jobs`（全局对话与任务对话均可用）。
- **站点经验库**：`site_experiences` 表按 origin 沉淀脱敏表单形态、安全翻页/展开/新增按钮与登录/验证码提示；注入规划器 `[SITE_EXPERIENCE]`、任务对话上下文与概览工具；提供只读接口 `GET /api/v1/site-experiences`。
- **安全展开/新增条目/翻页**：新增 `expand_section` 意图，自动点击「展开更多/查看更多」类安全按钮；当已确认资料存在多段经历时点击「添加教育经历」类安全按钮（每个标签只点一次防循环）；「下一步/下一页/前往审核」沿用安全点击与站点经验沉淀。
- **同源 iframe 表单**：观察器聚合主文档与同源 iframe（跨域/data/about:srcdoc 不读取）的字段/错误/登录提示，定位自动切换到所属 frame；`get_current_page` 同样读取同源 iframe 文本与控件。
- **截图视觉理解**：对话工具 `get_page_screenshot` 在内存中截取视口 JPEG（不落盘），截图前临时模糊遮挡所有输入框/文本域/下拉/可编辑区域；登录/密码页或页面可见文本命中敏感 canary 时跳过；以 OpenAI 兼容多模态消息附给模型，不支持图片输入的模型自动降级文本占位重试；仅文本工具结果不回传 base64。
- **简历/JD 匹配**：基于已确认公开资料与 profile 范围公开记忆的确定性五维评分（技能/岗位方向/教育背景/工作地点/经历亮点），输出命中/缺失关键词及证据字段、差距与建议；内置技能词表与别名归一化（Golang→Go、K8s→Kubernetes、LLM→大模型等）。
- **简历优化建议**：档案模块检查、按优先级排序的优化建议、缺失关键词提示、STAR 逐项提示，以及仅由已确认事实拼接的「自我评价草稿」（仅可复制，不自动写回）。
- **岗位推荐**：对本地企业岗位库逐岗评分排序，输出去重理由、命中关键词、缺口、已有任务标记、画像依据与搜索关键词。

### 8. 明确边界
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
│   └── api/                              # 本地 REST/SSE 服务、运行时编排、schema、CLI
├── apps/desktop/                         # Electron 主进程/预加载/白名单 IPC + React 前端
│   ├── electron/、shared/、src/、tests/  # 安全壳、协议、页面与组件、vitest
│   └── scripts/e2e-electron.mjs          # 真实 Electron 全链路 E2E
├── eval/                                 # Mock ATS、合成候选数据、独立评测套件与报告
└── tests/                                # unit / integration / security / e2e
```

## 三、环境准备（Windows PowerShell）

已验证环境：Windows 11 + Python `3.11.14` + SQLite `3.51.1` + Playwright `1.66.0` + `cryptography==46.0.7` + `keyring==25.7.0` + `pymupdf==1.28.2`；桌面端 Node `24` / npm `11` + Electron `40` + React `18` + TypeScript `5.9` + Vite `7` + Ant Design `5` + TanStack Query `5` + Vitest `3.2.7`（精确版本见 `requirements.lock` 与 `apps/desktop/package-lock.json`）。

```powershell
Set-Location D:\网申助手\ApplyAgent

# 1. Python 虚拟环境与依赖
C:\Users\admin\.conda\envs\torch311\python.exe -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m playwright install chromium

# 2. 桌面端依赖（若代理变量指向未运行代理，仅在本终端临时清空）
npm --prefix apps\desktop install
```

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
```

**模型设置**：侧边栏「设置 → 模型设置」配置本地 / 云端 / 混合模型并测试连接；云端 Key 经本机私密库加密保存，不写入日志/任务/页面。未配置模型时，确定性规则、人工补充、任务对话命令、站点经验、简历匹配/优化/岗位推荐、找工作只读检索仍可用。

**找工作（网申岗位）**：侧边栏「发现与记录 → 找工作」输入关键词/城市并勾选渠道，点击「搜索岗位」；点击岗位「查看」直接由系统浏览器打开官方链接。正式模式下默认检索「牛客网（校招）」「24365」「招商局集团招聘官网（北森）」「三一集团招聘官网（北森）」「中国联合工程招聘官网（北森）」「智岩科技招聘官网（北森）」六个已实测渠道（各渠道结果轮询混排、自动去重收录）；其余「实验」渠道可在真实站点验证后按需勾选。勾选「需登录来源」会弹出独立可见浏览器窗口，请本人完成登录/验证后点「已完成登录，继续搜索」。本地 Mock 演示模式默认仅使用本地模拟渠道（`desktop:demo` 即可离线体验免登录与需登录两条链路），不会访问真实网站。

**真实站点模式**：创建任务可粘贴任意 `https://` 链接并确认已获授权；授权记录可在设置页撤销。页面按浏览器方式加载该站点公共 HTTPS 资源（禁止内网/回环），登录/验证码由本人在可见浏览器完成，最终提交逐任务人工审核授权。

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

- 后端全量：**240 passed, 1 failed**（唯一失败仍为既有历史 `tests/e2e/test_sprint03_eval.py` 中 `.invalid` 域名用例，与本轮改动无关）。
- 桌面端：`typecheck`、`vitest`（55 项）、`build`、Electron E2E（`pass=true`，34 步，桥方法 70 个，无渲染控制台错误）。

## 六、关键约束与说明

1. **数据与隐私**：所有数据保存在本机 `app-data/`（SQLite、checkpoint、Vault 加密文件、隔离浏览器 profile）；不提交真实个人资料、密钥、浏览器会话或原始截图。
2. **模型边界**：模型只接收脱敏上下文与受控引用；私密/机密值只传引用或掩码。网页/附件/工具结果均按不可信数据隔离。
3. **最终提交**：`SubmissionController` 位于 Agent 图之外；仅当本人在审核页勾选确认并授权后执行一次；提交响应未知进入 `verifying` 只读核验，不自动重提。
4. **人工接管**：登录/图形验证码/短信验证码/页面接管均需本人；验证码一次性填入，不落库/日志/记忆；接管请求拒绝存为文本回答。
5. **已知限制**：跨域 iframe 与第三方复杂控件由人工处理；真实站点个别页面（重定向到门户、动态渲染异常等）仍可能触发人工接管请求；模型输出质量取决于所配置的本地/云端模型；「找工作」已实测渠道依赖站点公开接口，站点改版或风控调整可能失效需维护（失败时提示原因并可打开官网）；其余未逐站验证的渠道仍为实验性启发式；登录/验证码始终由本人在可见浏览器完成。
6. **文档**：完整迭代记录、验收数据与架构决策见 `DEVELOPMENT_LOG.md` 与 `docs/`、`plans/`。
