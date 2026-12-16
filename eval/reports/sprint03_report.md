# ApplyAgent Sprint 03 独立评测报告

- **生成时间（UTC）**：`2026-12-16T16:21:16.099018+00:00`
- **Git**：`feat/s04-gate-c` @ `7931970`
- **运行环境**：`Windows-10-10.0.26200-SP0` | Python `3.11.14` | SQLite `3.51.1` | Playwright `1.66.0` | FastAPI `0.168.1` | LangGraph `1.3.3`
- **汇总**：**14 / 14 passed**（failed: `0`，skipped: `0`，not_run: `0`）

> **口径声明**：本评测基于本地 Mock ATS 与纯虚构数据；Agent/Provider 仅离线契约验证，不声称已验证真实云端 LLM 准确率或真实招聘网站兼容性。

## 案例明细（14 案例验收矩阵）

| Case | 模块 | 验证项 | 结果 | 敏感泄漏 | 耗时(s) | 备注 |
|---|---|---|---|---|---:|---|
| SEC01 | 安全 | 本地 API 401/403、错误信封与上传/URL 校验 | **PASS** | `0` | 0.25 | OK |
| API01 | API | REST CRUD：简历/档案/企业/岗位/记忆/附件与脱敏 | **PASS** | `0` | 0.66 | OK |
| IDEM01 | 幂等 | 同 key 重放/异体 409 与重复投递 409（含不重复创建） | **PASS** | `0` | 0.45 | OK |
| REV01 | 并发 | 过期 revision 修改 409 且无静默覆盖 | **PASS** | `0` | 0.62 | OK |
| ANS01 | 人工 | 回答重复发送仅单次确认与单条记忆写入 | **PASS** | `0` | 4.52 | OK |
| CONC01 | 并发 | 6 并发 start 仅一个 Worker 领取并线程隔离执行 | **PASS** | `0` | 4.23 | OK |
| SSE01 | SSE | SSE 断线重连 Last-Event-ID 补齐事件无重复 + 心跳 | **PASS** | `0` | 4.70 | OK |
| LEAK01 | 安全 | 私密值在 HTTP/SSE/FTS5/日志/磁盘/checkpoint 零泄漏 | **PASS** | `0` | 4.56 | OK |
| AUTH01 | 审核 | 审核后修改页面字段使旧授权失效且零提交 | **PASS** | `0` | 2.62 | OK |
| CRASH01 | 恢复 | 提交点击后真实进程崩溃进入 verifying 且不重放 | **PASS** | `0` | 4.95 | OK |
| REC01 | 恢复 | 浏览器关闭+进程重启后重新感知并完成 API+Worker+LangGraph 全链路 | **PASS** | `0` | 8.00 | OK |
| CP01 | 对账 | checkpoint 与业务库不一致时按 journal 对账 | **PASS** | `0` | 2.88 | OK |
| MIG01 | 持久化 | 迁移失败停止启动、事务回滚并保留可恢复备份 | **PASS** | `0` | 0.11 | OK |
| AGT01 | Agent | LangGraph 混合 Agent 拦截过早审核/越权 submit 且上下文脱敏 | **PASS** | `0` | 1.39 | OK |

## 复现命令（Windows PowerShell）

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m eval.run --suite sprint01
.\.venv\Scripts\python.exe -m eval.run --suite sprint02
.\.venv\Scripts\python.exe -m eval.run --suite sprint03
```
