# 对话状态追踪与上下文工程验证记录（W06 / Issue #23）

本文件记录 `#23`（[T22] 对话状态追踪与上下文工程）的范围、实现、关键设计、逐条验收对应测试、真实命令结果、失败原因与未测项。默认测试不访问外部网络、不调用真实 DeepSeek 或在线铁路 API、不消耗外部额度。

- 分支：`codex/w06-t22`（起点 `7eb1162cff273fbb522492fd2819e803dcd93c14`，基于集成分支 `codex/railmind-integration`）
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w06-t22`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）
- 未改动 `frontend/`、迁移链、既有截图基准或基线断言；未新增表/列/迁移；未新增第二套执行器。

## 1. 范围与边界

实现内容：

- 展示集合、展示版本、位置与稳定对象 ID 映射；重排生成新版本且旧引用不改指；引用过期标记需重新核验价格和余票。
- 先解析引用，再按对象（计划/乘客/行程段）与字段处理 `SET`、`ADD`、`REMOVE`、`KEEP`、`REFERENCE`；同一轮同一对象同一字段冲突或引用不唯一时先澄清、不写入。
- 槽位优先级：本轮明示 > 确认计划 > 本会话有效要求 > 明示默认；摘要最低且永不覆盖已有事实；单纯咨询不改变当前焦点与槽位，同句只合并明确改动；新会话状态独立、无长期偏好。
- 六类来源上下文构建（系统、会话、任务、行程、工具/候选、知识），默认预算约 13000 Tokens；近 12 轮窗口，超出轮数或预算时滚动摘要；摘要失败保留原文与旧摘要；裁剪优先保护当前输入、约束、证据与待确认信息。
- 工作记忆、会话记忆与持久业务分离；待办操作不会因确认词语、续编、重试、停止或重复提交而自动确认或重放写入。
- 接入单一标准执行路径 `RunManager._execute`：每轮成功完成后在同一事务内更新会话状态与 `focus["last_semantic_parse"]`，保留 W04/W05 既有字段与事件/REST/SSE 契约。

明确未越界：

- 未实现 #17（方案推荐/最小放宽量）、#21（R0～R3 评测）、#20（知识引用生成）或 #5 等其它票。
- 未新增 REST/SSE 字段或写状态端点；状态通过既有 `GET /api/conversations/{id}` 的只读 `state` 可观察。
- 未实现任何交易提交工具或待办执行器；解析/状态追踪只记录待确认操作，不执行写入。

## 2. 实现模块

| 文件 | 职责 |
| --- | --- |
| `backend/app/conversation/display_refs.py` | `DisplayItem`、`DisplayCollection`、`DisplayReference`、`ReferenceResolution` 严格 Pydantic 模型；创建/重排展示集合（升版本、旧映射不变）；按结果集/版本/位置/活动集合/类别解析稳定 ID；过期判断 `requires_revalidation` 与 `check_availability` 提示；多集合歧义返回 `AMBIGUOUS` 需澄清 |
| `backend/app/conversation/state_models.py` | 状态追踪持久化模型（`TrackedSlot`、`WorkingMemory`、`SessionMemory`、`PendingOperation`、`ReferenceBinding`、`ClarificationRequest`、`AppliedChange`、`TrackingOutcome`、`StateEvolution`）与损坏状态安全解析 |
| `backend/app/conversation/reference_resolver.py` | 把语义 `REFERENCE` 更新（含“第二趟/第几套”等隐式序数）解析为展示集合中的稳定对象绑定；不唯一或缺失时生成中文澄清项 |
| `backend/app/conversation/state_tracker.py` | `evolve_conversation_state`：先解析引用，再按对象键与字段合并操作；优先级与摘要保护；多乘客/多行程段独立槽位；单纯咨询保持焦点不变；短答补槽（如政策插问后“九点以后”）归回当前计划；待办暂停/取消但绝不确认或重放；仅镜像无歧义计划级槽位到兼容字段 |
| `backend/app/conversation/state_updates.py` | 从 `state_tracker.py` 拆出的槽位合并、优先级、焦点判定与过期解析辅助；保持 `state_tracker` 公共导出不变 |
| `backend/app/conversation/context_builder.py` | 六类来源 `ContextRequest`/`ContextBundle`；Token 估算（中文按字、其余按 4 字符约 1 Token）；近 12 轮窗口与滚动摘要；摘要失败保原文；超预算裁剪顺序（知识降为最高相关证据 → 工具候选压缩 → 历史滚动摘要 → 摘要压缩 → 证据正文压缩 → 超长输入最后兜底）；知识按意图/主题筛选，恢复规划时不携带无关条款 |
| `backend/app/conversation/context_sections.py` | 从 `context_builder.py` 拆出的常量、Token 估算、六类来源分段组装与渲染辅助；保持 `context_builder` 公共导出不变 |
| `backend/app/agent/manager.py` | 在标准路径回答生成前基于快照与当前语义结果预览状态/行程绑定并构建六类来源上下文；保持工具上下文在语义段之前；成功完成时传递摘要更新；不新增执行路径 |
| `backend/app/agent/context_stage.py` | 从 `manager.py` 拆出的上下文阶段：读取会话快照与绑定行程、预览状态演化并构建六类来源上下文 |
| `backend/app/agent/repository.py` | `load_state_snapshot`、从 `result_refs` 按版本绑定读取已保存计划（`TripContext` 与确认计划事实）；`persist_assistant_message` 在既有事务内合并追踪状态、滚动摘要与 `last_semantic_parse`，`revision` 仍每成功轮次递增一次 |
| `backend/app/agent/tool_stage.py` | 在既有工具阶段结果基础上提取本轮知识检索证据供 `KNOWLEDGE` 来源使用；失败/不可用不伪造证据 |

### 2.1 状态持久化布局（复用既有字段）

- `conversation_states.focus["working_memory"]`：`turn`、`active_focus`、按对象键分组的 `slots`（每项含规范值、来源、优先级、轮次、原话、版本与对象）、`missing_fields`、`next_question_fields`、`pending_operation`、`pending_clarifications`、`reference_bindings`、`revalidation_required`。
- `conversation_states.focus["session_memory"]`：展示记录 `display_collections`（保留各展示版本）与 `active_collection_id`；会话原文仍在 `messages` 表，滚动摘要写入 `conversation_states.summary`。
- 兼容字段：`focus["last_semantic_parse"]` 继续由 W04 契约写入；顶层 `slots` 仅同步无乘客/段限定的计划级槽位供既有规划器消费，多乘客/多段槽位保留在 `working_memory.slots` 不扁平覆盖；`result_refs` 保持既有用途；已保存计划/订单/票据仍仅在各自持久业务表，不复制到会话状态。
- 取消/失败执行：失败且无正文不写会话状态；取消执行仅沿用 W04 持久化有界语义快照，不提交本轮状态追踪变化（避免停止请求提交修改）。

### 2.2 优先级与短答处理

- 新轮次开始时，上一轮 `USER_EXPLICIT` 槽位按“本会话有效要求”参与比较；本轮 `USER_EXPLICIT`（50）> `CONFIRMED_PLAN`（40）> `SESSION_REQUIREMENT`（30）> `EXPLICIT_DEFAULT`/`SYSTEM_DEFAULT`（20）> `CONTEXT`（10）> `SUMMARY`（5）。
- `SUMMARY` 来源永不覆盖已有事实，且持续上下文摘要段明确标记“摘要不能覆盖业务事实”；结构化事实以 `TASK` 来源为准。
- 单纯知识/一般咨询（如 `QUERY_POLICY`、`GENERAL_CHAT` 无计划字段改动、`ESTIMATE_FEE` 等）不修改工作记忆；同句混合意图时跳过 `GLOBAL` 的 `policy_topic` 等非焦点字段，只合并明确改动字段。
- 短答补槽：当前焦点为计划/查询时，语义解析标为 `GLOBAL` 的计划字段（如“九点以后”的 `departure_time_window`）归回计划的对应字段，保留原起讫点与其他槽位。
- 绑定已保存计划时，通过 `result_refs` 中带版本的 `plan/trip` 引用读取计划：`TRIP` 来源包含计划 ID、版本、乘车人、段与偏好；确认计划事实以 `CONFIRMED_PLAN` 参与优先级合并；版本不匹配或计划不存在时不绑定。

### 2.3 展示引用与待办安全

- 每次展示记录 `result_set_id`、`display_version`、位置与稳定 ID；`reorder_display_collection` 仅生成递增新版本，旧版本映射保留，旧绑定引用不随重排改指。
- 过期候选（`expires_at` 已过或 `stale=true`）仍可解析稳定身份，但标记 `stale`/`requires_revalidation` 与复核工具 `check_availability`，上下文明确要求重新核验价格和余票，不把旧价格/余票当有效结果。
- 引用无法唯一确定（多个结果集、无展示集合、位置越界）时产生 `REFERENCE_AMBIGUOUS`/`REFERENCE_NOT_FOUND` 澄清项并写入 `pending_clarifications` 供上下文追问，不写入不明确槽位。
- 待办操作只有 `PENDING`/`PAUSED`/`CANCELLED`/`EXPIRED` 等状态流转：`CONFIRM`/`RESUME_TASK` 保留待办但 `confirmed` 恒为 `false`；`CANCEL` 中“等等/暂停/先不/别办”置 `PAUSED`，其余置 `CANCELLED`；跟踪器没有执行或重放写操作的路径。

## 3. 逐条验收与自动化用例

| 验收标准 | 自动化证据 |
| --- | --- |
| 先解析展示集合、版本、位置和稳定 ID，再按对象与字段处理 SET/ADD/REMOVE/KEEP/REFERENCE；歧义先问，重排不改指 | `tests/test_state_tracking.py`：`test_display_reference_resolves_version_position_stable_id_and_reorder_keeps_old`、`test_display_reference_ambiguity_and_expiry_require_clarification_or_revalidation`、`test_second_train_reference_resolves_from_display_collection_and_exposes_arrival`、`test_set_add_remove_keep_and_reference_operate_per_object_and_field`、`test_same_turn_conflicting_set_requires_clarification_without_writing`；接口层 `test_second_train_resolves_candidate_and_expired_candidate_needs_revalidation`（含无展示集合时澄清） |
| 本轮明示优先于确认计划、有效要求及明示默认，摘要不能覆盖事实；新对话不继承，不建立长期偏好 | `test_state_tracking.py`：`test_priority_explicit_over_plan_over_requirement_over_default_and_summary`、`test_summary_cannot_override_existing_fact`；`test_context_builder.py`：`test_unrelated_knowledge_dropped_when_resuming_and_summary_cannot_override_fact`；接口层 `test_new_conversation_does_not_inherit_focus_summary_or_preferences`、`test_bound_saved_plan_populates_trip_source_and_confirms_plan_facts` |
| 按六类来源构建约 13000 Tokens 上下文，近 12 轮或超预算滚动摘要，失败保原文，优先保护输入、约束、证据与待确认信息 | `test_context_builder.py`：`test_context_builds_six_sources_within_13000_token_budget`、`test_more_than_12_turns_rolls_early_turns_into_summary`、`test_summary_failure_preserves_original_messages_and_previous_summary`、`test_over_budget_trims_history_tools_and_knowledge_but_protects_protected_items`；接口层 `test_over_12_turns_rolls_early_messages_into_persisted_summary`（滚动摘要落库） |
| 区分工作记忆、会话记忆和持久业务，单纯咨询不更新焦点，同句只合并明确改动 | `test_state_tracking.py`：`test_consultation_keeps_focus_and_combined_merges_only_explicit_change`、`test_short_answer_fills_missing_slots_and_new_conversation_is_isolated`；接口层 `test_short_answer_after_policy_consultation_updates_original_trip_time_only`、`test_bound_saved_plan_populates_trip_source_and_confirms_plan_facts` |
| 回放“第二趟几点到”、候选过期、多人多段修改、摘要失败和跨会话隔离，验证不重放写操作 | `test_state_tracking.py`：“第二趟”与过期用例、`test_multi_passenger_multi_segment_updates_do_not_flatten_into_one_slot`、`test_pending_operation_is_not_confirmed_or_replayed_by_resume_confirm_or_cancel`；`test_context_builder.py` 摘要失败用例；接口层 `test_second_train_resolves_candidate_and_expired_candidate_needs_revalidation`、`test_new_conversation_does_not_inherit_focus_summary_or_preferences`、`test_resume_confirm_cancel_duplicate_and_cancel_do_not_replay_write_tools`（含受控写工具监听、确认/续编/重试/暂停/幂等重复提交/取消在途生成） |
| 以用户可观察结果或可复现实验验证，补充自动化用例；使用独立环境运行项目检查，前端变化另跑构建及视觉回归；默认不消耗外部额度；提交验证记录、失败原因和未测项 | 本文件；接口层用例通过 `GET /api/conversations/{id}` 的只读 `state`、`messages`、`runs`、SSE 事件与受控模型收到的系统上下文断言用户可观察行为；无前端改动故未跑前端检查；见第 4～6 节 |

既有回归保留：W04 `focus["last_semantic_parse"]` 持久化断言、W05 工具结果上下文/事件/取消/轨迹/版本绑定断言与既有会话状态隔离测试全部保持通过，未删除既有测试或削弱断言。

新增测试文件（均在 `backend/tests/`）：

- `test_state_tracking.py`（12 项）：引用解析/重排/歧义/过期、五类操作、同轮冲突、优先级、摘要保护、咨询与混合句、多人多段、短答/新会话隔离、待办不重放。
- `test_context_builder.py`（6 项）：六类来源与 13000 预算、12 轮滚动摘要、摘要失败保原文、超预算裁剪与保护项、知识筛选与摘要不覆盖事实、Token 估算。
- `test_state_tracking_integration.py`（6 项）：政策插问后短答补槽、第二趟引用与过期复核与歧义澄清、跨会话隔离、不重放写操作/取消/幂等、超过 12 轮摘要落库、绑定已保存计划与确认计划优先级。

## 4. 真实检查命令与结果

以下命令均在工作目录 `backend` 实际执行，Python 为 `C:\Users\33755\anaconda3\envs\railmind\python.exe`：

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 140 source files` |
| `python -m pytest -q tests/test_state_tracking.py tests/test_context_builder.py tests/test_state_tracking_integration.py` | `24 passed in 6.26s` |
| `python -m pytest -q`（最终全量，最后一次代码改动后） | `436 passed in 315.79s (0:05:15)` |
| 行数检查（`backend/app`、`backend/tests` 全部 `.py`） | 无超过 500 行的文件 |

说明：全量 pytest 通常约 5 分钟；使用既有被忽略的 `frontend/node_modules`、`frontend/dist` 临时 junction 使依赖前端的既有后端用例可运行，未提交任何前端依赖或构建产物。

## 5. 实施过程中的失败与修复（如实记录）

- TDD 红灯阶段：先编写 `test_state_tracking.py` 与 `test_context_builder.py`，首次运行分别因 `app.conversation.state_tracker`、`app.conversation.context_builder` 尚未实现而收集/导入失败；实现后测试通过。
- 操作测试首次失败：`KEEP` 在原槽位不存在时未记录保留操作，补足 `KEEP` 记录语义（且不创建猜测槽位）后通过。
- 上下文预算测试首次失败：预算 900 用例中真实中文证据正文按“中文每字 1 Token”计入后总量 `1228 > 900`；增加“证据正文压缩（保留最高相关证据的 chunk_id/version/引用标识）”裁剪阶段后 `estimated_tokens <= 900` 通过。未放宽预算断言。
- 绑定已保存计划的集成测试首次失败：语义解析对“继续刚才的行程”同时生成 `trip_reference=CURRENT`，在无展示集合时被误判为引用歧义而提前返回，导致确认计划未合并；补充“`trip_reference=CURRENT` 在存在已绑定计划引用时解析为当前计划 ID”后通过。
- 滚动摘要落库集成测试首次失败：测试夹具将历史消息时间设在当前消息之后导致 `load_context` 截止到当前消息时未包含历史；将夹具历史时间移到 1 小时前后通过（测试数据问题，非生产逻辑错误）。
- 最终全量复跑通过。未修改既有基准、截图或弱化既有检查。

## 6. 未测项与待确认/后续集成边界

- **真实 DeepSeek 外部 API**：未调用，只使用受控流模型；真实模型对六类来源上下文与摘要指令的遵循程度未实测。
- **真实 BGE 检索链路**：`KNOWLEDGE` 来源的来源筛选/预算裁剪由单元测试覆盖；`search_railway_knowledge` 结果到知识证据的提取接入既有工具阶段并通过既有离线假编码器/重排器与索引缺失用例复跑，未在默认测试加载真实 BGE 权重。
- **确认操作实际执行**：`#23` 只做状态追踪与上下文工程，不执行模拟购票/改签/退票或待办提交；`CONFIRMED_PLAN` 事实从绑定计划读取参与优先级，但实际交易确认校验与幂等执行属于后续票务/编排票；本次验证只确认“不重放写操作”。
- **持久业务写入联动**：`save_trip`/`modify_trip` 等工具在当前标准执行路径注册表中仍标记未交付，不属 `#23` 范围；因此只读取已绑定计划，不新增计划或订单写路径。
- **前端构建与视觉回归**：未改动 `frontend/`，未运行前端 ESLint/TypeScript/Vitest/Vite 构建/Playwright 视觉回归；`scripts/check.ps1` 完整脚本未在本次执行（已执行其覆盖的后端 Ruff/mypy/pytest 与行数检查）。
- **其它票范围**：#17、#21、#20、#5、#10 等均未实现；`docs/agents/implement-spec.md` 与既有 ADR 未改动。
- **多进程/远程数据库并发**：当前为 Windows 本机单进程 SQLite 契约；未做并发多会话压测。

## 7. 集成合并后的行数治理与复验（合并代理补记）

- 合并 T22 到 `codex/railmind-integration` 后复检发现 4 个 #23 交付文件超过 500 行：`backend/app/conversation/state_tracker.py`（542）、`backend/app/conversation/context_builder.py`（508）、`backend/app/agent/manager.py`（531，含 #23 新增 82 行）、`backend/tests/test_state_tracking.py`（509）。
- 仅做机械拆分，不改变行为、公共导出或断言：`state_tracker.py` → `state_updates.py`；`context_builder.py` → `context_sections.py`；`manager.py` 的上下文构建方法 → `agent/context_stage.py`；测试夹具 `_collection`/`NOW` → `tests/state_tracking_support.py`。
- 拆分后复验（`backend` 目录，同一 conda 环境）：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 143 source files`；`python -m pytest -q tests/test_state_tracking.py tests/test_context_builder.py tests/test_state_tracking_integration.py` → `24 passed in 6.29s`；`python -m pytest -q` → `436 passed in 312.54s (0:05:12)`；`backend/app`、`backend/tests` 全部 `.py` 行数检查无超过 500 行。
- 仓库根复验：`ruff check --config backend/pyproject.toml experiments/nlp experiments/railway experiments/planning experiments/retrieval` → `All checks passed!`；`pytest experiments/retrieval/tests -q` → `20 passed in 53.43s`；`pytest experiments/planning/tests -q` → `2 passed in 2.14s`。

## 8. W06 代码审查修复补记（#23）

本节记录 W06 审查后对 `#23` 的有效问题修复，完整逐项文件、测试与真实命令结果见 [w06-review-fixes.md](w06-review-fixes.md)。

- **展示集合生产写入**：标准工具阶段后由 `agent/tool_state_records.py` 从真实 `plan_trip`（`result_set_id` + Option 稳定 ID）与 `search_trains`（真实 `candidate_id`）结果生成展示集合；仅成功/非取消轮次写入 `focus["session_memory"]`，同结果集新版本递增并保留旧版本；受控 `QuoteData` 提供待确认报价持久化接缝（`prepare_*` 仍未启用，真实交易属后续票）。
- **滚动摘要与预算**：`SessionMemory.summarized_message_count` 持久化已摘要游标，仅摘要新移出 12 轮消息；摘要超长舍弃最旧摘要内容、保留最新消息；摘要失败恢复原文（含预算 `pop(0)` 部分）、不推进游标、保留旧摘要并标 degraded。预算裁剪优先无用历史/工具候选/低相关证据，保护当前输入、约束/待办、最高相关证据正文；保护项仍超预算标 `protected_over_budget` 而不截断。
- **引用/优先级/冲突/证据**：`CURRENT` 按 kind/active collection 过滤并复用统一过期复核，歧义澄清；`trip_reference` 绝不绑定候选；`CONTEXT` 优先级为 10 且上一轮明示降级同步存储 priority（单一来源）；同轮 SET/ADD/REMOVE 冲突澄清不写入且不误伤既有合法序列；知识证据 relevance 由真实 `rerank_score` logistic 归一化，意图/主题来自真实解析与证据字段，失败空结果不伪造。
- 新增/扩展测试：`tests/test_w06_tool_state_records.py`、`test_w06_tool_state_integration.py`、`test_w06_context_rolling.py`、`test_w06_reference_priority_conflicts.py`，并修正 `test_context_builder.py` 恒真/误断言与扩展 `test_state_tracking_integration.py` 第 14/15 轮落库游标；最终全量后端 `482 passed`。
