# 单智能体标准执行路径（W05 / Issue #22）

本文件记录 `#22`（[T21] 单智能体标准执行路径）的实现范围、架构、22 项工具注册与可用状态、DAG 调度/取消语义、迁移 0006、事件与脱敏轨迹、真实本地检查结果与未测项。默认测试不访问外部网络、不消耗 DeepSeek 或模拟铁路 API 额度。

- 分支：`codex/w05-t21`，基于集成分支 `codex/railmind-integration` 的 `50ecc95`；实施后合并本地集成分支最新提交 `f826edd`（已含 #19 混合检索与重排）。
- 运行环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）。
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w05-t21`。
- 未新增第二套执行器：所有轮次继续经过 `RunManager._execute` 唯一标准路径。

## 1. 标准执行路径与模块

`POST /api/conversations/{id}/messages` → `RunManager` →：

1. **输入绑定**：沿用既有消息/执行创建与上下文加载（用户原话、会话消息、当前状态 revision）。
2. **语义解析**：沿用 W04 `execute_semantic_stage`；失败/降级仍继续回答；取消语义不变。
3. **状态绑定（最小只读接缝）**：`agent/state_stage.py` 用严格 Pydantic 边界模型读取当前 `conversation_states`（`revision`、`slots`、`focus`、`result_refs`），损坏字段安全降级并记录脱敏日志，不崩溃、不写入状态、不实现 #23 的跨轮槽位合并。`result_refs` 中带 `revision` 的 `plan`/`trip` 引用会在 `build_agent_context` 形成服务端绑定的 `trip_revisions`；非 UUID/非法引用忽略，冲突版本不绑定。确定性规划器只把 `slots`/`focus["last_semantic_parse"]` 中的 `origin`/`destination` 作为本轮缺省路线上下文（例如先查询“武汉到上海”后再说“比较周五周六票价”），本轮解析字段优先。
4. **工具计划/校验/执行**：`agent/tool_stage.py` 调用 `DeterministicToolPlanner`（或注入的 `TaskPlanner`）生成 `TaskGraph`，由 `agent/task_graph.py` + `task_graph_scope.py` 全量静态校验（对象归属按类型隔离上游产出，嵌套 `plan.revision` 等对象版本必须匹配服务端绑定版本，无绑定即拒绝），再由 `agent/tool_scheduler.py` 用 `graphlib.TopologicalSorter` + `asyncio` 调度；调用通过 `asyncio.to_thread` 移出事件循环。
5. **回答生成**：工具结果上下文（有界、脱敏，位于语义标记之前，兼容 W04 `_semantic_payload` 解析）与语义上下文一起进入原 `SYSTEM_INSTRUCTION` 系统消息；无工具时不额外注入。模型仍由原 DeepSeek 流式入口生成回答。
6. **持久化记录**：沿用消息/助手消息/状态保存；`tool_executions` 短事务记录开始、终态与脱敏摘要；SSE 任务事件与数据库轨迹来自同一 `TaskExecutionOutcome` 结构。

新增/修改模块（均在 `backend/app/agent/`）：

| 文件 | 职责 |
| --- | --- |
| `tool_schemas.py` | 22 项工具独立 Pydantic 输入/输出类型；铁路 4 项复用 `app.railway.schemas`，知识 2 项复用 `app.rag.tool_schemas`，其余独立定义，全部 `extra="forbid"` |
| `tool_registry.py` | 22 项白名单、服务端 `AgentContext`/确认上下文、可用性报告、默认服务绑定 |
| `task_graph.py` | 任务/图模型、graphlib 环路与依赖校验、未知字段/工具/不可用/上下文注入拒绝、严格 `${outputs.task_id.a.b}` 引用绑定、对象归属与 revision 校验 |
| `tool_scheduler.py` | 只读限量并发（默认 4）、写任务串行锁、依赖绑定后二次 Pydantic/范围校验、失败只跳过依赖项、取消与晚到结果隔离、事件+轨迹同源 |
| `tool_planner.py` | 确定性规划器：仅从 `ParseResult` + 最小状态绑定生成任务图，不调用额外模型 |
| `state_stage.py` | 只读状态绑定接缝 |
| `tool_context.py` | 有界脱敏工具结果上下文、拒绝计划说明 |
| `tool_stage.py` | 工具阶段编排与异常区分（计划拒绝 / 依赖不可用 `TOOL_DEPENDENCY_UNAVAILABLE` / 非预期失败 `TOOL_EXECUTION_FAILED`），脱敏日志，不新增执行器 |
| `task_graph_scope.py` / `task_errors.py` | 对象按类型授权、上游产出按类型提取、嵌套对象 revision 绑定校验与共享图错误 |
| `execution_store.py` / `models.py` | `tool_executions` ORM、短事务读写、脱敏摘要 `RedactedSummary`（含 `usage`、`error_type`） |
| `manager.py` / `manager_lifecycle.py` / `main.py` | 接入工具阶段；`create_app` 可选注入 `tool_registry`/`tool_planner`/`max_read_concurrency`；`RunManager.tool_executions(run_id)` 与 `RunManager.execution_trace(run_id)` 只读脱敏轨迹；`set_tool_registry` 保留构造时并发配置 |
| `tool_outcome.py` / `primitives.py` | 任务结果结构、事件/错误辅助与共用 UUID 解析 |
| `errors.py` | 新增脱敏工具/图校验错误码（中文消息），含依赖不可用 `TOOL_DEPENDENCY_UNAVAILABLE` |

迁移 0006：`backend/migrations/versions/0006_tool_executions.py`（`down_revision="0005_trips_passengers"`），创建 `tool_executions` 表、`(run_id, task_id)` 唯一约束、`run_id` 索引、`agent_runs.id` 外键 `ON DELETE CASCADE`、状态 CHECK。`migrations/env.py`、`main.py`、`core/startup.py` 均已注册模型；`docs/database.md` 已补充实现说明。

## 2. 22 项工具白名单与可用状态

白名单不含任何直接出票、提交订单、退款、改签或提交交易工具；模型无交易提交权限。未交付能力在注册表中标记 `available=false`、`handler=null`，中文原因含 `TOOL_NOT_AVAILABLE`，图校验在任何派发前拒绝，不伪造成功。

**当前可用（8 项）**：

| 工具 | 权限 | 实现 |
| --- | --- | --- |
| `resolve_station` | 只读 | `RailwayQueryService.resolve_station` |
| `search_trains` | 只读 | `RailwayQueryService.search_trains` |
| `get_train_details` | 只读 | `RailwayQueryService.get_train_details` |
| `check_availability` | 只读 | `RailwayQueryService.check_availability` |
| `plan_trip` | 只读/计算 | `PlanningService.plan_trip`，返回带 `result_set_id` 的 `PlanningResult` |
| `get_trip` | 只读 | 包装 `trips.service.get_trip`；未找到返回 `NO_RESULT`（`data=null`、`error=null`），不恢复其他会话状态 |
| `search_railway_knowledge` | 只读 | #19 `KnowledgeToolService.search_railway_knowledge`；索引缺失/损坏/过期按官方 `UNAVAILABLE` 错误码返回（如 `KNOWLEDGE_INDEX_UNAVAILABLE`），不编造证据 |
| `get_knowledge_source` | 只读 | #19 `KnowledgeToolService.get_knowledge_source`；按片段 ID + 版本回读原文；未核验/未启用拒绝暴露正文 |

**当前不可用（14 项，均带中文原因）**：
`modify_trip`、`compare_trips`、`recommend_trips`、`list_trips`、`save_trip`、`rename_trip`、`copy_trip`、`delete_trip`、`list_orders`、`get_order_details`、`estimate_fee`、`prepare_booking`、`prepare_refund`、`prepare_change`。

- `modify_trip`/`compare_trips`/`recommend_trips` 属后续票，未越界实现；
- `save_trip`/`rename_trip`/`copy_trip`/`delete_trip` 为写工具，当前不可用；调度器对测试注入的可用写工具仍强制串行并校验版本/归属；
- 订单、费用试算与 `prepare_*` 仅准备报价且未交付时不可用，绝不写订单/库存。

## 3. 确定性规划器行为

- `SEARCH_TRAIN`：起讫明确且本轮无冲突时生成单个 `search_trains` 任务；缺日期时按会话当地时间（`ParseResult.session_time` 转 `Asia/Shanghai`）当日作为系统默认，保证“查询武汉到上海车次”可触发查询。缺起讫、冲突、普通对话、澄清轮不派发工具。参数映射使用 W04 规范化字段：`LocationValue`、日期、人数、车型/席别、到发时段（映射为带时区 `departure_after`/`arrival_before`）；转换失败或字段不合法时受控降级为不派发，不崩溃。
- `COMPARE_OPTIONS` 且含 `compare_dates`（≥2 个日期）：从本轮或只读状态绑定取得路线，生成两个（或多个）互不依赖的 `search_trains` 任务并行查询；不调用模型规划任务图。等待全部任务终态后把成功/失败结果一并交给回答生成；单一终态由 `RunManager` 保证。
- `QUERY_POLICY`：`search_railway_knowledge` 可用时生成知识检索任务（`original_query`/`resolved_query` 为本轮原话，`policy_topic` 作为 `conditions` 传入；当前不自动派发 `get_knowledge_source`，证据已含原文，后续 #20 可按证据 ID 调用）。与比较组合时知识任务与两次查票独立并发；知识失败（如索引缺失）仍可交付票价对比。
- 其他意图（交易、订单、行程保存等）不派发未交付能力，不编造结果；模型/检索正文不能直接授权工具或交易。

## 4. DAG 校验、并发、失败与取消

- 静态全量校验在任何派发前完成：唯一 `task_id`、未知字段（Pydantic `extra="forbid"` 与顶层字段检查）、未知工具、不可用工具、重复任务 ID、缺失依赖、环路（`graphlib.TopologicalSorter`/`CycleError`）、未声明依赖引用、非法引用语法、禁止的上下文参数（`conversation_id`/`run_id`/`user_id`/`authorized`/`confirmation`/`source` 等）、越权对象（trip/order/ticket/candidate/option/passenger 不在该对象种类的服务端允许集合/同类型上游产物集合）与失效 `revision`。上游产出 ID 按对象类型严格建模，`trip` ID 不能被冒充为 `candidate`/`ticket` 等跨类型使用；`plan` 嵌套对象校验 `plan.id` 归属与 `plan.revision`，必须匹配服务端绑定的当前版本，未绑定上下文（含仅与 `state_revision` 数字相同的伪造版本）一律以 `REVISION_CONFLICT` 拒绝，不静默接受。
- 依赖引用语法严格为 `${outputs.<task_id>.<字段路径>}`（整串匹配）；上游完成后解析 JSON 路径并再次用下游 Pydantic 输入模型校验，再做按类型范围/版本校验；绑定或校验失败仅标记该任务 `task.failed`（不派发 handler），传递依赖项 `task.skipped`，独立任务继续。
- 只有待所有依赖成功才开始下游；`emit` 发出的事件与 `tool_executions` 记录使用同一终态/耗时/错误结构。独立只读任务由 `asyncio.Semaphore(max_read_concurrency)`（默认 4，可配置）限量并发；写任务由 `asyncio.Lock` 串行并在派发前复核版本。
- 前置任务失败（工具返回 `FAILED`/`UNAVAILABLE`/`CONFLICT` 或 handler 抛异常）只跳过其传递依赖项（`task.skipped` 携带 `task_id`、`tool`、`display_text`、`depends_on`、`blocked_by`、脱敏错误），独立任务结果保留；回答生成收到可用结果 + 失败/跳过/降级信息。
- 取消：`cancel_event` 置位后不再派发等待中的任务；在途任务取消等待并写 `task.cancelled` 与轨迹 `CANCELLED`；等待信号量尚未开始的任务按“停止后不再派发”保持未派发（不写事件或轨迹）；同步线程晚到结果被丢弃，不写事件、不覆盖轨迹、不调用回答模型；由既有 `RunManager` 走唯一 `run.cancelled` 终态。
- 无工具/澄清轮完全保持既有事件序列与 `answer_generation` 任务 payload（`{"task_id":"answer_generation","tool":"deepseek_chat","display_text":"生成回复"}`），不写入 `tool_executions`；`GET /api/runs/{id}` 响应字段集合未改动。

## 5. 事件与脱敏轨迹

- 工具任务事件：`task.started` 携带 `task_id`、`tool`、`display_text`、`depends_on`、`usage`（工具任务无模型 token 时显式为 `null`，不伪造）；`task.completed` 增加实测 `duration_ms`；`task.failed` 增加 `duration_ms`（已派发时）、脱敏 `error{code,message,retryable}` 与可诊断 `error_type`（仅异常类名/`INVALID_OUTPUT`/`DuplicateTaskExecution`）；`task.skipped` 增加 `blocked_by` 与 `DEPENDENCY_FAILED` 错误；`task.cancelled` 增加 `duration_ms`。答案任务 `answer_generation` 的 payload 保持既有字段与无工具轮事件序列不变。
- `tool_executions` 开始/结束均为短事务，不跨工具调用或模型生成持有写事务；路径列：`run_id`、`task_id`、`tool_name`、`depends_on`、`status`、`started_at`、`finished_at`、`redacted_summary`。`redacted_summary` 经 `RedactedSummary` 校验，只含状态、耗时、结果状态、条目数、错误码、异常类名 `error_type`、降级标记、缺失字段、阻塞依赖与 `usage`（缺失为 `null`），不含原始参数、密钥、异常栈或绝对路径。`start_task_execution` 遇唯一约束冲突时记录脱敏日志并返回 `False`，调度器据此使任务明确失败而不派发 handler。
- 工具结果上下文（最多约 6000 字符）只含任务状态、耗时、脱敏错误与有界领域输出，置于语义标记之前；包含失败/跳过/降级说明。实际 token 用量与 `AgentRun.token_usage` 同源：`RunManager.execution_trace(run_id)` 返回该 run 的实际 `token_usage` 与各任务脱敏记录（任务 `usage` 缺失为 `null`，不补零），`RunManager.tool_executions(run_id)` 保持只读任务列表；无用量时字段保持 `null`，不伪造。
- 异常与日志：工具 handler 异常或 `task_obj.result()` 异常均记录脱敏日志（仅 `run_id`/`task_id`/`tool`/错误类名等，不含参数、路径或异常文本），并在摘要与失败事件保留 `error_type`；`tool_stage` 区分计划校验拒绝（`TaskGraphError`）、依赖不可用（`TOOL_DEPENDENCY_UNAVAILABLE`）与非预期失败（`TOOL_EXECUTION_FAILED`），不把数据库读取失败伪装为参数问题。
- `RunManager.tool_executions(run_id)`、`RunManager.execution_trace(run_id)` 与 `execution_store.list_tool_executions` 提供只读脱敏轨迹供测试/后续实验室消费；未新增 REST 字段，避免破坏现有响应断言。
- 删除会话时 `agent_runs` 清理并通过外键级联删除其 `tool_executions`（已由接口测试验证）。

## 6. 自动化测试与真实检查结果

新增测试文件（全部隔离 SQLite + 受控模型/服务，不触网、不消耗额度）：

- `backend/tests/test_tool_registry_graph.py`：22 项白名单与独立严格输入/输出类型、已交付/不可用状态与中文原因、无交易提交工具、未知字段/上下文注入/未知工具/不可用工具/重复 ID/缺依赖/环/非法引用/越权对象/失效版本拒绝。
- `backend/tests/test_tool_scheduler.py`：只读并发上限与确实重叠（障碍同步）、工作线程执行、写任务串行、依赖输出绑定与二次校验失败不派发、部分失败仅跳过传递依赖并保留独立结果、取消后不再派发且晚到结果不覆写事件/轨迹、`tool_executions` 唯一约束与脱敏摘要。
- `backend/tests/test_tool_planner.py`：单任务默认日期、澄清/冲突/普通对话无任务、两日比较任务与只读状态绑定、人数/席别/车型/时段映射、参数转换失败受控降级、知识意图与 `policy_topic` 条件。
- `backend/tests/test_runs_tools.py`（FastAPI TestClient 接口级）：单任务查票进度/回答/轨迹与删除会话级联；比较两日并发查车与单一终态；两轮焦点路线；比较部分失败仍回答；比较+知识检索失败仍给票价对比；索引就绪时知识检索成功与 `get_knowledge_source` 回读；无工具/澄清事件序列兼容；知识索引缺失返回受控失败而非伪造；工具调用期间取消（不派发更多、不调用模型、唯一终态、晚到结果不落库）；拒绝未交付交易准备计划且不写订单/库存。
- `backend/tests/test_tool_bindings.py`：6 项已交付非知识工具实际返回真实领域结果（车站解析、查票、车次详情、余票、规划、读取计划与未找到 `NO_RESULT`）。
- 迁移 head 与表集合同步：更新 `test_database.py`、`test_knowledge_database.py`、`test_railway_schema.py`、`test_trips_schema.py` 中因 0006 迁移变化需要的断言，其他断言未弱化。

真实执行记录（工作目录 `backend`，`C:\Users\33755\anaconda3\envs\railmind\python.exe`）：

| 阶段 | 命令 | 真实结果 |
| --- | --- | --- |
| 合并 #19 前 | `python -m ruff check app tests` | `All checks passed!` |
| 合并 #19 前 | `python -m mypy app` | `Success: no issues found in 116 source files` |
| 合并 #19 前 | `python -m pytest -q`（临时为工作树建立到主工作树 `frontend/node_modules`、`frontend/dist` 的 junction，不提交） | `373 passed in 291.93s (0:04:51)` |
| 合并 #19 后 | `git merge codex/railmind-integration --no-edit`（本地集成分支 `f826edd`） | 无冲突合并成功；`git fetch` 因网络连接超时失败，未拉取远端 |
| 合并 #19 后 | `python -m ruff check app tests` | `All checks passed!` |
| 合并 #19 后 | `python -m mypy app` | `Success: no issues found in 129 source files` |
| 合并 #19 后 | `python -m pytest -q` | `398 passed in 316.49s (0:05:16)`（含既有 W01～W05 测试与 #19/#22 新增测试；前端依赖通过临时 junction 提供，未修改前端源码/基准） |

## 7. 未测项与边界

- **真实 DeepSeek 外部 API**：未调用真实外部模型，只使用受控流模型；工具结果作为系统消息事实数据的真实模型遵循情况未测。
- **真实 BGE 检索模型经对话入口**：索引就绪路径使用 #19 测试假编码器/假重排器与临时索引验证；真实 BGE 模型与真实索引构建结果见 `docs/rag-hybrid-retrieval.md`，未在默认测试中加载权重。索引缺失路径已真实验证返回官方 `KNOWLEDGE_INDEX_UNAVAILABLE` 且不伪造证据。
- **#23 对话状态追踪**：未实现跨轮槽位合并/写入、候选版本消费或指代解析；本票只读使用 `slots`/`focus["last_semantic_parse"]` 作为缺省路线上下文，`revision` 从现有会话状态读取。后续 #23 接管状态更新时需保持 `focus["last_semantic_parse"]` 兼容。
- **未交付 14 项工具与票务交易**：仅注册类型与不可用标记，未实现修改/比较/推荐/订单/费用/交易准备或提交；白名单不存在提交交易工具，无订单/库存写路径。
- **`get_knowledge_source` 自动调度**：仅注册并在测试中直接验证可用；确定性规划器当前不自动派发二跳原文读取（检索证据已含原文），留待 #20 引用与追问接线。
- **前端与完整仓库检查**：未改动 `frontend/`，因此未重跑前端 ESLint/TypeScript/Vitest/Vite 构建/Playwright 视觉回归；`scripts/check.ps1` 的整体前端阶段未在本工作树执行。临时 junction 仅用于让既有后端测试通过，不进入提交。
- **网络操作**：`git fetch` 超时失败；合并使用本地已存在的集成分支最新提交 `f826edd`（主代理通知的 tip），未推送、未合并进集成分支或 main。
- **W05 代码审查修复**：逐项修复、真实测试命令结果与待用户确认项见 `docs/w05-review-fixes.md`；测试文件按职责拆分为 `test_runs_tools.py`、`test_runs_tools_policy_cancel.py`、`test_runs_tools_trace.py`、`test_tool_scheduler.py`、`test_tool_scheduler_failures.py`、`test_tool_scheduler_store.py`、`test_tools_review_hardening.py`（共享 `tools_api_support.py`/`scheduler_test_support.py`），所有生产与测试文件均 ≤500 行。
