# W07 #5 消息编辑、分支与断线恢复验证记录

本文件记录 W07 票 #5（`[T04] 消息编辑、分支与断线恢复`）的范围、实现、协议补充、逐条验收证据、真实检查命令与结果、失败修复和未测项。默认测试不调用真实 DeepSeek、在线铁路 API 或外部付费服务。

- 工作分支：`codex/w07-t04`（起点与集成分支 `codex/railmind-integration`：`beb0279a7780ce416ac7b6f818cc32826d083f3a`）
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w07-t04`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11.18）；Node 24.14.0 / npm 11.9.0；Edge Playwright
- 未修改 `docs/agents/implement-spec.md`、既有截图基准、数据库迁移链（head 仍为 `0006_tool_executions`）或 `frontend/src/Chat.tsx` 的版本/交互/样式。

## 1. 交付范围与边界

实现 #5 要求的行为：

1. 按 Q123 B 持久化编辑、重新生成与重试产生的独立回答版本；版本携带各自后续追问、助手消息反馈与画布快照；切换旧版本只恢复视图，不创建执行、不调用工具、不重放写入，不修改既提交业务。
2. 复制/反馈/重试归属正确版本；反馈持久化到对应版本的助手消息；停止与失败/重试后保留输入草稿与已输出正文。
3. `Last-Event-ID` 只补发其后事件；拒绝跨执行/格式非法游标；前端事件门控拒绝重复序号、旧执行、终态后事件、旧/非法画布更新，并对被拒绝的同执行画布事件推进游标。
4. 缓冲过期通过 `resync.required` 重读执行快照、会话消息与当前分支/计划视图，以快照 `last_sequence` 续订；断线重连不重发原业务 POST；服务重启先核对持久化结果，不自动重放写入。
5. 用受控写工具 handler（`save_trip` 覆盖）与受控会话夹具模拟已提交但回复丢失、丢失终态/重连与重启核对，确认无重复副作用；未实现任何票务表/模拟票务逻辑。

明确未越界：未实现 #20 知识引用生成、#10 E2/E3、#24/W08 画布与后端真实行程同步或其它票；未新增数据库表/列/迁移；未另建执行器，版本执行复用既有 `POST /messages` 同一 `create_user_message_and_run` + `RunManager.start` 标准路径。

## 2. 设计与数据流

### 2.1 后端与持久化（无迁移）

| 文件 | 职责 |
| --- | --- |
| `backend/app/conversation/branching.py` | `BranchLayout`/`BranchGroup`/`BranchVersion` 严格 Pydantic 模型；版本树活动路径遍历、版本查找、祖先版本链、追加追问、画布快照大小/JSON 校验、写保护集合读取；`schema` 以别名兼容存储。 |
| `backend/app/conversation/branch_store.py` | 在既有 `conversation_states.focus` 行上读写版本树与 `write_guarded_run_ids`，不新增表/列。普通消息仅在会话已有分支版本树时追加追问分组。 |
| `backend/app/conversation/branch_service.py` | 当前分支视图（分支树或线性消息实时派生，不写状态）、版本切换（只更新活动位置与离开版本的画布快照）、编辑/重新生成/重试版本提交（幂等、冲突、隐藏目标拒绝、同事务更新版本树并复用消息/执行创建）、反馈更新。 |
| `backend/app/conversation/service.py` | 抽出 `create_user_message_and_run` 供普通消息与版本共用；`submit_message` 支持可选 `canvas`/`write_guard`；新增 `update_message_feedback`。 |
| `backend/app/agent/context_loader.py` | `load_context` 在版本树中按 `run_id` 找到祖先版本链，只向模型送入该分支前缀与当前用户消息（不泄漏被归档的旧追问），并在分支版本来源为 edit/regenerate/retry 或执行在写保护集合时设置 `allow_write_tools=False`。 |
| `backend/app/agent/repository.py` | 重导出 `RunContext`/`load_context`；会话状态持久化保留 `focus` 其它保留键。 |
| `backend/app/agent/tool_registry.py`、`tool_stage.py`、`task_graph.py`、`errors.py` | `AgentContext.allow_write_tools`；任务图静态校验在禁止写重放时返回 `WRITE_REPLAY_FORBIDDEN`，整个任务图在派发前拒绝，写 handler 不会被调用。 |
| `backend/app/api/branching.py` | 新增分支视图/选择/版本提交路由、请求响应模型与错误映射。 |
| `backend/app/api/conversations.py` | 既有消息提交可选字段 `canvas`/`write_guard`；新增反馈 PATCH 路由，复用既有 `MessageResponse` 字段结构。 |
| `backend/app/api/runs.py` | `parse_last_event_id` 严格识别当前执行游标；跨执行、格式非法或越界游标返回 `resync.required`（`invalid_cursor`），不再从 0 重放。 |

数据布局：版本树存入 `conversation_states.focus["conversation_branches"]`（`schema=1`、根版本组、活动位置、各版本的 `user_message_id`/`run_id`/`assistant_message_id`/来源动作/画布快照/后续追问分组）；助手正文、状态与引用仍在 `messages`（`client_message_id="assistant:{run_id}"` 确定性关联），反馈复用 `messages.feedback`（`UP`/`DOWN`/`null`），执行仍在 `agent_runs`。线性会话首次分支时按既有消息实时物化版本链（组 ID 复用原用户消息 ID），不改变现有线性消息接口或修订号语义。单条失败消息的传统重试以 `focus["write_guarded_run_ids"]`（有界最近 128 项）禁止该执行派发写工具。

### 2.2 前端正式入口

| 文件 | 职责 |
| --- | --- |
| `frontend/src/services/branches.ts` | 新分支服务适配：读取分支视图、切换版本、提交 EDIT/REGENERATE/RETRY 版本、PATCH 反馈；`restoreTurnsFromBranchView` 恢复版本位置/数量、助手消息 ID、停止/失败状态、反馈与画布快照字段；`canvasFromTurns/canvasFromView/normalizeCanvasSnapshot` 视图快照辅助。 |
| `frontend/src/services/conversationHistory.ts` | 打开会话改用分支视图恢复；新增版本提交、分支视图读取、版本切换与反馈保存；普通消息提交可选 `canvas`/`writeGuard`。 |
| `frontend/src/services/formalRun.ts` | `branchRequest` 走版本提交并回填版本元数据；消息增量/完成/终态事件维护 `assistantMessageId`；`resync.required` 重读执行快照与消息、调用 `refreshPlan` 重读当前计划后按快照序号续订；断线/丢失终态只重连/收尾不重发原 POST。 |
| `frontend/src/services/runs.ts`、`runErrors.ts` | `RunEventGate` 新增 `canvas.updated` 版本门控（拒绝 `stale_canvas`/`invalid_canvas`）并让同执行被拒画布事件推进游标；错误码映射拆出保持单文件规模。 |
| `frontend/src/main.tsx` | 正式入口接入已验收版本 UI/交互：编辑/重新生成/版本化重试调用版本端点与独立版本；切换版本只请求视图并恢复画布快照；反馈调用持久化端点按版本更新；重试/编辑/重新生成不再清空输入草稿；普通发送与版本提交携带画布快照；传统单条失败重试带 `writeGuard` 并保留草稿。离线 `file://` 原型路径不变。 |

## 3. 新增协议/实现补充（待用户知悉）

以下为向后兼容的 REST/SSE 协议与实现补充，**尚未获得用户明确确认，特此标明待用户知悉**；已同步记录到 `docs/api.md` 与 `docs/database.md`：

- 新端点：`GET /api/conversations/{id}/branches`、`POST /api/conversations/{id}/branches/select`、`POST /api/conversations/{id}/messages/{message_id}/versions`、`PATCH /api/conversations/{id}/messages/{message_id}/feedback`；既有 `GET /messages` 字段集合与 `POST /messages` 响应字段集合保持不变。
- 既有 `POST /api/conversations/{id}/messages` 新增可选请求字段 `canvas`（画布快照 JSON）与 `write_guard`（布尔写保护）。
- `Last-Event-ID` 跨执行/非法格式/越界统一返回 `resync.required`（`reason="invalid_cursor"`）。
- `conversation_states.focus` 新增保留键 `conversation_branches`、`write_guarded_run_ids`（复用既有 JSON 列，无迁移）；反馈复用 `messages.feedback`。
- 版本执行拒绝写工具的错误码 `WRITE_REPLAY_FORBIDDEN`。

## 4. 逐条验收与自动化用例

| 验收标准 | 自动化证据 |
| --- | --- |
| 编辑/重新生成产生独立版本，版本携带后续追问、反馈、画布快照；切换只恢复视图不调用工具/重放/改业务 | `backend/tests/test_branching_versions.py`：完整编辑→新追问→切旧版本（断言消息/模型调用/业务 `slots`/`result_refs`/`summary`/`working_memory` 不变且仅 focus 版本树更新）→切回新版本（画布快照保留）→新版本重新生成（上下文不含旧追问）→隐藏目标 409→幂等与冲突；`frontend/tests/branch_recovery.py`：正式入口编辑/追问/版本箭头切换无新增 POST 或模型调用、刷新恢复版本位置；`frontend/src/services/branches.test.ts` 版本视图与画布恢复字段。 |
| 复制、反馈、重试关联正确版本；停止/失败保留草稿与正文；反馈归属版本消息 | `backend/tests/test_branching_feedback.py`：反馈按助手消息版本隔离、切换保持、清空/校验/404；`frontend/tests/branch_recovery.py`：复制旧版本正文、旧版本 UP/新版本 DOWN 切换及刷新保持、版本化重试（失败后仍重试正确问题且版本数 3）、传统单条失败重试保留草稿、停止保留输入草稿与部分正文且落库 CANCELLED 正文一致；`frontend/src/services/formalRun.test.ts` 停止对账与失败保留。 |
| `Last-Event-ID` 只补发后续；拒绝重复序号、旧执行、旧画布更新 | `backend/tests/test_branching_recovery.py::test_last_event_id_rejects_old_run_or_malformed_cursor_and_replays_tail_only`、`backend/tests/test_runs_events.py` 既有晚订阅/Last-Event-ID 断言；`frontend/src/services/runs.test.ts` 新增 `RunEventGate` 画布版本/非法/旧执行拒绝与事件流跳过旧画布推进游标断言；既有重复序号/旧执行/终态后事件断言保留。 |
| 缓冲过期重读执行、消息、计划后一致续订；断网不重发原 POST；重启先核对结果不重放写入 | `backend/tests/test_branching_recovery.py::test_buffer_overflow_while_running_resyncs_from_snapshot_cursor`（运行中溢出→快照/消息/状态读取→游标续订单终态）；`frontend/src/services/formalRunRecovery.test.ts` 缓冲过期重读执行+消息+计划并携 Last-Event-ID 续订、断线重连仅续订事件、丢失终态按快照收尾且 POST 一次；`frontend/tests/branch_recovery.py` 浏览器拦截首条 SSE 后自动重连完成且业务 POST 仅 1 次；`backend/tests/test_runs_recovery.py` 既有启动收敛；`test_branching_write_guard.py::test_restart_recovery_checks_persisted_result_without_replaying_write`。 |
| 模拟丢失终态与已提交交易回复，无重复副作用 | `backend/tests/test_branching_write_guard.py`：受控 `save_trip` 写 handler 在首次正常执行后，EDIT/REGENERATE/RETRY 与 `write_guard` 重试均被 `WRITE_REPLAY_FORBIDDEN` 阻止；handler 提交后抛异常模拟回复丢失时只调用一次，幂等重放与重新生成不重复；重启恢复不调用 handler；`test_branching_recovery.py` 丢失终态尾部重放仅一个终态且模型调用一次；`frontend/src/services/formalRunRecovery.test.ts` 丢失终态不重发 POST。 |
| 受控依赖、无越界票务、检查与证据 | 全部新增测试使用 `ControlledModel`、`StaticPlanner`、覆盖 handler 与临时 SQLite；未调用外部 API；未新增表/列/迁移；真实命令与结果见下节。 |

新增测试文件：`backend/tests/test_branching_versions.py`（2 项）、`test_branching_feedback.py`（1 项）、`test_branching_write_guard.py`（4 项）、`test_branching_recovery.py`（2 项）；`frontend/src/services/branches.test.ts`（5 项）、`formalRunRecovery.test.ts`（4 项）、`runs.test.ts` 新增 2 项、`formalRun.test.ts` 既有 6 项保留；`frontend/tests/branch_recovery.py` 正式端到端新套件；扩展 `frontend/tests/streaming_mock.py` 受控分支/流式/重试响应（不改变既有触发词行为）。

## 5. 实施中的失败、修复与过程记录

- **TDD 红灯**：先新增后端 4 个测试文件运行定向 `pytest`，7 项失败 1 项通过（新端点 404、旧执行游标从 0 重放、写保护与恢复缺失）；前端新增/扩展测试运行 `vitest`，`branches.ts` 不存在、事件门控未拒绝旧画布、resync 未调用计划刷新、版本提交未接入、断线场景重复增量/未记录助手消息 ID 等失败；随后逐片实现转绿。
- **端点异步启动执行**：版本提交端点初写为同步 `def`，在 TestClient 线程池中调用 `RunManager.start` 触发 `RuntimeError: no running event loop`；改为 `async def`（与既有消息提交一致）后执行正常启动。
- **版本位置校验**：线性单版本选择 `version_position=1` 初次返回 409 而非 422；调整为先定位线性轮次，再对非法位置报 `VALIDATION_ERROR`，缺失目标仍 409。
- **Pydantic `schema` 字段告警**：`BranchLayout.schema` 与 `BaseModel.schema` 冲突；改为 `schema_version` 别名 `schema` 并以 `by_alias=True` 存储/兼容校验，无告警。
- **重试写保护与既有行为兼容**：既有 W03 `streaming.py` 期望单条失败消息传统重试后保留原失败用户消息（`.pendingReply` 1 项）。因此对无版本历史且为最后一轮的失败重试保留“追加新消息”UI 行为，但新增可选 `write_guard` 协议字段与 focus 写保护集合禁止写工具重放；有版本历史或非末尾的失败重试走版本端点 `RETRY`。两路径均保留草稿。
- **草稿保留**：初始版本编辑/重试分支代码清空了输入草稿；移除清空并让传统重试捕获/恢复草稿，同时在端到端用例覆盖版本化重试、传统认证失败重试与停止场景。
- **测试与拆分调整**：新增前端恢复测试曾改写既有 `formalRun.test.ts` 超过 500 行，拆出 `formalRunRecovery.test.ts`；`runs.ts` 拆出 `runErrors.ts`；`main.tsx` 画布辅助移入 `branches.ts`；`repository.py` 拆出 `context_loader.py`，保持源码与测试文件均不超过 500 行与既有公共导出。
- **端到端用例修正（非产品缺陷）**：新分支端到端最初误以为切换回新版本只显示 1 轮，实际新版本已带后续追问应为 2 轮；按 Q123 B 修正断言。正式模式画布尚未由 W08 接入，因此端到端不断言可视化画布人数变化，画布快照持久化/恢复由后端接口与前端单测覆盖（见未测项）。

## 6. 真实检查命令与结果

所有后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe` 执行；前端在 `frontend` 目录执行，并已重新 `npm run build` 生成工作树自己的 `dist`。

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 156 source files` |
| `python -m pytest -q tests/test_branching_versions.py tests/test_branching_feedback.py tests/test_branching_write_guard.py tests/test_branching_recovery.py` | `9 passed in 7.65s` |
| `python -m pytest -q`（全量） | `491 passed in 313.49s (0:05:13)` |
| `npm run lint` | 通过（无错误输出） |
| `npx tsc --noEmit` | 通过（无错误输出） |
| `npm test` | `8` 个测试文件、`46` 个用例通过 |
| `npm run build` | 通过（`dist/index.html` 生成，仅既有依赖 `"use client"` 忽略警告） |
| `python frontend/tests/branch_recovery.py` | 退出码 0；`OK: branch edit/regenerate versions with followups and canvas snapshots, view-only switch, version feedback and copy, refresh restore, versioned retry, disconnect without duplicate POST, stop preserving draft and partial` |
| `python frontend/tests/streaming.py` | 退出码 0；`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| `python frontend/tests/conversations.py` | 退出码 0；`OK: conversations formal service, empty state, auto title, Asia/Shanghai grouping (hidden >7d), server search, rename, delete, persisted-only restore without fabricated replies, read-only state isolation, unknown id 404` |
| `python frontend/tests/chat.py` | 退出码 0；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| `python frontend/tests/planner.py` | 退出码 0；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan` |
| `python frontend/tests/comparison.py` | 退出码 0；`comparison OK` |
| `python frontend/tests/trips.py` | 退出码 0；`Trips OK` |
| `python frontend/tests/studio.py` | 退出码 0；`studio OK` |
| `python frontend/tests/knowledge.py` | 退出码 0；`OK: knowledge formal API + UI categories, search, chunks, keywords, versions, unavailable, empty, retry, layout, offline regression` |
| `python frontend/tests/voice.py` | 退出码 0；`OK: voice recording permission, real waveform and timer, stop transcription fills editable draft without auto-send, voice message source, degraded notice, cancel/draft release, denied/no-device, invalid/error/missing-model preserve draft, page exit releases mic` |
| `python -m ruff check --config backend/pyproject.toml frontend/tests/branch_recovery.py frontend/tests/streaming_mock.py frontend/tests/streaming.py` | `All checks passed!` |
| 行数检查（`backend/app`、`backend/tests`、`frontend/src` 全部 `.py/.ts/.tsx`，排除 `node_modules`） | 无超过 500 行的文件 |

## 7. 未测项与后续边界

- **真实 DeepSeek/在线铁路 API**：未调用、未消耗真实额度；所有模型/工具行为由受控流模型、受控 handler、临时 SQLite 和本机 mock OpenAI 兼容 HTTP 服务验证。
- **票务表与真实交易**：票务表尚未交付；已提交回复丢失与写不重放使用受控 `save_trip` 写 handler，不实现模拟票务、不创建订单/票据。
- **真实浏览器缓冲溢出重同步 UI 演习**：后端集成测试覆盖运行中 512 条缓冲溢出与快照游标续订，前端 Vitest 覆盖 `resync.required` 重读执行/消息/当前计划并续订；未在 Playwright 浏览器中构造超过 512 条事件溢出。浏览器端到端已覆盖首条 SSE 断线自动重连且原业务 POST 仅一次。
- **真实进程重启**：服务重启核对使用 TestClient 夹具 + 预置持久化 `PENDING/RUNNING` 执行与写 handler，验证启动恢复不重放、不重复；未用强杀真实 Uvicorn 进程复演（既有 W03 `test_runs_recovery` 同时覆盖正常 lifespan 关闭保留部分正文）。
- **可视化画布快照切换**：正式入口的真实行程画布同步属 #24/W08 范围，当前正式对话状态下画布仅保存默认上下文快照；分支版本画布快照的独立保存、随版本切换保留与前端恢复字段已由后端接口测试与前端单测覆盖，但未在浏览器中通过真实行程画布编辑验证可视化差异。
- **其它票范围**：#20 知识引用生成、#10 E2/E3、#24/W08 及票务相关票未实现未修改；`docs/agents/implement-spec.md` 与任何 GitHub issue 未修改/关闭；未 push、未合并 main。
- **集成合并复验**：分支提交后按任务要求合并 `codex/railmind-integration` 最新提交（本轮集成分支起点无更新）并复跑受影响检查，结果记录在提交/最终汇报中。
