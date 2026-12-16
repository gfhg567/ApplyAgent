# Sprint 02 — 私密库、PDF 简历档案、持续记忆与模型适配契约
状态：Completed（Gate A–D 全部验收通过，已合入 `main` 并打标 `v0.2.0-sprint02`）。负责人：用户（产品/技术验收）；Agent：实施与自测。

## 1. 目标与范围
在 Sprint 01 浏览器自动化底座基础上，完成 PRD FR-01/02/03/04(P0)/05 与 TDD 阶段 B 核心能力：
1. 加密私密库（AES-GCM + OS Keyring，keyring 不可用时禁止静默明文降级）。
2. PDF 简历解析（PyMuPDF 文本与页码证据、扫描件识别不编造）与版本化结构化档案（`profile_fields`/`profile_revisions`）。
3. 持续记忆（分类/作用域/有效期/冲突检测/删除联动清理）与 SQLite FTS5 `trigram` 非私密语义检索（ADR-005）。
4. 企业官网目录（FR-04 P0）与岗位导入重复投递检查（FR-05）。
5. 脱敏 `ContextBuilder` 与 `OpenAI-compatible Provider` / `ActionPlan` 判别联合契约（离线 Fake/Replay 验证，不虚报已验证真实 LLM）。

明确不做：桌面端 UI（Electron/React）、完整 REST/SSE、LangGraph 并发运行态、真实招聘网站自动提交、真实个人隐私数据录入。

## 2. Backlog 与依赖
| ID | 任务 | 依赖 | 验收证据 | 状态 |
|---|---|---|---|---|
| S02-01 | 依赖锁定（cryptography/keyring/pymupdf）与 0002 数据库迁移 | 无 | 从 0001 旧库无损备份升级、幂等迁移、8 张新表外键与 FTS5 生效 | Done |
| S02-02 | 加密 Private Vault（AES-GCM + OS Keyring + 加密附件） | 01 | V01/V02：AAD 防篡改、keyring 不可用拒降级、全链路零 canary 明文 | Done |
| S02-03 | PDF 简历解析与版本化档案（FR-01） | 01, 02 | P01/P02/P03：页码证据、扫描件识别、重复导入不覆盖已确认字段 | Done |
| S02-04 | 持续记忆与 FTS5 trigram 检索（FR-03） | 02, 03 | M01–M05：跨任务复用、过期失效、岗位隔离、冲突不静默覆盖、删除清 FTS | Done |
| S02-05 | 执行器接入真实 Vault/Profile/Memory 闭环 | 04, 06 | 跨两岗填表复用长期记忆且薪资/到岗时间隔离 | Done |
| S02-06 | 企业官网目录与岗位去重（FR-04 P0 / FR-05） | 01 | C01/C02：官网目录筛选、重复投递预警、同企不同岗不误合并 | Done |
| S02-07 | 脱敏 ContextBuilder 与 Provider/ActionPlan 契约 | 05 | A01/A02：双向脱敏、预算裁剪、严格 schema 校验、离线 Replay 验通 | Done |
| S02-08 | Sprint 02 安全、记忆与跨任务评测套件 + Sprint 01 回归 | 07 | V/P/M/C/A 全套 + Sprint 01 12 案例全通过 | Done |
| S02-09 | CLI 演示升级、`eval.run --suite sprint02` 与文档同步 | 08 | 独立评测报告、可复现 PowerShell 命令与研发日志 | Done |

## 3. 评审门
Gate A（已批准）→ Gate B（S02-01 ~ S02-04：迁移 + Vault + Profile + Memory 独立通过）→ Gate C（S02-05 ~ S02-07：执行闭环 + 目录去重 + Provider 契约通过）→ Gate D（S02-08 ~ S02-09：全量安全/记忆/Sprint 01 回归与交付评审）。
