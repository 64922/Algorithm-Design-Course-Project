# DeepSeek 真实对话与流式响应验证记录（W03 / Issue #4）

本文件记录 W03 `#4` 的实现范围、协议补充、实际验证命令与真实结果、失败与修复、未测项。默认测试与 mock 均使用受控模型或本机本地 mock OpenAI 兼容 HTTP 服务，不消耗外部额度；另见 2.1 节一次性真实连通性验证（2026-12-20 成功，消耗极小真实额度）。

- 工作分支：`codex/w03-t03`
- 起点与集成分支 `codex/railmind-integration` tip：`451b6f0bef23e8a81a728e225f97e1cf8a073a54`（完成任务时集成分支无更新，无需合并）
- 实现提交：`6d3f8aeee034aa6d3f58fad6bfe3d376b73aaa91`
- 运行环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11.18）；前端构建在独立工作树中执行，`frontend/node_modules` 以本机目录联接复用（未提交）。

## 1. 交付范围与边界

### 1.1 后端

- 新增 `backend/app/agent/`：
  - `model.py`：`DeepSeekChatModel` 使用 `openai==3.74.1` 的 `AsyncOpenAI` 流式调用 DeepSeek；只发送标准参数 `model`、`messages`、`stream=True`、`stream_options={"include_usage": true}`；若兼容服务以 400/422 拒绝 `stream_options`，自动回退为不携带该参数重试一次。不传入非标准思考参数，忽略 `reasoning_content`，只消费 `delta.content`。
  - `repository.py`：读取会话上下文（截至当前用户消息的非空 user/assistant 历史）、更新 `last_sequence`、确定性助手消息落库、执行终态更新、启动核对。
  - `manager.py`：`RunManager` 异步执行、事件记录、SSE 订阅、停止、关闭时取消在途执行。`create_app(settings, database=None, chat_model=None)` 支持注入模型，`app.state.run_manager.set_model(...)` 可运行时替换。
  - `events.py`、`state.py`、`errors.py`：事件结构、有界缓冲（默认 512 条）、订阅状态与脱敏错误映射。
- `POST /api/conversations/{id}/messages` 保持 W02 契约：`202` 返回创建时的 `message_id`、`run_id`、`status=PENDING`；同 `client_message_id` 同内容复用原执行，不同内容 `409`。提交后异步启动执行，不阻塞响应。无密钥或失败时不会新增空助手消息。
- 新增统一执行入口：
  - `GET /api/runs/{id}`：返回 `id`、`conversation_id`、`status`、`message_id`（用户消息）、`assistant_message_id`（如有）、`last_sequence`、`started_at`、`finished_at`、`token_usage`、`error_code`、`result`（`{message_id, citations}` 或 `null`）。未知执行 `404`。
  - `GET /api/runs/{id}/events`：FastAPI `StreamingResponse`，`text/event-stream`，每帧包含 `id`（`{run_id}:{sequence}`）、`event`（事件类型）与 `data`（含 `event_id`、`run_id`、`sequence`、`type`、`timestamp`、`payload`）。支持晚订阅回放与 `Last-Event-ID` 增量补发（游标必须为当前执行的 `{run_id}:{sequence}`，跨执行、格式错误、裸序号或越界游标返回 `resync.required`，reason=`invalid_cursor`）。已终态且游标等于最后序号时直接关闭，不重复终态。
  - `POST /api/runs/{id}/cancel`：幂等停止，返回 `{id, status}`；已终态直接返回当前状态；重复停止不新增事件或执行。
- 事件生命周期：
  - `run.started` 后以 `task.started` 表示真实进度，`task_id="answer_generation"`、`tool="deepseek_chat"`、`display_text="生成回复"`；对应 `task.completed`、`task.failed`（附脱敏 `error`）、`task.cancelled`。
  - `message.delta` 携带 `message_id` 与增量 `text`；成功/取消/超时失败（有部分正文时）把正文与 `messages.role="assistant"` 落库，`client_message_id="assistant:{run_id}"`，消息 ID 为确定性 UUID5，`citations=[]`，消息状态为 `COMPLETED`/`CANCELLED`/`FAILED`。`message.completed` 携带最终 `message_id`、`citations`、`status`，且与 delta 指向同一消息；最终数据库正文等于 delta 拼接（取消/失败时等于已生成部分）。
  - 终态恰有一个：`run.completed`、`run.failed`、`run.cancelled`。成功顺序为 `task.completed → message.completed → run.completed`；取消为 `task.cancelled → message.completed（有正文时）→ run.cancelled`；失败为 `task.failed → message.completed（有部分正文时）→ run.failed`。无正文不创建空助手消息。
  - 停止后不再消费新 delta；超时/失败保留输入与已得部分正文；`token_usage` 未知字段写 `null`，不填 `0`，模型标识取流返回的 `model`。未发起模型调用时 `token_usage` 为 `null`。
- 脱敏错误码（中文可诊断，凭据/异常栈/路径不进入响应、事件或日志）：
  - `DEEPSEEK_NOT_CONFIGURED`（不可重试）：尚未配置 DeepSeek 凭据。
  - `DEEPSEEK_AUTH_ERROR`（不可重试）：凭据无效或权限不足。
  - `DEEPSEEK_TIMEOUT`（可重试）：响应超时。
  - `DEEPSEEK_RATE_LIMITED`（可重试）：请求过于频繁。
  - `DEEPSEEK_UNAVAILABLE`（可重试）：网络/服务不可用或未知 SDK 错误。
  - `INTERRUPTED`（可重试）：启动核对遗留未完成执行且无助手结果。
  - 日志仅记录 `run_id` 与错误类型/错误码；测试用捕获日志断言不包含密钥、`Traceback`、`.py` 或本机路径。
- 有界缓冲与重同步：每执行缓冲默认 512 条。缓冲淘汰导致游标之后的事件缺失时，SSE 不再静默跳过，而是发送一条 `resync.required` 通知并关闭本次连接：`event_id="{run_id}:{last_sequence}:resync"`、`sequence=last_sequence`、`payload={reason: "buffer_overflow" | "invalid_cursor" | "buffer_unavailable", last_sequence, status}`。客户端应重新读取 `GET /api/runs/{id}` 与 `GET /api/conversations/{id}/messages`，仍在运行时以快照的 `last_sequence` 作为 `Last-Event-ID` 重新订阅，不再次 POST 原业务消息。前端已在 `services/runs.ts` 识别该事件、`services/formalRun.ts` 重读快照与消息并以新游标续订。
- 启动/关闭恢复：应用 lifespan 启动时把遗留 `PENDING`/`RUNNING` 执行收敛：无助手消息标记 `FAILED`/`INTERRUPTED`；已有助手消息按已有消息状态收敛且不重复创建、不重放模型调用。lifespan 关闭时取消在途执行并尽力保留已生成部分，随后释放数据库。
- 配置与依赖：新增 `DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`，仅允许 `http://`/`https://`）与 `DEEPSEEK_TIMEOUT_SECONDS`（默认 `60` 秒，必须大于 0）。`backend/requirements.txt`、`environment.yml`、`backend/pyproject.toml` 锁定 `openai==3.74.1` 及其传递依赖 `httpcore2==2.18.1`、`httpx2==2.18.1`、`jiter==0.21.0`、`sniffio==1.3.1`、`truststore==0.10.5`；`.env.example` 增加注释示例；`backend/tests/conftest.py` 隔离新增环境变量。

### 1.2 前端

- 新增 `frontend/src/services/runs.ts`：REST 读取执行/停止、SSE 增量解析（跨块、CRLF、注释、多行 `data`）、事件 JSON 校验与 snake_case 转换、按 `runId+sequence` 去重并拒收旧执行/旧序号/终态后事件的 `RunEventGate`、`Last-Event-ID` 自动重连、终态关闭、错误体与流内错误中文映射。
- 新增 `frontend/src/services/formalRun.ts`：正式模式执行流控制（真实 `task.*` 驱动既有 `Progress` 的 `steps`/`step`、`message.delta` 追加、停止、失败重试、`resync.required` 快照重读与对账）。
- `main.tsx` 正式模式发送消息不再调用 demo `respond()`/`planReply()`：创建/复用会话、POST 唯一 `client_message_id`、展示用户消息与真实流式助手内容、多轮复用同一会话上下文；停止调用后端 cancel 并保留正文显示「已停止生成」；失败就地显示中文原因与「重新尝试」（以新消息重发同一问题）；正式模式编辑/重新生成按钮保留并提示暂不支持复杂分支（属 #5）；刷新/打开已有会话按持久化 user/assistant 消息恢复。离线 `file://` 原型路径保持原逻辑与样式。
- `Chat.tsx` 仅做必要扩展：支持自定义中文错误对象就地展示与重试、进度失败判定包含该状态、更新无回复用户消息的 `.pendingReply` 文案为「暂无助手回复，可重新发送问题。」（保留选择器），流式期间有正文即展示回复，避免真实增量被进度占位隐藏。Markdown 继续使用既有 `react-markdown` + `remark-gfm` 的 `skipHtml`，不注入 HTML。
- `conversationHistory.ts` 新增 `submitMessage`/`loadMessages`，移除旧的仅保存用户消息的 `persistMessage`；恢复持久化消息时识别助手完成、取消与失败状态。
- 新增 Playwright 端到端 `frontend/tests/streaming.py`（mock 服务辅助在 `frontend/tests/streaming_mock.py`）：本地 mock OpenAI 兼容服务 + 真实 uvicorn 子进程，覆盖流式展示、进度折叠、多轮上下文、Markdown 与外部 HTML 不执行、停止保留正文、凭据失败诊断与重试、中文输入法/Shift+Enter、上翻停止跟随与刷新恢复。**未加入 `check.ps1`**（由主代理统一整合）。

### 1.3 对既有测试的必要调整

- `backend/tests/test_conversations_messages.py` 的幂等重放断言：首次 POST 仍断言 `status == "PENDING"`；W03 起后台执行会异步推进状态，幂等重放仍断言相同 `message_id`/`run_id`、无新增消息或执行以及异内容 `409`，状态允许为原执行的当前进展（`PENDING`/`RUNNING`/`FAILED`）。未削弱 W02 契约。
- 既有截图基准、`check.ps1`、`frontend/tests/baselines`、`docs/agents/implement-spec.md` 均未修改。

## 2. 实际验证命令与真实结果（2026-12-20）

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests`（`backend`） | `All checks passed!` |
| `python -m mypy app`（`backend`） | `Success: no issues found in 42 source files` |
| `python -m pytest -q`（`backend`） | `142 passed in 144.18s`（含新增 22 项执行/流式/取消/错误/恢复/本地 OpenAI mock 测试，以及既有锁文件、脚本启动与 W02 测试） |
| `npm run lint`（`frontend`） | 通过（无报错输出） |
| `npx tsc --noEmit`（`frontend`） | 通过（无报错输出） |
| `npm test`（`frontend`） | `3` 个测试文件、`20` 个用例通过（含新增 `runs.test.ts` 9 项与恢复助手消息用例） |
| `npm run build`（`frontend`） | 通过（含 `tsc`、Vite 单文件生产构建与预览页复制；仅有既有依赖 `"use client"` 忽略警告） |
| `python frontend/tests/streaming.py` | 退出码 0；输出 `OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| `python frontend/tests/conversations.py` | 退出码 0；输出 `OK: conversations formal service, empty state, auto title, Asia/Shanghai grouping (hidden >7d), server search, rename, delete, persisted-only restore without fabricated replies, read-only state isolation, unknown id 404` |
| `python frontend/tests/chat.py` | 退出码 0；输出 `OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| `python frontend/tests/preview.py` | 退出码 0（`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search`） |
| `python frontend/tests/planner.py` | 退出码 0（`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan`） |
| `python frontend/tests/comparison.py` | 退出码 0（`comparison OK`） |
| `python frontend/tests/trips.py` | 退出码 0（`Trips OK`） |
| `python frontend/tests/studio.py` | 退出码 0（`studio OK`） |
| `ruff check --config backend/pyproject.toml frontend/tests/streaming.py frontend/tests/streaming_mock.py` | `All checks passed!` |
| `ruff check --config backend/pyproject.toml experiments/nlp experiments/railway` | `All checks passed!`（未改动实验范围，仅复核） |

后端新增测试覆盖摘要：

- `test_runs_events.py`：受控流成功事件顺序/递增序号/时间/`event_id`、单个终态、delta 与 `message.completed` 同一消息 ID、数据库正文等于 delta 拼接、`GET /runs` 字段与 `token_usage`/`result`、晚订阅回放、`Last-Event-ID` 增量、多轮上下文、幂等重放不重复执行、`409`、并发重复订阅无重复终态、有界缓冲溢出 `resync.required` 与快照续订、未知执行 `404`/非法 UUID `422`。
- `test_runs_cancel.py`：中途取消保留部分正文并落库、仅一个 `run.cancelled`、取消后不再出现新增量、重复取消幂等、取消前无正文不产生空助手消息、已完成后取消返回 `COMPLETED` 且无新终态。
- `test_runs_errors.py`：缺失密钥 `DEEPSEEK_NOT_CONFIGURED`、无空助手与 `token_usage=null`、超时保留部分正文并给未知 token 字段 `null`、无部分正文失败不创建助手消息、未知异常脱敏（事件与日志均不含密钥/路径/栈）。
- `test_runs_recovery.py`：启动核对遗留 `PENDING`/`RUNNING` 为 `FAILED/INTERRUPTED` 且不重放；已有完成助手消息按已有结果收敛、不重复；关闭 lifespan 取消在途执行并保留部分正文；数据库外已无缓冲的执行 SSE 返回 `resync.required`。
- `test_runs_openai_mock.py`：本机线程启动标准库 `http.server` 模拟 OpenAI 兼容服务，走真实 `AsyncOpenAI` SDK：记录返回模型标识与实际 usage、请求体上下文角色映射、`stream_options` 被拒 400 时回退且 token 未知为 `null`、超时（部分正文保留）、401/429/503/连接中断分别映射为认证/限流/不可用错误并脱敏。

## 2.1 真实 DeepSeek 连通性验证（2026-12-20）

使用本机已被忽略的 `.env` 配置（未在文档、日志或命令输出中打印密钥）通过 `DeepSeekChatModel` 与 `AsyncOpenAI` 发起一次最小真实流式请求，系统指令使用 `SYSTEM_INSTRUCTION`，用户内容为「你好，请用一句话说明你能做什么。」，请求经本机代理访问默认 `https://api.deepseek.com`。真实返回如下（未知字段不填零，本次无未知字段）：

| 项目 | 真实结果 |
| --- | --- |
| 配置模型 / 返回模型标识 | `deepseek-flash` / `deepseek-flash` |
| 是否成功 | 成功，收到 32 个含正文增量块 |
| Token 用量 | `prompt_tokens=112`、`completion_tokens=33`、`total_tokens=145`（模型标识 `deepseek-flash`） |
| 总耗时 | 1.193 秒（客户端计时，含网络与流式接收） |
| 输出 | 仅中文最终答复（46 字符），未输出隐藏推理；标准 OpenAI 兼容流式参数被接受，未触发 `stream_options` 回退 |

- 本次调用消耗了极小真实额度，仅作为一次性连通性与模型/用量记录；默认测试仍全部使用受控流或本地 mock 服务，不消耗外部额度。
- 未单独探测思考模式（未传非标准思考开关）或真实 401/429/503 行为；相关路径仍由本地 mock 覆盖，真实服务错误行为列为未测项。

## 3. 实施中的失败、修复与注意事项

1. 任务说明称 `openai==3.74.1` 已安装到 `railmind` 环境；实测 `import openai` 报 `ModuleNotFoundError`。在 `railmind` 环境执行 `python -m pip install openai==3.74.1` 安装成功（新增 `httpx2`、`httpcore2`、`jiter`、`sniffio`、`truststore`），并同步锁定到三处依赖文件；`test_lockfile.py` 通过。
2. 初始受控流测试断言 POST 返回时模型调用数仍为 0；异步任务可能在响应返回前已启动，因此删除了该过严时序断言，改为验证响应 `status` 为 `PENDING` 且事件/终态完整。
3. 本机 Windows 连接被关闭的本地端口会先触发超时而非立即拒绝，被映射为 `DEEPSEEK_TIMEOUT`；网络不可用测试改用 mock 服务主动断开连接以验证 `APIConnectionError → DEEPSEEK_UNAVAILABLE`，超时场景单独由延迟响应验证 `DEEPSEEK_TIMEOUT`。
4. 独立工作树初始缺少 `frontend/dist`，`test_scripts.py` 启动检查失败；执行 `npm run build` 后后端全量测试 142 项通过（`dist` 为本地忽略产物，未提交）。
5. pytest `caplog` 未捕获 anyio 门户线程内日志；新增 `capture_railmind_logs` 直接在 `railmind` logger 上挂处理器，真实断言日志只含 `run_id` 与异常类型/错误码且不含密钥与路径。
6. Playwright Python 的 `expect` 不接受整型断言，滚动回底验证改用 `page.wait_for_function`。
7. 重构 `main.tsx` → `formalRun.ts`、`manager.py` → `state.py`、拆分 `streaming.py` 与 `streaming_mock.py`，使相关文件均不超过 500 行；重构后重新执行构建与受影响测试，均通过。

## 4. 未测项与后续边界

- **真实 DeepSeek 外部连通性、真实模型标识与真实 Token 用量**：已由主代理于 2026-12-20 完成一次最小真实流式调用并记录在 2.1 节（成功，`deepseek-flash`，112/33/145 tokens）；未做批量真实调用。
- **真实 DeepSeek 思考模式行为与真实错误状态行为**：普通回答按标准 OpenAI 兼容参数流式请求，未传非标准思考开关；真实服务返回的内容未出现隐藏推理，但思考模式及真实 401/429/503 未单独实测，相关兼容路径由本地 mock 覆盖。
- **全量 `scripts/check.ps1`**：按任务要求未修改也未执行，由主代理统一整合 `streaming.py` 与回归检查。
- **浏览器端缓冲溢出重同步 E2E**：后端集成测试覆盖 512 条有界缓冲溢出返回 `resync.required` 与快照续订；前端 Vitest 覆盖 `resync.required` 解析/返回与门控，`formalRun.ts` 已接入重读 `GET /runs` 与消息对账；未在浏览器中构造超过 512 条事件的完整 UI 溢出演习。
- **真实外部 API 的限流/认证服务端行为**：仅用本地 mock OpenAI 兼容服务模拟 401/429/503、超时、断连与 `stream_options` 拒绝；除 2.1 节一次性真实连通性验证外未额外消耗真实 DeepSeek 配额。
- W03 其余票（#9 本地 NLP、#18 知识库）与 `#5` 编辑/分支完整功能不在本票范围，未实现未改动。

## 5. Code-review 修复补充（2026-12-20）

- 分支与提交说明：代码位于集成分支 `codex/railmind-integration`（修复前 HEAD `b900390`），本次修复作为该分支上的后续提交，未 push、未关闭 issue、未重新训练 E1、未改既有截图基准、未改 `docs/agents/implement-spec.md`。
- 后端取消终态与状态回收（`backend/app/agent/manager.py`）：
  - `RunManager` 新增可配置 `cancel_grace_seconds`（默认 5.0）与 `max_states`（默认 128）。
  - `cancel()` 超时后取消任务并 `await gather` 等待收尾；`_execute` 外层处理 `asyncio.CancelledError`：状态未终态时补发 `task.cancelled`（带 task payload）、保留已累积正文落库、有正文时发 `message.completed`、最后发唯一 `run.cancelled` 终态（payload 含 `status` 与 `assistant_message_id` 如有）；状态已 done 则直接放弃并向上抛出，避免重复终态；正常取消分支的 `run.cancelled` 也附 `assistant_message_id`。
  - `_close_stream` 对挂起且忽略取消的 `aclose` 采用有界等待与取消清理，避免流关闭卡住取消收尾；内层异常处理先 `except RunGone: raise`，不再把已删除执行的 `RunGone` 当模型故障吞掉或记日志。
  - 执行终态后按插入顺序淘汰已完成且无活跃订阅者的最旧状态，保持 `_states` 有界且不影响正在执行的 run 与订阅；被淘汰执行的迟到订阅按既有 API 返回 `resync.required`（`reason="buffer_unavailable"`）。
- 前端停止/对账/进度（`frontend/src/services/formalRun.ts`）：
  - `handleRunEvent` 在 `message.delta` 不再因 `run.stopping` 丢弃已生成增量，并记录 `assistantMessageId`。
  - `requestCancel` 返回 `CANCELLED` 时读取快照并 `reconcilePersistedText` 后再 abort/收尾，网络失败保留当前文本并收尾不阻塞；非终态返回时读取快照，若快照已终态则按快照收尾，否则保持当前流等待 SSE 终态。
  - `followFormalRun` 在收到终态且 `run.stopping || run.needsReconcile` 时重读快照并对账该 turn 的助手正文。
  - `finalizeRunTurn` 仅 `completed` 时把进度完成数记为全部步骤，取消/失败记为 `0`，使既有 Progress 显示“已停止/执行中断”而非“已完成”。
  - 新增 `frontend/src/services/formalRun.test.ts` 覆盖上述行为；`frontend/tests/streaming.py` 停止场景断言进度显示“已停止”且不显示“已完成”，并校验 UI 正文与持久化 assistant 消息 `content` 一致。
- 本次修复后真实验证（同一 `railmind` 环境）：
  - 后端 `python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 51 source files`。
  - 后端定向 `pytest tests/test_runs_events.py tests/test_runs_cancel.py tests/test_runs_errors.py tests/test_runs_recovery.py tests/test_runs_openai_mock.py tests/test_health.py -q` → `28 passed in 18.98s`（含新增取消超时挂起 `aclose` 与 `max_states` 淘汰用例）。
  - 后端全量 `python -m pytest -q` → `176 passed in 219.07s (0:03:39)`。
  - 前端 `npm run lint`、`npx tsc --noEmit` 通过；`npm test` → `Test Files 5 passed (5)`、`Tests 29 passed (29)`；`npm run build` 成功（`dist/index.html 7,353.76 kB`，仅既有依赖 `"use client"` 忽略警告）。
  - Playwright `python frontend/tests/streaming.py` → 退出码 0，输出与第 2 节相同的 `OK: streaming ... refresh restore`（含停止后正文与落库一致及进度不误显完成断言）。
  - 实验 `python -m pytest experiments/nlp/tests -q` → `93 passed in 49.48s`；`python -m ruff check --config backend/pyproject.toml experiments/nlp` → `All checks passed!`。
  - `ruff check --config backend/pyproject.toml frontend/tests/streaming.py frontend/tests/streaming_mock.py frontend/tests/knowledge.py` → `All checks passed!`。
- 未变事项：普通测试与 mock 不消耗外部额度；仅 2.1 节记录的一次性真实调用消耗极小真实额度。思考模式与真实 401/429/503 行为仍未单独实测。
