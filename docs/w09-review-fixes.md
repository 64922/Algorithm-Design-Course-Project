# W09（#25、#26）代码审查修复记录

本文件记录对 W09 集成（起点 `2117673`，含 #25 方案对比与自定义组合联动、#26 智能体与铁路知识联动）两轴代码审查发现的修复：硬性规范/分层、不可变领域集合、重复 helper/时钟注入、默认拒绝授权、模糊时间规则、证据补强、前端解析去重与文本解释器抽取、主入口格式恢复与行数。未修改截图基准确认文件、未放宽既有产品断言、未 push、未修改或关闭任何 GitHub issue、未合并集成分支/main。

- 工作分支：`codex/w09-review-fixes`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w09-review-fixes`
- 起点：`2117673`（`codex/railmind-integration`）
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 默认测试不访问外部网络、不调用真实 DeepSeek/在线铁路 API；前端 `node_modules`/`dist` 为指向主工作树的 junction。

## 1. 逐项修复说明

### A. 硬性规范与分层

1. **`main.tsx` 恢复无关既有格式并保持 ≤500 行**
   - 恢复 `26d4736` 起点格式的无关声明：`formal`/`studio`/`nav`/`icons`/`FORMAL_COUNT`、`tickets`/`orders`、`compare`/`library`、`width`/`field`、`step`/`slowTasks`/`start`、`current`/`voice`/`voiceNotice`、`editing`/`sequence`/`activeRunRef` 等。
   - 新增 `frontend/src/WorkspacePanel.tsx` 承接右面板条件渲染（`CitationReader`/`Reader`/正式 `ServerCompare` 与 `ServerPlanner`/离线 `Compare` 与 `Planner`/占位面板）与正式对比接线；`main.tsx` 仅在正式入口/对比模式处保留与本票相关新增行。
   - 对比解释器 ref 移入 `useServerCompareView` hook（`serverCompareState.ts`），hook 按 `active` 重置视图状态；`ServerCompare` 在 `useEffect` 中挂载/更新解释器并在卸载时清理 stale callback。
   - `main.tsx` 真实物理行数 **498**（≤500）；`ServerCompare.tsx` **328**；`WorkspacePanel.tsx` 79。

2. **`AgentContext.planning_sets` 改为不可变领域类型集合**
   - `backend/app/planning/result_sets.py` 新增 `ResultSetCollection = tuple[PlanningResultSet, ...]`、`result_set_collection(raw)`（统一解析 focus JSON 或模型序列）与 `combine_result_sets(*sources)`（后出现者覆盖同 id）；`find_result_set` 统一经集合解析。
   - `AgentContext.planning_sets: tuple[PlanningResultSet, ...] = ()`（默认空元组）；`context_scopes.canvas_scopes` 直接返回 `PlanningResultSet` 模型元组，不再 dump 原始 JSON。
   - `comparison_tool_handlers` 优先查 `context.planning_sets`，再经 `_load_from_db` 读取并以 `result_set_collection` 解析；`modification.py`/`adoption.py` 参数改为 `ResultSetCollection = ()`；`trip_tool_handlers.modify_trip_handler` 用 `combine_result_sets(db_raw, context.planning_sets)`，不再 `clear/update` 共享上下文；成功后的新快照由 `tool_stage`/`ToolStateRecords` 持久化（REST PATCH 沿用 `_sync_conversation_binding` 合并 focus）。
   - `api/trips.py` 从 focus 用 `result_set_collection` 解析后传入 `modify_trip`。
   - 同步测试：`test_w09_compare_protocol.py`、`test_w09_compare_adoption.py` 改用 `(snapshot, ...)` 领域集合并补充集合解析/不可变断言；`test_planning_recommendation_tool_contract.py` 断言 `context.planning_sets == ()` 且空授权默认拒绝返回 `UNAUTHORIZED_OBJECT`。

3. **去重 `_utc` helper**
   - `adoption.py`、`comparison_canvas.py`、`comparison_tool_handlers.py`、`result_sets.py` 删除各自 `_utc`/时间转换实现，统一改用既有 `app.core.time.to_utc`。

4. **固定时钟注入与确定性回退**
   - 所有生产路径传入注入时钟：`plan_trip`/`modify_trip` 工具传入 `clock()`；REST `PATCH` 的 `PlanningService` 也传入 `_clock(request)`（此前遗漏）；对比 handler 使用 `to_utc(clock())`。
   - `build_canvas_comparison(..., now=None)` 确定性回退为 `planning.queried_at`；`adopt_selection` 在 `now=None` 时回退为 `snapshot.queried_at` 并将同一有效时间用于 `save_trip`/`build_canvas`；`modify_trip` 普通路径在 `now=None` 时回退为 `planning_result.queried_at` 用于保存与画布。不再回退真实墙钟。
   - 新增测试：`test_w09_compare_protocol.py::test_missing_clock_falls_back_to_queried_at_not_wall_clock`（固定查询时间 2026-12-20 早于当前真实日期仍判定可采纳）；`test_w09_compare_fixed_sample.py` 中组合采用以 `now=None` 调用并验证固定时间一致。

### B. 规格/行为修复

5. **结果集授权默认拒绝**
   - `comparison_tool_handlers._resolve_snapshot` 改为 `if result_set_id not in context.allowed_result_set_ids: return UNAUTHORIZED_OBJECT`，空授权集合不再放行。
   - `build_agent_context` 经 `canvas_scopes` 从 DB 绑定 focus（`planning_result_sets`、`last_canvas`、session display collections）填 `allowed_result_set_ids`/`allowed_option_ids`，真实工具流下一轮可正常通过授权；`test_w09_compare_flow.py` 全流程验证；`test_w09_compare_protocol.py` 新增空授权集合拒绝断言，`test_planning_recommendation_tool_contract.py` 更新旧期望。

6. **`adoption.py` 去未使用参数与枚举比较**
   - 删除 `adopt_selection` 未使用的 `source: DataSource` 参数并同步 `modify_trip` 调用与测试夹具。
   - 将字符串比较改为枚举比较：`IssueCode.DATA_UNAVAILABLE`（adoption/comparison_canvas）、`OptionVerdict.CONFLICT/UNVERIFIED/FEASIBLE`（adoption/comparison_canvas）、`AvailabilityStatus.AVAILABLE`、`GapSeverity.UNVERIFIED`（comparison_tool_handlers）；`RecommendationStatus.*` 已使用枚举。行为保持不变，相关测试全部通过。

7. **前端严格解析基础去重**
   - 新增 `frontend/src/services/canvasJson.ts`，集中 `invalid`、`JsonObject`、`obj`、`keys`、`str`、`nstr`、`bool`、`arr`、`num`、`int`、`nint`、`oneOf`。
   - `canvasProtocol.ts` 与 `comparisonProtocol.ts` 均复用该模块；`canvasProtocol` 保留既有导出与 `int/nint` 默认最小值为 0 的兼容包装，`comparisonProtocol` 删除重复基础实现并保留 `comparisonInvalid` 导出；严格解析行为与既有 `comparisonProtocol.test.ts`（3 项，含未知字段/非法枚举/损坏数字/超限候选拒绝）全部通过。

8. **“晚一点/早一点”模糊相对时间不再归一/自动修改**
   - `backend/app/nlp/temporal.py`：`_RELATIVE_SHIFT_RE` 移除 `一点` 分支、`_relative_shift_minutes` 移除“一点=30 分钟”，只接受明确时长（一小时/半小时/30分钟/一刻钟/一个半小时/1小时等）；保留 `extract_times` 对“晚一点/早一点”中“一点”不解析为 01:00 时间窗的保护。
   - `backend/app/nlp/intent_rules.py`：`_MODIFY_RE` 移除“早一点”，纯模糊表达不再补 `MODIFY_TRIP`；政策/费用/票务办理语境隔离与“晚一小时/提前/推迟”等明确表达保持。
   - `backend/app/nlp/rules.py` 仍在显式相对时长时生成 `relative_time_shift` 并补齐 `MODIFY_TRIP`。
   - 测试 `test_w09_t25_relative_time.py` 更新：明确时长变体保持原断言；新增“晚一点回来/早一点回来/晚点/不要太晚/推荐晚一点的方案”不产生 `relative_time_shift`/时间窗/`MODIFY_TRIP`，且计划器不派发 `modify_trip`；既有政策/费用隔离测试保持通过。`docs/w09-t25-knowledge.md` 相应事实已更新。

9. **证据补强（#25 固定 ¥ 与 #26 行内引用恢复画布）**
   - #25：新增 `backend/tests/test_w09_compare_fixed_sample.py`，使用受控固定候选（单人单段 336/281/369 元，双人往返）经真实 `PlanningService`→推荐→`PlanningResultSet`→`modify_trip` 采用验证：三套合计 1344/1124/1476、人均 672/562/738 元、336 去程+281 返程组合 1234 元（人均 617）、采用后计划车次/价格/新 `result_set_id`/画布对比/后续预算修改与再次采用一致；不依赖纯前端 model。
   - #26：新增 `frontend/tests/w09_knowledge_canvas.py`（默认受控不触网，使用 `streaming_mock._mock_openai`/`_running_service` 与本地知识索引 + 模拟车次种子）：正式入口真实 `plan_trip` 打开 `ServerPlanner` 行程画布（版本 1、价格）→ 提问“学生优惠票怎么买？”得到带引用回答 → 填写草稿 → 点击行内引用打开 `CitationReader`（来源阅读）并断言 `ServerPlanner` 画布被替换（count 0）→ 关闭来源后断言原画布恢复、版本/计划状态/价格一致、草稿保留，且后端 focus `last_canvas`/`active_plan` 仍为 revision 1。

10. **前端文本解释器抽取与规则一致/测试覆盖**
    - 新增 `frontend/src/compare/serverCompareText.ts`：抽出 `warningFor`、`interpretCompareText`、模糊时间/具体时间/比较线索/采用线索规则、锁定目标解析与 `combinationNotice`；`ServerCompare.tsx` 仅保留 UI 交互与接线。规则与后端 `comparison_planning.py` 对齐（同一模糊时间集合、`N点`/`N:MM` 具体时刻豁免、第 N 套/最便宜/最快/综合/经济/时间/舒适/备选、去返程组合、锁定/解锁、取消组合、重试、为什么/评分），并由 `serverCompareText.test.ts`（4 项）覆盖代表性语句与“推荐经济方案”不误拦截等。
    - 设计判断（按 `docs/w08` 风格记录）：对比画布“采用此方案/采用组合”按钮与文字解释器最终都调用同一 `PATCH /api/trips/{id}` `selection` 领域用例，服务端复用 `modify_trip`/`adopt_selection` 校验与持久化；锁定段、`mix` 组合与展开/评分状态属于前端视图状态，不改变计划；这与离线已验收 `Compare` 的交互行为一致，因此保留既有 UI 解释器而不重写为额外对话路径。
    - `ServerCompare` 解释器 ref 生命周期由 `useEffect` 在每次渲染更新并在卸载时仅当仍指向自身时清空，避免切换模式后残留 stale callback。

## 2. 真实检查命令与结果

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根使用同一 Python 执行。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 198 source files` |
| `backend` | W09 定向 pytest（`test_w09_compare_protocol.py`、`test_w09_compare_adoption.py`、`test_w09_compare_flow.py`、`test_w09_compare_fixed_sample.py`、`test_w09_t25_relative_time.py`、`test_w09_t25_knowledge_linkage.py`、`test_w09_t25_plan_safety.py`） | `23 passed in 21.61s` |
| `backend` | 受影响既有测试（W08 画布/审查、工具注册/加固、规划推荐、trips、知识 QA/API、状态追踪、W06 状态/上下文、业务语义/规则/工具计划等 45 个文件） | `269 passed in 120.01s (0:02:00)` |
| `backend` | `python -m pytest -q`（全量） | `610 passed in 420.14s (0:07:00)` |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 15 passed (15)`、`Tests 79 passed (79)`（新增 `serverCompareText.test.ts` 4 项；既有 75 项保持） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 7,459.30 kB / gzip 5,214.31 kB） |
| 仓库根 | `python frontend/tests/planner.py` | 退出码 0；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan` |
| 仓库根 | `python frontend/tests/comparison.py` | 退出码 0；`comparison OK`（离线七场景/固定 ¥1344/1124/1476/1234/基准未变） |
| 仓库根 | `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 退出码 0；`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery` |
| 仓库根 | `python frontend/tests/w09_compare.py` | 退出码 0；`OK: formal compare real backend, 64% width, expand/restore draft, score, text compare/recommend, combo/lock/fuzzy clarify, PATCH adopt single/combo, follow-up modify, 1/2 option layouts, unknown-stock disabled, old reference reject, failure disabled + retry recovery` |
| 仓库根 | `python frontend/tests/knowledge_qa.py` | 退出码 0；`OK: knowledge QA shared use case API + formal knowledge page and chat citations, hover preview, source reader with historical versions, no-evidence, error retry, forged citation safety, branch version restore` |
| 仓库根 | `python frontend/tests/w09_knowledge_canvas.py`（新增） | 退出码 0；`OK: formal plan canvas, knowledge citation reader replaces canvas, closing source restores ServerPlanner with plan state and draft preserved` |
| 仓库根 | `python frontend/tests/chat.py` | 首次并行运行在场景 4 滚动计数处超时失败（未发现页面错误）；单独复跑退出码 0；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| 仓库根 | `python frontend/tests/streaming.py` | 退出码 0；`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| 仓库根 | 真实物理行数检查（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`/`migrations`，含 `__init__.py` 与新增文件） | 411 个 `.py/.ts/.tsx` 文件全部 ≤500 行；`main.tsx` 498、`ServerCompare.tsx` 328、`serverCompareText.ts` 218、`canvasJson.ts` 73、`WorkspacePanel.tsx` 79；仓库根既有 #12 `experiments/railway/tests/test_validation.py`（597）、`test_live.py`（560）非本票范围且未修改 |

### 验收/回归覆盖摘要

- 层级/不可变：`test_w09_compare_protocol.py` 验证 `result_set_collection`/`combine_result_sets` 统一解析、`planning_sets` 元组查找、空授权拒绝与缺时钟回退；`test_w09_compare_flow.py` 验证真实工具流 DB 持久化后下一轮授权/比较/推荐/修改。
- 采用与固定 ¥：`test_w09_compare_adoption.py` 与新增 `test_w09_compare_fixed_sample.py` 覆盖预算差额、过期、`DATA_UNAVAILABLE`、未知库存待核实、旧结果集/旧 revision、段数错误、同 id 重复组合、组合 1234、采用后后续修改。
- 模糊时间：`test_w09_t25_relative_time.py` 覆盖明确时长解析、显式时间窗优先、无 legs 回退、多段歧义、模糊表达不产生字段/不派发修改、政策/费用语境隔离。
- 前端解析/文本：`comparisonProtocol.test.ts`（严格解析）、`serverCompareModel.test.ts`（组合校验/选择解析）、`serverCompareText.test.ts`（解释器与后端规则对齐）。
- 浏览器端：上述 Playwright 结果含离线视觉基准、正式画布/对比、知识来源阅读面板与原画布恢复。

## 3. 失败原因与修复记录

- **固定 ¥ 样例真实推荐混入跨段组合**：首版固定候选时长 4h/4.5h/3.5h 时，真实组合规划产生 `281 去程 + 369 返程` 的 1300 元混合方案，推荐 `primary` 不是 336 纯方案。调整固定候选时长为 336→3h、281→6h、369→2h，使综合评分下 336 纯方案为 primary、281 纯方案为最低价、369 纯方案为最快，真实推荐恰好三套 1344/1124/1476（价格仍为要求固定值）；同时验证固定候选下组合采用 1234 与后续一致。
- **固定样例在预算修改后直接采用旧候选 id**：普通预算修改会按锁定/新条件重新规划，旧 `planning_result` 的候选 id 不属于新结果集；将单方案采用放在组合采用后的新结果集上验证，再做后续预算修改（改用新快照/新结果集），符合服务端“旧结果集不误选”的契约，未放宽校验。
- **`test_planning_recommendation_tool_contract.py` 旧期望与新默认拒绝冲突**：按默认拒绝契约更新为 `UNAUTHORIZED_OBJECT`，并断言默认 `planning_sets == ()`；未弱化其他严格契约断言。
- **前端 lint/tsc**：删除移至 `WorkspacePanel`/`serverCompareText` 后未使用的 `Compare`/`Planner`/`ServerPlanner`/`CanvasComparison`/`JsonObject` 导入；`WorkspacePanel` 的 `querying` 允许 `undefined` 以匹配原 `trip&&!querying` 表达式类型；`canvasProtocol` 局部重新导入 `invalid` 供字段校验抛错；修复后 `npm run lint`/`npx tsc --noEmit`/`npm test`/`npm run build` 全部通过。
- **`chat.py` 首次并行失败**：因与另两个 Playwright 进程并行运行时场景 4 的滚动时机断言未在 5 秒内出现按钮；未改任何画面逻辑或基准，单独复跑通过（`OK: 6 chat scenes...`）。记录为并行资源时序抖动，最终复验通过。
- **行数**：恢复 `main.tsx` 无关行后曾为 504 行；通过新增 `WorkspacePanel.tsx`、将解释器 ref 移入 `useServerCompareView` hook、移除已迁移的未使用导入后降至 498 行，其余新增/修改文件均 ≤500。

## 4. 未测项与说明

- **真实外部服务**：未调用真实 DeepSeek、在线极速数据 API 或真实网络凭据；全部自动化/Playwright 使用受控 mock OpenAI、临时 SQLite、本地模拟车次与确定性检索编码器。固定 ¥ 样例为真实后端规划/推荐/结果集/采用路径注入固定候选数据，不是线上实时票价。
- **跨进程/并发**：沿用单机单进程范围，未新增多进程并发采用/同刻多请求压力测试；`save_trip` 条件更新与版本冲突语义沿用既有事务实现。
- **浏览器视觉**：保留全部既有截图基准且未改基准文件；未新增新截图基准，仅新增功能性 Playwright 断言。
- **后续票范围**：未实现 #27 保存/续编管理、#28 模拟票务交易；对比采用只更新草稿计划与画布，不生成订单/票据。
- **既有仓库根行数例外**：`experiments/railway/tests/test_validation.py`（597）与 `test_live.py`（560）为 #12 既有文件，非本票新增/修改，未在本次处理。
- **待用户知悉协议**：本票未新增协议字段，仅修正实现与文档事实；既有 W09 协议补充（`CanvasData.comparison`、`focus["planning_result_sets"]`、工具启用、`PlanChanges.selection`、确定性文字采用/组合）仍保留“待用户知悉”标记。
