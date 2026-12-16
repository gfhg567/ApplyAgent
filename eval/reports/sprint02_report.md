# ApplyAgent Sprint 02 独立评测报告

- **生成时间（UTC）**：`2026-12-16T13:07:22.854897+00:00`
- **Git**：`feat/s03-gate-c` @ `812e84c`
- **运行环境**：`Windows-10-10.0.26200-SP0` | Python `3.11.14` | SQLite `3.51.1` | Playwright `1.66.0` | cryptography `46.0.7` | pymupdf `1.28.2`
- **汇总**：**15 / 15 passed**（failed: `0`，skipped: `0`，not_run: `0`）

> **口径声明**：本评测基于本地 Mock ATS 与纯虚构数据；模型契约（A01/A02）仅离线验证，不声称已验证真实云端 LLM 准确率或真实招聘网站兼容性。

## 案例明细（15/15 验收矩阵）

| Case | 模块 | 验证项 | 结果 | 敏感泄漏 | 耗时(s) | 备注 |
|---|---|---|---|---|---:|---|
| V01 | Vault | AES-GCM 独立 nonce、AAD 防篡改、OS Keyring 与零明文落盘 | **PASS** | `0` | 0.47 | OK |
| V02 | Vault | OS Keyring 不可用返回 VAULT_UNAVAILABLE 且严禁明文降级 | **PASS** | `0` | 0.06 | OK |
| P01 | Profile | PyMuPDF 文本简历解析含页码证据、多段教育与未知日期不编造 | **PASS** | `0` | 0.47 | OK |
| P02 | Profile | 纯扫描件 PDF 识别为 needs_manual_input 且不编造字段 | **PASS** | `0` | 0.08 | OK |
| P03 | Profile | 重复导入幂等且产出差异预览，不覆盖用户已确认字段 | **PASS** | `0` | 0.47 | OK |
| M01 | Memory | 跨任务复用已确认且有效记忆 | **PASS** | `0` | 0.02 | OK |
| M02 | Memory | 动态事实超过 expires_at 后失效不再误复用 | **PASS** | `0` | 0.02 | OK |
| M03 | Memory | 岗位作用域隔离（不同岗位薪资互不污染） | **PASS** | `0` | 0.05 | OK |
| M04 | Memory | 冲突不静默覆盖且拒绝网页注入与密码/验证码写入 | **PASS** | `0` | 0.03 | OK |
| M05 | Memory | FTS5 trigram 中文检索、私密不入索引及删除联动清索引/失效审核 | **PASS** | `0` | 0.12 | OK |
| C01 | Registry | 企业官网目录筛选、追踪参数清理、失效标记与内网链接拦截 | **PASS** | `0` | 0.03 | OK |
| C02 | Registry | 岗位去重预警（DUPLICATE_APPLICATION）且同企不同岗不误合并 | **PASS** | `0` | 0.03 | OK |
| A01 | ProviderContract | ContextBuilder 双向脱敏、预算裁剪与出站 canary 防火墙（离线） | **PASS** | `0` | 0.00 | OK |
| A02 | ProviderContract | ActionPlan 禁 submit、schema 重试与独立 ready_for_review 门禁（离线） | **PASS** | `0` | 0.00 | OK |
| REG-S01 | E2E+Audit | 真实浏览器双岗闭环（PDF→Vault→跨岗记忆复用→岗位隔离→全盘 canary 零泄漏） | **PASS** | `0` | 11.48 | OK |

## 复现命令（Windows PowerShell）

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m eval.run --suite sprint01
.\.venv\Scripts\python.exe -m eval.run --suite sprint02
```
