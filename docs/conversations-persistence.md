# 会话持久化与历史管理验证记录（W02 / Issue #3）

本文件记录 W02 `#3` 会话持久化与历史管理的实际验证命令、真实结果、复验中的抖动现象、未测项与范围边界。记录来自本机 `railmind` 环境（Python 3.11.18）与 Windows Edge/Playwright；未调用 DeepSeek 或任何在线铁路 API，未读取 `.env` 发起请求。

## 1. 交付范围与边界

- 迁移 `0002_conversation_state_runs`：`conversation_states`（每会话一份 focus/slots/summary/result_refs/revision）与 `agent_runs`（`PENDING` 初始执行记录）。
- 会话 REST：列出/按标题 `q` 搜索、创建、详情（含只读 `state`）、按标题重命名、删除（204，仅清理该会话私有消息/状态/执行）、按顺序读取消息、提交消息（`client_message_id` 幂等，同 ID 同内容返回原 `message_id`/`run_id`，不同内容 409）。并发唯一约束冲突后的两轮重试归属 `conversation.service.submit_message_with_retry`，API 层只做参数校验、用例调用、错误转换和响应序列化；服务层返回独立 DTO，不向 API 暴露 SQLAlchemy ORM 对象。
- 详情 `state` 只读返回 `focus`、`slots`、`summary`、`result_refs`、`revision`；新会话为空，不同会话严格隔离，删除会话后状态一并删除。未新增任何写状态端点。
- 正式入口按 Asia/Shanghai 日期分组：`今天`、`昨天`、`2～7 个日历日前` 属于 `过去七天`；超过 7 天的会话不进入默认分组侧栏，但仍可由后端搜索 `q` 返回并在搜索弹窗中打开访问。
- `#3` 当前只持久化用户消息（`messages.role = user`）并创建 `PENDING` 执行记录；**助手流式回复、执行结果、行程/画布事实的落库属于后续 `#4`/W03 范围，本次未交付、未声称已交付**。正式运行打开已有会话只按 `GET /api/conversations/{id}/messages` 的持久化消息恢复显示用户问题，并显示「助手回复尚未持久化，将在后续版本接入」提示，不再用 `respond()` 重放或臆造助手回复/引用/行程/画布；离线 `file://` 原型行为保持不变。
- 全局 422 错误体恢复为 W01 统一中文错误本（`code/message/retryable/request_id`，文案 `请求参数不合法`，不泄露字段细节）；会话 API 仍返回 422/`VALIDATION_ERROR` 且不泄密。

## 2. 本轮最终实际验证命令与结果（2026-12-20）

所有命令在独立工作树 `wt-w02-review`（分支 `codex/w02-review-fixes`，起点 `5b6769b`）执行；执行前已运行 `npm run build` 生成 `frontend/dist`。

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests`（`backend`） | `All checks passed!` |
| `python -m mypy app`（`backend`） | `Success: no issues found in 34 source files` |
| `python -m pytest -q`（`backend`） | `119 passed, 1 warning in 133.93s`（单测/HTTPX/启动脚本；警告为既有 Starlette httpx 弃用提示） |
| `ruff check --config backend/pyproject.toml experiments/nlp experiments/railway` | `All checks passed!` |
| `python -m pytest experiments/nlp/tests -q` | `66 passed in 9.57s` |
| `python -m pytest experiments/railway/tests -q` | `31 passed in 0.34s` |
| `python experiments/nlp/run_e0.py --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e0 --seed 20261220` | 真实重跑成功：意图宏 F1 `0.9224`、集合完全匹配 `0.8179`、严格实体 micro F1 `0.8462`、样本 `379`；分组 35/45/152 与原报告一致（产物在本地忽略目录，不提交） |
| `npm run lint`（`frontend`） | 通过（无输出错误） |
| `npx tsc --noEmit`（`frontend`） | 通过 |
| `npm test`（`frontend`） | `2` 个测试文件、`10` 个用例通过 |
| `npm run build`（`frontend`） | 通过（含 `tsc`、Vite 生产构建与预览页复制；仅有既有依赖 `"use client"` 忽略警告） |
| `python frontend/tests/conversations.py` | 退出码 0；输出 `OK: conversations formal service, empty state, auto title, Asia/Shanghai grouping (hidden >7d), server search, rename, delete, persisted-only restore without fabricated replies, read-only state isolation, unknown id 404` |
| `python frontend/tests/preview.py` | 退出码 0（首页离线、12 照片、5 视口等） |
| `python frontend/tests/chat.py` | 退出码 0（6 对话场景/版本/阅读/重试/滚动等） |
| `python frontend/tests/planner.py` | 退出码 0 |
| `python frontend/tests/comparison.py` | 退出码 0 |
| `python frontend/tests/trips.py` | 退出码 0（单独重跑） |
| `python frontend/tests/studio.py` | 退出码 0 |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check.ps1`（最终全量） | **退出码 0**，`检查结果：全部已执行检查通过`；17 项全部通过（Ruff/mypy/pytest/实验检查/ESLint/TS/Vitest/Build/6 套既有 Playwright/会话 Edge） |

## 3. 复验中出现的已知抖动（如实记录，未改基准、未削弱检查）

- 多次全量 `check.ps1` 过程中观察到既有视觉回归的 PNG 字节级抖动与 Edge 时序抖动，属于既有测试的已知现象，并非本次页面布局改动：
  1. 一次全量 `check.ps1` 中 `trips.py` 失败：`trips-C.png` 实际与基准差异集中在 `.trBanner` 圆角抗锯齿的 276 个像素（最大通道差 6），实际 PNG 909221 字节、基准 909220 字节（SHA-256 前缀实际 `4677a101c8ed0ff5` vs 基准 `d63c056086e629cf`）。随后单独重跑 `trips.py` 连续重跑：一次仍为上述抖动，随后两次连续通过并与基准字节完全一致。
  2. 另一次全量 `check.ps1` 中 `preview.py` 首页截图字节不一致、`chat.py` 在滚动检查处等待「回到最新消息」超时；单独重跑 `preview.py` 与 `chat.py` 均立即通过。
  3. 最终一次完整 `scripts/check.ps1` 中全部 6 套既有 Playwright /会话 Edge 均一次通过，退出码 0。
- 所有视觉基准文件均未修改；未跳过或弱化任何检查项。

## 4. 未测项与后续边界

- 助手流式回复、引用、执行事件、行程/画布事实的持久化与恢复：属 `#4`/W03 等后续票；本轮仅验证「只恢复已持久化用户消息、不伪造助手答案」。
- 会话状态写入 UI/REST 端点：`#3` 不新增写状态端点；本轮通过服务层/数据库夹具与 HTTPX/Edge 只读核对状态隔离与删除清理。
- 跨进程并发、真实远程数据库与多用户权限：当前为 Windows 本机单用户 SQLite 契约，仅验证单进程并发重复提交与唯一约束冲突重试。
- E0 实验未训练 E1～E3、未接入编排器、未调用外部 API；真实 E0 复跑仅在本地 `data/processed/risawoz` 上核对主指标与分组口径不变。
