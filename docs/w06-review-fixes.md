# W06 代码审查修复记录（#23 / #17 / #21）

本次仅修复 W06 集成后两轴代码审查（Standards 与 Spec）发现的全部有效问题，范围限定于 `#23`、`#17`、`#21`。未改已验收前端源码、截图基准、数据库迁移、既有工具注册表白名单或第二套执行路径；未 push、未合入集成分支或 main、未修改/关闭 GitHub issue。

- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w06-review-fixes`
- 分支：`codex/w06-review-fixes`（起点集成分支 `236ea92710f20aeec1f853bffad78cf23883fec4`）
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）
- 未新增数据表/列或迁移；状态、摘要游标与展示记录继续复用 `conversation_states` JSON 字段。

## 1. #23 对话状态追踪与上下文

### 1.1 展示集合进入真实生产路径

- 新增 `backend/app/agent/tool_state_records.py`：在标准工具阶段结束后仅从 `COMPLETED` 且工具 `status=SUCCESS` 的真实结果生成展示集合：
  - `plan_trip`：使用真实 `result_set_id` 与推荐/可行 `Option` 的稳定 `option_id`，字段包含车次、到达/出发时间、价格、耗时、换乘数与段信息；
  - `search_trains`：使用真实 `Train.candidate_id` 作为稳定 ID，字段包含车次、到发时间、席别价格与余量；
  - 过期时间由真实 `queried_at + display_ttl`（默认 30 分钟，`build_tool_state_records(display_ttl=...)` 可配置）给出；失败、空结果或取消不生成；
  - 同一 `result_set_id` 再次展示由 `display_refs.merge_display_collections` 递增 `display_version` 且保留旧版本，`active_collection_id` 指向最新展示。
- `ToolStageOutcome` 携带展示集合与待确认报价；`context_stage` 在本轮上下文预览时合并且 `repository.persist_assistant_message` 仅在 `COMPLETED` 轮次写入 `focus["session_memory"]`；取消/失败不落展示记录，不触发写操作重放。
- 待确认报价通用持久化接缝：`tool_state_records` 严格解析 `prepare_booking/prepare_refund/prepare_change` 返回的真实 `QuoteData`，仅 `status=PENDING` 时写入 `WorkingMemory.pending_operation` 且 `confirmed` 恒为 `false`。当前注册表中 `prepare_*` 仍未启用（不伪造成功），真实交易报价与提交属于后续票务票；测试通过受控注入 handler 的 `PrepareBookingOutput` 验证接缝。
- 测试：
  - `backend/tests/test_w06_tool_state_records.py`：`plan_trip`/`search_trains` 真实输出映射、同结果集版本递增、失败/空结果不生成、受控 Quote 待办不确认；
  - `backend/tests/test_w06_tool_state_integration.py`：不预置 `session_memory`，先通过 API 走真实 `search_trains`，下一轮“第二趟几点到”解析到第 2 个真实车次稳定 ID 并带过期复核标记；取消轮次不落展示；注入 `prepare_booking` 返回后待办以 `confirmed=false` 落库。

### 1.2 滚动摘要游标、失败保护与预算裁剪

- `SessionMemory` 增加 `summarized_message_count`（复用 `conversation_states.focus.session_memory` JSON，无迁移）；`ContextBundle` 增加 `summary_cursor` 与 `over_budget`。`context_builder` 每轮只把游标之后新移出 12 轮窗口的消息并入摘要，`manager`/`repository` 在成功轮次持久化游标。
- `deterministic_summary` 超长时舍弃最旧摘要前缀、优先保留最新移出消息；回调摘要超长用 `bound_summary_text` 保留最新部分。
- 摘要失败：滚动窗口失败恢复完整原文；预算裁剪的 `pop(0)` 部分失败也完整恢复，旧摘要保留，`summary_cursor` 不推进，`summary_failed=True` 且 `degraded=True`。
- 预算裁剪顺序改为：无关历史（可摘要则推进游标，失败恢复原文）→ 压缩重复/冗长工具候选 → 低相关证据裁剪至最高相关证据 → 压缩辅助摘要。移除把证据压到 24 字及截断本轮输入的兜底；最高相关证据正文、当前输入、有效约束、任务与待确认信息完整保留；保护项仍超预算时记录 `protected_over_budget`、`over_budget=True` 与 `degraded=True`，不破坏保护内容。
- 测试：
  - `backend/tests/test_w06_context_rolling.py`：第 13/14/15 轮游标递增且不重复摘要旧消息、摘要超长保留新内容、预算摘要失败恢复被 pop 原文且不推进游标、保护项完整且 `protected_over_budget`、无关历史先于相关证据裁剪；
  - 更新 `backend/tests/test_context_builder.py`：修正恒真断言 `degraded is True or trimmed` 与误断言 `bundle` 的 `policy_bundle` 预算断言，并验证证据正文完整保留；
  - 扩展 `backend/tests/test_state_tracking_integration.py`：第 14、15 轮 API 落库后摘要游标依次为 4、6，旧消息至多出现一次。

### 1.3 `REFERENCE=CURRENT` 引用边界

- `reference_resolver.resolve_reference_update` 的 `CURRENT` 分支改用统一 `resolve_display_reference`：按字段 kind 过滤、尊重 `active_collection_id`、多结果集歧义返回 `AMBIGUOUS` 澄清，并复用统一过期/stale/`requires_revalidation`/`revalidation_tool` 计算。
- `trip_reference`（含 `CURRENT` 与序号）在没有已绑定计划/焦点时返回澄清且绝不绑定候选展示。
- 测试：`backend/tests/test_w06_reference_priority_conflicts.py`（kind 过滤、active 选择、多集合歧义、过期复核、无绑定计划不绑定候选）。

### 1.4 槽位优先级与同轮冲突

- `state_updates` 统一 `SOURCE_PRIORITY` 与 `priority_for_source` 单一来源；`CONTEXT` 映射为 `CONTEXT(10)`，不再伪装 `SESSION_REQUIREMENT(30)`。新轮次开始时把上一轮 `USER_EXPLICIT` 同步降级为 `SESSION_REQUIREMENT`（source 与存储 priority 同时更新），比较只读取存储 `priority`，消除存储值与重算双轨。
- 同轮冲突检测 `find_same_turn_conflicts` 覆盖多值 `SET`、`ADD`/`REMOVE` 同值、标量 `SET+ADD`、`SET` 与移除矛盾等组合，冲突时澄清且整组字段不写入；既有合法序列（列表 `SET` + 不重叠 `ADD`/`REMOVE` 等）不误伤。
- 测试：`backend/tests/test_w06_reference_priority_conflicts.py` 与既有 `test_state_tracking.py` 全部通过。

### 1.5 知识证据可追溯

- `tool_stage.extract_knowledge_evidence` 严格按 `SearchRailwayKnowledgeOutput` 校验真实输出；`relevance` 仅由真实 `rerank_score` 经明确 logistic `1/(1+e^-score)` 归一化（缺失为 `0.0`，不排序伪造）；`related_intents` 来自本轮实际业务意图；`topics` 来自真实标题/章节/类别关键词；失败、非 `SUCCESS`、空结果或非法数据不产生证据。
- 测试：`backend/tests/test_w06_tool_state_records.py`（logistic 值、缺失分数为 0、真实意图/主题、失败与空结果忽略）。

## 2. #17 推荐与无解解释

### 2.1 偏好进入标准服务路径

- `PlanningRequest` 增加可选 `preferences: RecommendationPreferences | None`（默认综合，向后兼容）；`PlanningService.plan_request`/`plan_trip` 透传到 `recommend_trip_plan`，四组权重与软偏好在服务层可达。
- `PlanTripInput` 外部工具契约未扩展（`test_w06_planning_service.py` 断言仍仅含 `plan`）；`recommend_trips` 工具仍未启用，边界与待用户确认内容保持不变。
- 更新 `backend/tests/test_planning_search_constraints.py` 对 `PlanningRequest` 字段集合的断言以纳入已确认的 `preferences`，仍断言无 `mode/algorithm` 选择器。

### 2.2 无解判定与信息缺口

- `service.plan_trip` 只把 `GapSeverity.UNVERIFIED`（如 `DATA_UNAVAILABLE`）的真实信息不足文案传给推荐；`DIRECT_ONLY_UNAVAILABLE`/`NO_MATCHING_SERVICE` 等数据充分的冲突不再误判为 `INSUFFICIENT_INFORMATION`，保留 `NO_SOLUTION` 与放宽建议。
- `recommend_trip_plan`：有候选树的空评估（例如 P2 硬预算剪枝）视为数据充分 `NO_SOLUTION` 并基于候选树试算放宽；无候选树且空评估、`UNVERIFIED` 或存在信息不足 gap 时为 `INSUFFICIENT_INFORMATION` 且 `relaxation=null`；`if not gaps` 只在信息不足分支补默认说明，`NO_SOLUTION` 时 `information_gaps=[]`。
- 38 分钟样例保持既有 `arrival_before` 口径与文档差异说明，未新增未确认的时间放宽 schema。
- 测试：`backend/tests/test_w06_planning_service.py`（四 profile 与软偏好经 service/`PlanningRequest` 可达、空评估有/无候选树区分、仅 `DIRECT_ONLY_UNAVAILABLE` 仍 `NO_SOLUTION` 且有放宽、不可放宽无解无“信息不足”文案）加既有未知价/余票、查询失败、覆盖不足用例。

### 2.3 去重与模块拆分

- `checks.py` 导出 `violates_departure_after`/`violates_arrival_before`/`violates_cross_segment_time_order`/`violates_min_stay`，`score_evidence.py` 与 `relaxation_candidates.py` 复用；`budgeting.budget_actual_fen` 统一预算实际值计算，`relaxation_candidates` 复用。
- `recommendation.py` 拆分出 `recommendation_core.py`（`ScoredEntry`、排序/支配/标签/共用价格与耗时差值文案、可行结果构建），`cheapest`/`fastest` 文案共用 `price_relation`/`duration_relation`，`_build_feasible_result` 拆为小函数。
- `relaxations.py` 拆分出 `relaxation_candidates.py`，长函数拆为 `_build_trial`/`_single_suggestions`/`_pair_suggestions` 等。
- `context_sections.py` 使用 `display_refs.collection_is_stale` 单一过期判断；`context_sections`/`state_updates` 跨模块使用的辅助均改为公开导出名。
- 行为与既有规划断言保持通过；全部改动文件均 ≤500 行。

## 3. #21 实验与测试可信度

- `experiments/retrieval/cli.py`：捕获所有 `Exception`，统一输出脱敏中文错误（仅错误码/安全异常类名），不输出异常原文、路径、堆栈或密钥，返回退出码 1；题集加载失败同样脱敏。
- `experiments/retrieval/payloads.py::_verify_citation`：在既有片段/版本/正文/位置/URL/可用性核对基础上增加 `title`、`publisher`、`verification_status` 核对。
- `experiments/planning/recommendation_experiment.py`：无案例时一致率返回 `null`（不再伪造 1.0），`validation` 要求案例数非零，并额外记录 `scenario_count`/`fixed_count`；`case_count` 保留。
- 测试：`experiments/retrieval/tests/test_cli.py` 新增未预期异常脱敏断言；新增 `experiments/retrieval/tests/test_payloads.py` 覆盖标题/机构/核验状态不符；`experiments/planning/tests/test_recommendation_experiment.py` 新增空案例返回 `null` 与验证为 false 的用例。

## 4. 真实检查命令与结果

以下均在 railmind 环境实际执行（时间：2026-12-21，本工作树）：

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 151 source files` |
| `backend` | `python -m pytest -q tests/test_w06_tool_state_records.py tests/test_w06_context_rolling.py tests/test_w06_reference_priority_conflicts.py tests/test_w06_planning_service.py tests/test_w06_tool_state_integration.py tests/test_state_tracking.py tests/test_context_builder.py tests/test_state_tracking_integration.py` | 定向新增/回归通过（最终全量包含） |
| `backend` | `python -m pytest -q` | `482 passed in 325.95s (0:05:25)` |
| 仓库根 | `python -m ruff check --config backend/pyproject.toml experiments/nlp experiments/railway experiments/planning experiments/retrieval` | `All checks passed!` |
| 仓库根 | `python -m pytest experiments/planning/tests experiments/retrieval/tests -q` | `27 passed in 55.09s` |
| 行数检查 | `backend/app`、`backend/tests` 与本次改动的 `experiments` `.py` | 无超过 500 行的改动/新增文件（既有未改动文件 `experiments/railway/tests/test_live.py` 560 行、`test_validation.py` 597 行） |

全量后端测试复用工作树内已被忽略的 `frontend/node_modules`、`frontend/dist` 临时 junction，未提交任何依赖或产物。

## 5. 未测项与待用户确认边界

- **真实 DeepSeek / 在线铁路 API / 真实 BGE 权重**：默认测试与本次修复未调用；仅使用受控模型、本地模拟铁路固定数据与离线假编码/重排器。真实模型对上下文/摘要/推荐说明的遵循未实测。
- **前端与视觉回归**：未修改 `frontend/`，未运行 ESLint/TypeScript/Vitest/Vite 构建/Playwright 视觉回归，未执行完整 `scripts/check.ps1`；仅运行上述后端与实验检查。
- **`prepare_*` 实际启用与待办事务**：当前工具注册表未启用 `prepare_booking/prepare_refund/prepare_change`；本次只提供真实 Quote 结果的通用持久化接缝与受控注入测试，未新增票务报价/确认执行逻辑（属后续票务票）。`PendingOperation` 保存在会话状态 JSON，未新增 `pending_operations` 数据库表写入。
- **候选过期 TTL 配置**：默认 `DEFAULT_DISPLAY_TTL=30 分钟`，`build_tool_state_records(display_ttl=...)` 可配置；未新增 `Settings` 环境变量或前端设置项，是否暴露为运行配置待后续确认。
- **`recommend_trips` 工具启用**：仍保持不可用；`result_set_id` 的服务端持久化/归属授权协议（会话状态绑定还是新存储）与软偏好是否纳入持久计划仍待用户确认，确认后在独立票接线。
- **数据库与并发**：未新增表/列或迁移；未做多进程/多会话并发压测，仍为 Windows 本机单进程 SQLite 契约。
- **既有未改文件行数**：`experiments/railway/tests/test_live.py` 既有 560 行、`test_validation.py` 既有 597 行，不在本次修改范围内。
