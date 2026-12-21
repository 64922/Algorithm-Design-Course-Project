# W09 票 #25（[T24] 方案对比与自定义组合联动）验证记录

本文件记录 `#25` 的实现范围、共享用例与协议补充（待用户知悉）、逐条验收对应测试、真实命令结果、失败与修复记录、未测项。仅实现 `#25`；未编辑 `#26` 专属文件（`nlp/rules.py`、`rule_helpers.py`、`temporal.py`、`agent/trip_plan_intent.py`、`trip_plan_fields.py`、`conversation/state_updates.py`），未 push、未合并集成分支/main、未修改 GitHub issue。

- 分支：`codex/w09-t24`（工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w09-t24`）
- 起点：`codex/railmind-integration` @ `26d4736f96d511efff36d0edb9dff1e137e2c1c5`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：无新增表/列/迁移，head 仍为 `0006_tool_executions`；复用 `conversation_states.focus` JSON 与既有 trips 表
- 默认测试不调用真实 DeepSeek/在线铁路 API；后端使用临时 SQLite、受控模型/mock OpenAI、本地模拟车站与种子车次；前端复用既有构建与离线/截图基准，未修改基准文件

## 1. 实现范围

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/app/planning/comparison_protocol.py` | 严格 `extra="forbid"` 对比协议：`CanvasComparison`、`ComparisonOption`、`ComparisonSegment`、`ComparisonLeg`、`ComparisonStation`（五维得分、理由、条件、放宽、到期与可采用原因；最多 3 套） |
| `backend/app/planning/comparison_canvas.py` | `build_canvas_comparison`：按当前计划预算/日期/换乘/余票重新评估每个推荐候选可采用性；预算冲突原因含实际差额（`¥224.00`），未知库存/待核实不可采用，过期/查询失败/无解给出中文重试或放宽说明；`expires_at=queried_at+30min` |
| `backend/app/planning/result_sets.py` | 严格 `PlanningResultSet` 快照与 `build_result_set`/`merge_result_sets`/`parse_result_sets`/`find_result_set`；损坏条目容错忽略，按查询时间最多保留最近 3 个 |
| `backend/app/planning/canvas_protocol.py`、`canvas.py` | `CanvasData` 新增可选 `comparison`（旧 payload/GET trip 保持 `null`）；`build_canvas` 在存在 `planning` 与 `result_set_id` 时自动生成对比（或使用传入 `comparison`），并透传 `now` 以校验过期 |
| `backend/app/planning/modification_schemas.py` | 新增严格 `SelectionChange`（`result_set_id` + `option_id`/`segment_option_ids` 恰一，1～4 项允许重复）；`PlanChanges.selection` 不允许与其他修改混用；`KNOWN_CHANGE_FIELDS` 增加 `selection` |
| `backend/app/planning/adoption.py`、`modification.py` | `modify_trip`/REST PATCH 共用采用用例：校验结果集归属/当前计划 revision/过期/`DATA_UNAVAILABLE`/候选归属；按当前数据库计划重新评估日期、预算、换乘、跨段时间、人数余票与价格，未知库存/价格拒绝；通过后 `save_trip` 原子 revision+1、生成新 `result_set_id`/snapshot/canvas（保留推荐候选并更新 `plan_revision`），失败 `PLAN_CONFLICT` 原计划保持；普通修改成功后画布自动带新 comparison |
| `backend/app/agent/comparison_tool_schemas.py`、`tool_schemas.py`、`recommend_tool_schemas.py` | 拆分并重导出 `CompareTripsInput/Data/Output`（旧字段顺序/语义保留，新增可选 `options`、`comparison`、`available_for_adoption`、`unavailable_reason`）；`recommend_trips` 契约文档更新（严格、≤3 去重） |
| `backend/app/agent/comparison_tool_handlers.py`、`tool_registry.py` | 启用 `compare_trips`/`recommend_trips` 真实 handler（22 项白名单与严格类型不变、无交易提交工具）；上下文优先再 DB 读取结果集快照，空授权集合默认拒绝、越权/缺失/损坏/非当前 revision 返回中文 `CONFLICT`；比较基线取请求第 1 项并返回子集 comparison；推荐无偏好沿用快照、提供偏好且有可行候选时基于快照 feasible 重算、无可行保留原 relaxation；`AgentContext` 新增 `allowed_result_set_ids` 与不可变领域集合 `planning_sets: tuple[PlanningResultSet, ...] = ()`（`context_scopes` 直接返回模型，不再跨任务共享可变 JSON）；`ToolRegistry.clock` 记录应用时钟供 REST PATCH/规划服务使用；未注入时钟时对比/采用以 `queried_at` 确定性判断过期而非读取墙钟 |
| `backend/app/agent/tool_planner.py`、`comparison_planning.py` | 确定性文字比较/推荐/采用/组合：对当前 `last_canvas` 与结果集派发 `compare_trips`/`recommend_trips`/`modify_trip(selection)`；保留“比较周五周六票价”双 `search_trains` 路径；支持第 N 套/最便宜/最快/综合/经济/时间/舒适与两段去返程组合（含“我喜欢第一套方案的去程…组合一下”）；模糊时间（无具体时刻）或无法唯一解析/候选不足不派发选择 |
| `backend/app/agent/tool_state_records.py`、`tool_stage.py`、`context_scopes.py`、`manager.py`、`trip_tool_handlers.py`、`api/trips.py` | 成功 `plan_trip`/`modify_trip` 输出生成快照并在持久化事务合并写入 `focus["planning_result_sets"]`（失败/取消不写）；`build_agent_context` 补齐结果集/候选授权范围；`modify_trip_handler` 合并 DB 与上下文快照并在成功后更新；REST `PATCH /api/trips/{id}` 支持 `changes.selection`/平铺 `selection`，使用应用时钟，合并快照到匹配会话绑定但不触碰消息/分支/订单/无关会话；409/422/404 沿用 |
| `backend/app/agent/task_graph_scope.py` | `option_ids`/`segment_option_ids` 纳入 `OPTION` 对象列表校验 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/comparisonProtocol.ts`、`canvasProtocol.ts`、`canvas.ts` | 严格解析 `CanvasData.comparison`（未知字段/非法枚举/损坏数字/超限候选拒绝；`null`/缺失→null）并保留旧画布兼容；canvas 重导出对比类型 |
| `frontend/src/compare/serverCompareModel.ts` | 纯逻辑：组合总价/人均/耗时（含换乘等待）/换乘次数、日期/同站换乘 30～180 分钟/跨段顺序/最短主动停留/余票与价格/预算（四种作用域）校验；文字选择/组合解析（第 N 套、最便宜、最快、经济/时间/舒适、去返程编号与区间夹取） |
| `frontend/src/compare/serverCompareParts.tsx`、`serverCompareState.ts`、`serverCompareText.ts`、`ServerCompare.tsx` | 复用已验收 C 版 DOM/class 与 `compare.css`：64% 默认宽度、50～70 拖动/方向键、展开隐藏聊天/恢复保留输入草稿、路线/为什么推荐/分段详情、` .cpWarn` 条件与错误、时间带同段统一刻度/跨日 `+N`/换乘虚线等待/车次席别余票价格、预算条/剩余/已用、方案与五维得分、锁定/选入组合/换位/解锁、我的组合 Dock/取消/采用组合、一套/两套/三套实际网格、缺失对比/单选项不可用提示与重试、PATCH selection 采用（409 保留原选择与画布、提示最新版本/重试）、模糊时间澄清、旧结果集不一致拒绝、文字解释器抽至 `serverCompareText.ts`（与后端 `comparison_planning` 同规则：模糊时间、选择/组合、锁定/解锁、为什么/评分、重试、取消组合等）；对比状态 hook 管理解释器 ref 生命周期，组件卸载清理 stale callback |
| `frontend/src/planner/ServerPlanner.tsx`、`frontend/src/WorkspacePanel.tsx`、`frontend/src/main.tsx` | “对比方案”按钮切到正式对比（`tab(2)`）；正式模式按 mode 渲染 ServerCompare/ServerPlanner，`.work cpFull` 跟随对比展开状态；右面板条件渲染/引用阅读/ServerCompare 接线抽至 `WorkspacePanel.tsx`，`main.tsx` 恢复与本票无关既有声明原格式并保持 ≤500 行（审查修复后 498 行）；对比 UI 状态放入 hook 以跨模式保留并在切换会话/新建时重置；`sendFormal` 在正式对比模式先经解释器拦截（提示后不创建后端消息），其余文本仍走标准执行路径 |

## 2. 协议补充与共享约定（待用户知悉）

已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W09 #25 实现补充（待用户知悉）”章节，要点：

1. **结果集快照**：成功规划/修改/REST PATCH 将严格 `PlanningResultSet` 合并在 `conversation_states.focus["planning_result_sets"]`（按 `result_set_id` 为键，最多最近 3 个，过期时间 `queried_at+30min`）；缺失/损坏/越权/非当前 revision/过期/数据不可用拒绝采用或提示重试，不误选旧引用。无数据库迁移。
2. **画布内嵌对比 `CanvasData.comparison`**：可选严格协议（旧 payload/GET trip 兼容 `null`），含推荐候选真实分段 legs、Pareto/最低价/最快/备选合并标签、五维评分（四组偏好）、理由/条件/放宽、可采用性与中文原因（预算差额含 `¥`）。
3. **工具启用**：`compare_trips`、`recommend_trips` 注册启用并新增可选输出；`ModifyTripInput.changes.selection` / REST PATCH `selection` 单方案或按段组合采用，与普通修改共用 `modify_trip`/`save_trip` 路径；采用后新 revision/新结果集/后续对话一致。
4. **文字确定性规划**：支持比较/推荐/采用/组合指令；模糊时间先澄清不派发选择；保留既有日期对比双查询路径。
5. **正式对比前端**：`ServerCompare` 复用已验收 C 版样式/DOM/交互与扩展错误重试/模糊澄清/旧引用拒绝；正式文本控制在对比模式走本地解释器，其余走标准执行路径。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | `compare_trips` 至少两项且同一结果集，`recommend_trips` 至多三套；核对 Pareto、最低价、最快、合并徽标与五维解释 | `backend/tests/test_w09_compare_protocol.py`（同结果集基线差值、请求顺序、`>=2`/去重严格校验、合并标签 `[COMPREHENSIVE,CHEAPEST]`/`[FASTEST]`/`[ALTERNATIVE]`、四组×五维明细、推荐默认/ECONOMY 偏好、越权/缺集/旧 revision 拒绝、过期/数据不可用可展示但禁止采用、无可行保留 relaxation 不伪造）；`frontend/src/services/comparisonProtocol.test.ts`（对比协议严格解析与 relaxation）；`frontend/src/compare/serverCompareModel.test.ts`（选择解析）；`frontend/tests/comparison.py`（离线七场景 3 套/2 套/1 套与固定金额 ¥1344/1124/1476/1234） |
| 2 | 保留 64% 默认宽度、展开恢复、时间带、等待、预算条和一套或两套布局，切换不丢草稿 | `frontend/tests/w09_compare.py`（正式入口默认 `aria-valuenow=64`、方向键 64↔66、填写草稿→展开隐藏聊天→恢复后草稿保留、`.cpBar` 预算条/预算剩余/已用%、时间带 SVG 与跨日 `sup`、一套/两套真实候选网格 `repeat(1/2)`、三套 3 列、为什么推荐五维展开、切回/展开状态保留）；`frontend/src/compare/serverCompareModel.test.ts`（换乘 30/180 分钟、等待计入耗时、跨段最短停留、日期/余票/预算校验）；离线 `planner.py`/`comparison.py`/`preview.py` 保持通过且基准未变 |
| 3 | 双人往返三套 ¥1344、¥1124、¥1476，第一套去程+第二套返程 ¥1234，采用后后续对话一致 | 固定金额样例由已验收离线 `comparison.py` 继续验证并截图基准 `compare-C.png` 未变；`frontend/src/compare/serverCompareModel.test.ts` 用同金额真实结构验证组合 ¥1234、各套 ¥1344/1124/1476 与预算差额；审查修复新增真实后端路径 `backend/tests/test_w09_compare_fixed_sample.py`：固定候选单人单段 336/281/369 元（双人往返）经真实 `PlanningService`/推荐/结果集/`modify_trip` 采用验证三套 1344/1124/1476、336 去程+281 返程组合 1234、采用后计划/结果集/画布及后续预算修改与再次采用一致（未注入 `now` 时用快照 `queried_at` 确定性判断）；正式入口 `w09_compare.py` 用真实本地模拟车次与 seed 金额完成组合按段采用（PATCH `segment_option_ids`）、单方案采用（PATCH `option_id`）、采用后新 revision 画布/`active_plan`/`planning_result_sets` 及后续“把预算改成1800元”沿用新 revision；后端 `test_w09_compare_flow.py` 覆盖相同真实后端 SSE + 状态一致性 |
| 4 | 锁定段不被覆盖，重新校验日期、预算、换乘及余票，失败保留原选择；模糊时间先澄清，旧引用不误选 | `frontend/tests/w09_compare.py`（选入组合→锁定去程→其他段候选禁用→解锁；模糊“返程不要太晚”澄清且保留组合、无新消息/未改计划；PATCH 409 冲突前端保留选择/画布并展示最新版本/重试；旧结果集与当前画布不一致提示拒绝且不采用）；`backend/tests/test_w09_compare_adoption.py`（预算冲突含 ¥/过期/`DATA_UNAVAILABLE`/未知库存待核实/旧结果集/旧 revision/候选归属/段数错误拒绝且原计划保持；重复同一 id 组合；后续修改沿用新 revision）；`backend/tests/test_w09_compare_flow.py`（PATCH selection 200/409 `PLAN_CONFLICT`/409 `REVISION_CONFLICT latest_revision`/422 混用或非法、旧集合拒绝、后续“改成三个人”基于新 revision、消息/分支不变、GET 对比为 null） |
| 5 | 七场景与正式入口联动通过，未知库存不推荐，查询失败禁止采用旧数据，重试成功恢复 | 离线七场景 `comparison.py`、`planner.py`、`preview.py` 通过；正式 `w09_compare.py` 覆盖真实后端正向入口联动、受控路由裁剪真实候选验证两套布局与未知库存单项禁用、模拟 `DATA_UNAVAILABLE` 查询失败警告/全部 `.cpUse` 禁用/不采用旧数据/重试刷新服务器新 revision 后恢复可启用；后端协议/采用/流程测试覆盖真实 `DATA_UNAVAILABLE` gap、未知余票/价格待核实不进入推荐/不可采用、过期拒绝 |
| 6 | 用户可观察结果或可复现实验验证；独立环境检查；记录失败、未测与不伪造 | 本文件第 4～6 节；实际执行命令与结果如下 |

## 4. 真实检查命令与结果

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 198 source files` |
| `backend` | `python -m pytest -q tests/test_w09_compare_protocol.py tests/test_w09_compare_adoption.py tests/test_w09_compare_flow.py tests/test_tool_registry_graph.py tests/test_planning_recommendation_tool_contract.py tests/test_w08_plan_canvas_modification.py tests/test_w08_plan_canvas_api_tools.py tests/test_w08_plan_canvas_planner.py tests/test_w08_plan_canvas_flow.py tests/test_w08_review_fixes.py tests/test_tools_review_hardening.py tests/test_planning_recommendation.py tests/test_planning_recommendation_edges.py tests/test_planning_recommendation_relaxations.py tests/test_trips_domain.py tests/test_trips_save_atomic.py tests/test_trips_service.py` | `76 passed in 34.13s` |
| `backend` | `python -m pytest -q`（全量） | `598 passed in 404.76s (0:06:44)`（退出码 0；含新增 11 项 W09 测试与既有全部测试） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 14 passed (14)`、`Tests 75 passed (75)`（含新增 `comparisonProtocol.test.ts` 3 项、`serverCompareModel.test.ts` 3 项与既有 69 项） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 生成） |
| 仓库根 | `python frontend/tests/planner.py` | 退出码 0；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan` |
| 仓库根 | `python frontend/tests/comparison.py` | 退出码 0；`comparison OK`（固定样例七场景/三套 ¥1344/1124/1476/组合 ¥1234/一套两套布局/截图基准未变） |
| 仓库根 | `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 退出码 0；`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery` |
| 仓库根 | `python frontend/tests/w09_compare.py` | 退出码 0；`OK: formal compare real backend, 64% width, expand/restore draft, score, text compare/recommend, combo/lock/fuzzy clarify, PATCH adopt single/combo, follow-up modify, 1/2 option layouts, unknown-stock disabled, old reference reject, failure disabled + retry recovery` |
| 仓库根 | `python frontend/tests/chat.py`（附加回归） | 退出码 0；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| 仓库根 | 真实物理行数检查（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`/`migrations`，含新文件与测试） | 全部 `.py/.ts/.tsx` 文件 ≤500 行（审查修复后 `main.tsx` 498；新增 `WorkspacePanel.tsx`、`serverCompareText.ts`、`canvasJson.ts`、`w09_knowledge_canvas.py`、`test_w09_compare_fixed_sample.py` 等均 ≤500） |

### 验收测试的受控方式说明

- 正式入口 Playwright `w09_compare.py` 使用 `streaming_mock._mock_openai` 与真实后端（临时 SQLite、预置 2027-01-08～10 本地模拟车次），由真实 `plan_trip`/`compare_trips`/`recommend_trips`/`modify_trip`/PATCH selection 产生真实计划、快照、SSE 事件与画布；不伪造后端成功。
- 正式入口两套布局与未知库存单项禁用通过对真实会话响应做受控路由裁剪（取真实前两候选并标记第二候选待核实，不改价格/车次/金额）；单套布局由真实后端的单候选结果产生。查询失败禁用与重试恢复通过受控路由在真实画布响应上标记 `DATA_UNAVAILABLE`（模拟在线失败旧画布），外部真实 PATCH 生成新 revision 后点击重试刷新服务器画布恢复；后端另有真实 `DATA_UNAVAILABLE`/未知库存测试。
- 离线 `comparison.py` 继续验证固定 ¥ 样例七场景与 `compare-C.png` 截图基准；正式测试使用真实本地模拟 seed 金额与结构断言，不把离线固定 ¥ 样例冒充正式后端金额。

## 5. 失败原因与修复记录

- **通用结果集模型缺失**：测试辅助最初直接把 `recommend_trip_plan` 返回值当作 `PlanningResult` 使用，导致缺少 `search_scope`/`queried_at`/`recommendation` 等字段；补充 `planning_result_for` 构造完整严格结果并复跑通过（非产品放宽）。
- **预算冲突原因缺实际差额**：`evaluate_option` 的预算硬冲突消息是“112400 分超过硬预算上限 90000 分”，不含 `¥224.00`；在 `comparison_canvas` 新增 `budget_conflict_message` 读取 `budget_assessments` 计算实际差额，比较原因与采用 `PLAN_CONFLICT` 均包含 `¥224.00`。
- **REST PATCH 固定时钟过期中**：应用/测试使用注入的 `FIXED_NOW` 生成快照，API PATCH 采用真实系统时间判断过期导致采用被误拒；为 `ToolRegistry` 保存注入 `clock`，`PATCH` 使用应用时钟（生产默认 `utc_now`），前端/后端测试和真实运行一致。
- **采用时误拒绝正常本地快照**：初始实现将 `planning_result.unverified` 非空一律拒绝，误伤本地 seed 中与推荐候选无关的待核实组合；改为按“结果集 state/gap + 所选候选对当前计划的重新评估”拒绝，正常推荐可采用、真实未知库存候选被拒绝。
- **组合解析**：前端文字组合在“第一套去程和第二套返程”距离并列时误报歧义，且长句“我喜欢第一套方案的去程，但是第二套方案的返程更合适，帮我组合一下”因候选词离前段关键词更近而误归属；改为前后关键词+填充词规则（与后端 `comparison_planning` 同步）并增加“推荐经济方案”不误判为选择的守卫。
- **正式对比单候选运行时错误**：提取 `TimeBand` 组件时把“行/方案索引”误当“段索引”，外部预算约束产生单候选时触发 `Cannot read properties of undefined (reading 'length')`；补充当前列 `option` 参数并按段位置取 legs 后通过，Playwright 单套/两套布局用例回归。
- **文件行数**：`ServerCompare.tsx` 初版 631 行、`main.tsx` 508 行；拆分 `serverCompareParts.tsx`/`serverCompareModel.ts`/`serverCompareState.ts` 后保持 ≤500 行。审查修复恢复 `main.tsx` 中与本票无关的既有声明原格式，并将右面板条件渲染/引用阅读/ServerCompare 接线抽至 `WorkspacePanel.tsx`，最终 `main.tsx` 498 行；同时将文字解释器抽至 `serverCompareText.ts`（`ServerCompare.tsx` 328 行）。

## 6. 未测项与待用户知悉

- **真实外部服务**：未调用真实 DeepSeek、在线极速数据 API 或真实网络凭据；默认测试/Playwright 使用受控 mock OpenAI 与本地模拟铁路数据。正式入口查询失败/重试场景以受控路由标记真实画布响应模拟 `DATA_UNAVAILABLE`，不是真实在线故障注入；后端真实数据不可用/未知库存由单元/集成测试覆盖。
- **正式浏览器换乘等待 E2E**：正式 `w09_compare.py` 使用本地模拟直达推荐与跨日车次，验证时间带/跨日/预算条/等待逻辑中的同段刻度与跨日；换乘虚线等待的完整浏览器视觉仍由已验收离线 `comparison.py` 场景 4 与 `serverCompareModel.test.ts`（等待分钟、30/180 分钟、跨段最短停留）覆盖，未在正式入口构造真实换乘候选浏览器场景。
- **两套布局的正式后端来源**：正式模式真实后端三套与单套布局已验证；两套布局通过受控路由裁剪真实候选验证组件实际列数，后端推荐 2 套语义由 `test_w09_compare_protocol.py` 的 2 选项样本与既有推荐测试覆盖。
- **旧引用浏览器场景**：正式入口用受控路由把结果集 id 改为旧值验证前端拒绝；真实旧结果集/过期/旧 revision/数据不可用/越权拒绝由后端采用/协议/流程测试直接调用真实服务与数据库覆盖。
- **真实多用户并发/跨进程**：本机单用户单进程范围，未做多进程并发采用/同刻多请求压力测试；`save_trip` 条件更新与冲突语义沿用既有事务实现。
- **后续票范围**：未实现 #27 保存/续编管理、#28 模拟票务交易；对比界面采用只更新草稿计划与画布，不生成订单/票据；保存/交易按钮仍保持后续接入提示。
- **#26 知识/相对时间联动**：相对时间修改、知识插问等属 #26，不在本票范围；本票仅验证采用/预算等修改后新 revision 与结果集继续可用。
- **待用户确认协议**：`CanvasData.comparison`、`focus["planning_result_sets"]`、`compare_trips`/`recommend_trips` 启用与输出扩展、`PlanChanges.selection`/REST PATCH selection、确定性文字采用/组合语义均为本票向后兼容新增行为，已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 标记“待用户知悉”。

## 7. 审查修复补充

W09 代码审查发现与逐项修复、复验命令及结果记录在 `docs/w09-review-fixes.md`。本文件受影响的已更新事实：`main.tsx` 最终 498 行并恢复无关既有格式（新增 `WorkspacePanel.tsx`）；`AgentContext.planning_sets` 改为不可变 `tuple[PlanningResultSet, ...]` 且空授权默认拒绝；所有 W09 生产路径注入应用时钟，未注入时按快照/规划 `queried_at` 确定性回退；固定 ¥ 金额样例新增真实后端路径测试 `test_w09_compare_fixed_sample.py`；前端解析基础抽至 `canvasJson.ts`，文字解释器抽至 `serverCompareText.ts` 并补 Vitest 覆盖；对比画布按钮与文字均调用同一 PATCH selection 领域用例，锁定/组合预览属于视图状态，与离线已验收 `Compare` 行为一致；解释器 ref 在组件卸载时清理。
