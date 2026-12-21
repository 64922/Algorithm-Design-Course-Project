# W08 票 #24（[T23] 智能体与行程规划画布联动）验证记录

本文件记录 `#24` 的实现范围、共享用例、协议补充（待用户知悉）、逐条验收对应测试、真实命令结果、失败与修复记录、未测项与待确认项。仅实现 `#24`；未实现 `#14` 在线查询、`#25` 组合对比、`#27` 保存管理与 `#28` 票务交易，未修改或关闭 GitHub issue，未 push、未合并 main。

- 分支：`codex/w08-t23`（独立工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w08-t23`）
- 起点：集成分支 `codex/railmind-integration` @ `27662b1c92d59e29994c8284c8c43ff7094b167e`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：无新增表/列/迁移，head 仍为 `0006_tool_executions`；只复用既有 `trips/trip_segments/trip_legs/trip_passengers/passengers` 与 `conversation_states.focus/result_refs` JSON
- 默认测试不触网、不调用真实 DeepSeek/在线铁路 API、不消耗额度；使用临时 SQLite、固定时钟、受控模型/合成 `TrainLookup`/本地模拟报价

## 1. 实现范围与模块

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/app/planning/canvas.py`、`canvas_protocol.py` | 严格 `extra="forbid"` 的 `CanvasData`/`CanvasSegment`/`CanvasLeg`/`CanvasOption` 等协议模型（拆分至 `canvas_protocol.py`）与 `build_canvas`；汇总真实总价/人均/耗时/预算差额（负数超出）、来源、查询时间、冲突/待核实/覆盖说明、推荐/已选方案标识；`source`/`coverage_note`/`disclaimer` 按实际 planning_result/legs 来源生成，在线来源标明时效与缺失未知、不硬编码本地模拟；经停 `stops` 缺失保持 `null`，价格/余票未知保持 `null`；不编造字段 |
| `backend/app/planning/modification_schemas.py` | 修改入参严格校验（`PlanChanges`、`BudgetChange`、`SegmentChange`、`StayExtension`；`departure_dates` 别名、位置/重复/未知字段/空修改拒绝、`passenger_count` 与 `passenger_ids` 互斥、预算作用域校验） |
| `backend/app/planning/modification.py`、`modification_plan.py` | 文字 `modify_trip` 工具与 `PATCH /api/trips/{id}` 共用修改用例（变更应用与校验辅助拆分至 `modification_plan.py`）：计划副本应用变更、受影响段计算、未受影响且已有区间段锁定、仅重查受影响段（`PlanningService(reuse_locked_legs=True)` 复用候选收集/搜索锁定机制）、忽略硬预算可行性判断与原车次/席别优先保留、预算超出保留方案并写负差额/预算冲突、原子 `save_trip` revision+1、失败/冲突/取消不写库、`stay_extension` 仅顺延后续段日期与时间窗当地日期 |
| `backend/app/planning/service.py` | 新增 `plan_trip(..., reuse_locked_legs=False)`：锁定段不调用铁路 lookup，不扩展中转；未受影响段作为锁定区间参与全程评估复核 |
| `backend/app/railway/service.py` | 新增只读 `stops_for(candidate_ids, source=..., cancel_check=...)`：本地候选读取模拟车次经停（缺失/损坏保持 `null`）；在线候选走只读 `/train/line` 网关（失败/缓存未命中保持 `null`，本地锁定区间回退本地真实经停） |
| `backend/app/trips/service.py` | `create_trip` 支持 `trip_id` 可选参数供草稿按绑定 ID 持久化；既有保存原子性不变 |
| `backend/app/agent/trip_plan_intent.py`、`trip_plan_fields.py` | 确定性工具规划器构造 `plan_trip`/`modify_trip` 任务（字段/槽位解析辅助拆分至 `trip_plan_fields.py`）：`PLAN_TRIP` 单程/往返（`return_date` 或原文往返/回程；缺失返程日按出发+1 天规划默认；同日 `周日回/第二天回/往返` 且非当天往返回退 +1 天）、人数 1～5、预算映射（`amount_fen`/`total_fen`/`per_person_fen` 与作用域/偏好归一）、席别/车型/到发时间窗；`MODIFY_TRIP` 由当前绑定 active plan 与本轮字段/原文构造人数/预算/席别/段日期/时间窗/`stay_extension` changes（相同 segments 赋值分支已合并）；缺活动计划、缺核心槽位、解析冲突不派发 |
| `backend/app/agent/trip_tool_handlers.py` | `plan_trip`/`modify_trip`/`get_trip` 真实 handler：草稿 ID/版本绑定、乘客种子与 DB 昵称、新计划 DRAFT 持久化与返回扩展 `PlanTripData`；modify 授权/版本/冲突错误映射、取消前复核不写入、返回扩展 `ModifyTripData`；`plan_trip`/`modify_trip` 画布经停按当前来源查询，`modify_trip` 在得到新 legs 后按新 candidate_ids 查询经停；随机不存在乘客兼容旧测试不持久化；共享 `context_source` 与 `error_result` 辅助 |
| `backend/app/agent/tool_registry.py`、`tool_schemas.py` | 启用 `modify_trip` handler；`AgentContext` 新增默认 `None` 的 `draft_trip_id` 与可选 `cancel_event`；扩展 `PlanTripData`/`ModifyTripData` 向后兼容字段（`plan`、`planning_result`、`affected_segments`、`result_set_id`、`canvas`） |
| `backend/app/agent/tool_planner.py`、`tool_stage.py` | 规划器接入 PLAN/MODIFY；每轮生成 `draft_trip_id` 加入授权与版本绑定（revision=1），授权 1～5 模拟乘车人；`result_refs` 同一 trip 采用最后一条 revision 为当前绑定（保留历史 refs）；工具阶段提取画布更新 |
| `backend/app/agent/tool_state_records.py`、`repository.py`、`manager.py`、`manager_runtime.py` | 从成功 `plan_trip`/`modify_trip` 结果提取唯一画布更新；`RunManager`（生命周期/事件混入拆分至 `manager_runtime.py`）在任务事件之后、`message.delta` 之前发出一次 `canvas.updated`（取消/失败不发射）；成功完成时在既有持久化事务写入 `focus["last_canvas"]`、`focus["active_plan"]` 并追加 `result_refs` 最新 trip 引用，不改 `last_knowledge_qa`/`conversation_branches` 等无关状态；失败/取消不提交；已删除无调用方的 `apply_tool_records_to_focus` |
| `backend/app/api/trips.py`、`api/router.py` | `GET /api/trips/{id}` 返回 `plan/revision/canvas`，画布按实际来源与在线/本地经停构造；`PATCH /api/trips/{id}` **强制要求** `expected_revision`/`revision`（缺失 422）与 `changes` 或平铺已知字段，支持可选 `conversation_id`；复用应用装配的在线客户端/设置，来源遵循显式会话或绑定会话 `focus["railway_source"].mode`，否则服务端默认（有凭据在线优先，不因失败降级本地）；成功返回扩展结果，409 版本冲突带 `latest_trip_id`/`latest_revision`，409 `PLAN_CONFLICT` 原计划保留，在线失败返回 503 脱敏错误且原计划保留，422 非法；成功后仅同步确实引用该计划的匹配会话（显式会话时只该会话），不碰历史消息/分支/订单/无关会话 |
| 文档 | `docs/api.md`、`docs/tools.md`、`docs/database.md` 均新增“W08 #24 实现补充（待用户知悉）”章节 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/canvas.ts`、`canvasProtocol.ts` | 协议解析/类型/来源标签与金额格式化拆分至 `canvasProtocol.ts` 并由 `canvas.ts` 重导出；严格解析 `CanvasData` 为 camelCase、拒绝损坏字段/枚举/经停/负数预算差额误判；`tryParseCanvasUpdatedPayload` 校验 `plan_id`/`revision`/`canvas` 一致性；`CanvasRevisionGate` 按 `plan_id`/`revision` 单调并记录当前 plan，跨 plan 旧事件/已出现过的旧计划默认拒绝、仅显式允许的当前合法全新计划可切换；`modifyTrip`/`getTrip`/`getConversationCanvas`（会话 `state.focus.last_canvas`/`active_plan` 恢复）；来源中文标签（`ONLINE_JISU`="在线查询"、`LOCAL_SIMULATED`="本地模拟"） |
| `frontend/src/services/canvasDraft.ts` | 服务器画布到编辑草稿映射、`buildCanvasChanges`（人数/日期/席别/预算/标题 → PATCH `changes`）、本地校验与“暂估”超预算差额计算 |
| `frontend/src/services/useServerCanvas.ts`、`canvasSnapshotView.ts` | 全局/跨执行画布状态与版本门控（当前计划 + 最高版本 + 仅当前执行可带允许新计划）、分支快照视图恢复（拆分至 `canvasSnapshotView.ts`，仅恢复对应版本画布、不降低已接受最高版本、不写后端）、打开/刷新/重连从会话 `last_canvas` 与 `GET /trips/{id}` 仅应用更新版本、新画布自动打开正式画布 |
| `frontend/src/services/formalRunEvents.ts`、`formalRun.ts` | 处理 `canvas.updated`：严格校验负载，同时校验当前执行/会话 `entryKey` 与停止/终态状态，停止中的执行、旧执行与会话切换后的迟到事件不应用，非法负载忽略并提示，经 `deps.applyCanvas` 携带 `runId`/`entryKey`/允许新计划标记交给 App 门控 |
| `frontend/src/services/canvasSnapshot.ts` | 分支画布快照扩展可选 `serverCanvas`/`serverRevision` 严格校验，旧快照仍有效，非法整份忽略 |
| `frontend/src/planner/ServerPlanner.tsx`、`Editor.tsx`、`planner.css` | 正式画布复用已验收 `.planner`/54% 面板/`.prCover`/`.prFilters`/`.prTitle`/`.stubRail`/`.prTimes`/`.prStops`/`.prCosts`/`.prDock`/`.prEditor` 样式与 DOM 结构：真实总价/人均/预算差额、来源与查询时间、冲突/待核实/覆盖说明、每段每区间真实车次/本地时刻/跨日/同站换乘/耗时、席别/余票/价格缺失明示、经停真实列表或“经停信息不可用”；沿用 Editor 编辑器（本地暂估、放弃不调后端、应用 PATCH 带 expected revision、加载中禁用、409 保留原计划并提示最新版本可加载最新、失败保留草稿重试、人数/日期/席别/预算映射 changes）；保存/交易按钮保持“保存与交易由后续票接入”，不伪造已保存或订单 |
| `frontend/src/main.tsx`、`conversations.ts` | 正式入口接入 `useServerCanvas`、事件/恢复/分支快照联动与画布渲染；`applyCanvas` 校验 meta 中 `entryKey`/当前活跃 `runId` 后才交给门控；`ApiError` 保留 409 `latestRevision`/`latestTripId`；保留离线 Planner/七场景代码路径与基准不修改 |
| `frontend/tests/w08_plan_canvas.py`、`services/canvas.test.ts` | 正式画布真实后端 + 受控模型（mock OpenAI）Playwright 流程及前端单测 |

## 2. 共享约定与关键口径

- **画布权威视图**：`CanvasData` 严格字段与共享约定一致；`budget_difference_fen` 为预算上限减实际值（负数表示超出，例如 `-1600` 即超出 16.00 元）；`conflicts` 含预算冲突与差额说明，`pending` 含价格/余票待核实，`coverage_gaps`/`coverage_note`/`disclaimer` 明示覆盖范围；`source`/`queried_at` 真实来源与时间，且 `source`/`coverage_note`/`disclaimer` 按实际规划/区间来源生成（在线来源标明在线查询/时效/缺失未知，不硬编码 LOCAL_SIMULATED）。
- **修改用例单一实现**：工具 handler 与 REST PATCH 均调用 `app.planning.modification.modify_trip`，内部复用既有 `CandidateCollector`/`PlanningService`/`search_options` 锁定机制与 `trips_service.save_trip`，不新增第二套规划/执行路径。
- **仅重查受影响段**：预算/标题/最短停留修改不触发任何 lookup；日期/席别/全局人数/约束修改标记对应段；`stay_extension` 仅标记到达城市之后的段（起点城市则全部）；未受影响段保留区间作为锁定 legs，测试以计数 `CountingLookup` 断言 lookup 仅发生在受影响路线与日期。
- **冲突与失败语义**：revision 冲突 `CONFLICT/REVISION_CONFLICT`（PATCH 409 带最新标识）、不可行 `CONFLICT/PLAN_CONFLICT`（PATCH 409）、非法 422；失败/冲突/取消均不部分写入，原计划保持；取消/停止在工具写入前复核取消标记，晚到结果不落库、不发画布事件、不提交会话状态。
- **历史与订单隔离**：工具与 PATCH 只写计划表/会话当前绑定，不修改 `messages`、分支树 `conversation_branches` 或订单/票据；PATCH 只同步确实引用该计划的匹配会话（显式 `conversation_id` 时只该会话），无关会话不变；保存/交易后续接入。
- **版本门控与来源一致**：`PATCH` 必须携带 `expected_revision`；REST GET/PATCH 复用应用在线客户端并按绑定会话来源/服务端默认选择在线或本地，在线失败返回 503 脱敏错误并保留原计划，绝不静默降级本地；前端门控同时验证当前执行 `runId`、会话 `entryKey`、停止/终态与跨 `plan_id` 旧计划，旧执行/旧计划迟到事件和已停止/已取消事件不能覆盖当前活跃计划。
- **离线行为与截图基准**：已验收 `Planner.tsx`、离线 `Editor` 分支、`model.ts` 和既有截图基准文件未修改；离线七场景（含三人预算 2000 元 ¥2016 / 超出 ¥16）由 `frontend/tests/planner.py` 与 `preview.py` 复验通过。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | 注册 `plan_trip` 与 `modify_trip`；画布直接校验改动；文字与画布共用修改用例；PATCH 带 revision，冲突 409 返回最新标识 | `backend/tests/test_tool_registry_graph.py::test_registry_marks_only_delivered_capabilities_available_and_never_fakes_success`（modify_trip 启用）；`test_w08_plan_canvas_planner.py`（PLAN/MODIFY 任务构造与映射）；`test_w08_plan_canvas_modification.py`（共享用例预算/南京/起点/冲突）；`test_w08_plan_canvas_api_tools.py::test_trip_get_and_patch_rest_contract_conflict_and_validation`（GET/PATCH 200/409 `REVISION_CONFLICT` 带 `latest_trip_id`/`latest_revision`/409 PLAN_CONFLICT/422/404、平铺字段与未知字段）；`test_w08_plan_canvas_api_tools.py::test_plan_trip_and_modify_trip_handlers_persist_and_report_conflicts`；`test_w08_plan_canvas_flow.py`（文字 plan_trip → modify_trip 与 PATCH 同步绑定同计划版本）；`frontend/src/services/canvas.test.ts`（PATCH expected_revision、409 latest、草稿 changes 映射）；`frontend/tests/w08_plan_canvas.py`（画布编辑 PATCH、409 保留原计划并加载最新） |
| 2 | 多人往返、多城市、单程、跨夜、同站换乘真实报价呈现；来源、经停、余票缺失明示 | `test_w08_plan_canvas_api_tools.py`（真实种子武汉↔上海三人往返总价 222600、人均 74200、预算差额 -22600、冲突含 226.00、来源/经停字段）；`test_w08_plan_canvas_flow.py`（真实 SSE 画布总价/差额/来源）；`test_w08_plan_canvas_modification.py::test_canvas_covers_multicity_transfer_cross_night_and_missing_data`（多城市、同站换乘等待/耗时、跨夜 UTC 到发/次日、经停列表与 `null`）；`::test_canvas_marks_missing_price_remaining_stops_as_unknown_not_fabricated`（价格/余票/经停缺失明示与 pending）；`test_w08_plan_canvas_planner.py`（单程/往返）；`frontend/tests/w08_plan_canvas.py`（正式画布来源“本地模拟”、查询时间、经停信息不可用、余票、总价/超出）；离线 `planner.py`/`preview.py` 复验报价与跨日/换乘/经停 |
| 3 | 草稿可放弃；提交仅重查受影响段并复核全程；南京多停留一天仅顺延后续段；冲突保留原计划 | `test_w08_plan_canvas_modification.py::test_modify_trip_budget_only_keeps_legs_without_requery_and_reports_difference`（预算修改 0 次 lookup、保留区间、负差额与预算冲突）；`::test_stay_extension_nanjing_only_shifts_following_segments_and_queries_them`（仅第 2/3 段查车、日期与时间窗顺延、第 1 段日期与区间保留）；`::test_stay_extension_at_origin_shifts_all_segments`；`::test_modify_trip_infeasible_conflict_and_stale_revision_preserve_original`（不可行/旧版本均不写库，原计划与区间保留）；`frontend/tests/w08_plan_canvas.py`（放弃修改不产生 PATCH、应用只提交一次带 revision，PATCH 409 保留原计划）；`frontend/src/services/canvas.test.ts`（放弃/暂估/冲突） |
| 4 | SSE 画布更新携计划 ID 与版本；旧查询迟到、停止和断线不覆盖新计划，不改历史消息和订单 | `test_w08_plan_canvas_flow.py::test_chat_plan_and_modify_emit_canvas_updated_and_persist_state`（`canvas.updated` 位于 task.completed 后、message.delta 前，恰一次，`plan_id`/`revision`/`canvas`，focus `last_canvas`/`active_plan`/`result_refs` 追加且旧消息不变）；`::test_cancel_during_plan_trip_and_failed_modify_do_not_emit_canvas_or_overwrite`（取消不写计划/不发画布/不提交状态；修改不可行不发画布且原计划/历史消息保留）；`::test_patch_canvas_syncs_conversation_binding_without_touching_messages_or_branches`；`frontend/src/services/canvas.test.ts`（`CanvasRevisionGate` 单调拒绝旧版本、`canvas.updated` 负载校验/非法与停止不应用、快照兼容）；`frontend/src/services/canvasSnapshot.test.ts`；`frontend/tests/w08_plan_canvas.py`（刷新/重连从 `last_canvas`/GET 恢复最新版本且历史消息前缀不变） |
| 5 | 复用七场景、原 54% 面板及原截图，验证三人预算 2000 元 ¥2016/超出 ¥16，确认保存与交易由后续票接入 | `frontend/tests/planner.py` 通过（离线七场景、原 2016/超出 16 断言、原 `planner-C.png` 截图逐字节一致）；`frontend/tests/preview.py` 通过（首页/规划/离线回归/截图基准未修改）；`frontend/tests/chat.py`、`streaming.py`、`branch_recovery.py` 通过；`frontend/tests/w08_plan_canvas.py` 断言正式画布保存按钮仍为“保存计划”、点击提示“保存与交易由后续票接入”、不生成订单/不改为已保存；正式入口复用 `.planner`/`.prEditor` 等已验收样式与 DOM |
| 6 | 可观察结果/自动化验证；独立环境项目检查；记录失败、未测与不伪造 | 本文件第 4～7 节 |

## 4. 真实检查命令与结果

所有后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录执行并在工作树内 `npm run build` 生成自己的 `dist`。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 190 source files`（合并 #14 与审查修复拆分后复验；原 #24 分支记录为 177） |
| `backend` | `python -m pytest -q tests/test_w08_plan_canvas_modification.py tests/test_w08_plan_canvas_api_tools.py tests/test_w08_plan_canvas_planner.py tests/test_w08_plan_canvas_flow.py` | `14 passed in 9.67s` |
| `backend` | `python -m pytest -q`（全量，最终复跑） | `535 passed in 368.72s (0:06:08)` |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 12 passed (12)`、`Tests 69 passed (69)`（W08 审查修复新增/更新用例后复验；原 #24 分支记录为 66） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告，`dist/index.html` 生成） |
| 仓库根 | `python frontend/tests/planner.py` | 退出码 0；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan`（含 `planner-C.png` 基准） |
| 仓库根 | `python frontend/tests/chat.py` | 退出码 0；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| 仓库根 | `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | `python frontend/tests/streaming.py` | 退出码 0；`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| 仓库根 | `python frontend/tests/branch_recovery.py` | 退出码 0；`OK: branch edit/regenerate versions with followups and canvas snapshots, view-only switch, version feedback and copy, refresh restore, versioned retry, disconnect without duplicate POST, stop preserving draft and partial` |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 退出码 0；`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery` |
| 仓库根 | 真实物理行数检查（`(Get-Content $file).Count`，`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`/`migrations`，含新增拆分文件） | 全部 380 个 `.py/.ts/.tsx` 文件 ≤500 行（最大 `frontend/src/main.tsx` 500、`backend/tests/test_online_railway_source_switch.py` 490、`frontend/src/services/canvas.test.ts` 481；拆分后 `canvas.ts`/`canvasProtocol.ts`、`trip_plan_intent.py`/`trip_plan_fields.py`、`modification.py`/`modification_plan.py`、`canvas.py`/`canvas_protocol.py`、`manager.py`/`manager_runtime.py` 均 ≤500；仓库根全量扫描另见审查修复记录：`experiments/railway/tests/test_validation.py` 597 与 `test_live.py` 560 为 #12 既有文件、不属于 W08 改动范围且未修改） |

### 前端正式画布测试的受控方式

`frontend/tests/w08_plan_canvas.py` 使用 `streaming_mock._mock_openai` 提供本地 mock OpenAI 兼容流式服务（不触网、不消耗 DeepSeek 额度），并用 `streaming_mock._running_service` 启动真实后端（临时 SQLite，预置本地模拟车次 2027-01-08～10），由真实 `plan_trip`/`modify_trip` 工具按本地模拟固定数据报价并产生真实 SSE 事件；断言同时对照真实 `GET /api/trips/{id}` 与 `GET /api/conversations/{id}` 状态，非 mock 后端。`frontend/src/services/canvas.test.ts` 覆盖解析、门控、REST 409、草稿映射、快照扩展与 `canvas.updated` 负载处理。

## 5. 失败原因与修复记录

- **后端新增用例首轮**：`test_w08_plan_canvas_modification.py` 首次运行 5 项失败，原因分别为测试辅助 `prepare_database` 误将 `Settings` 当 `Database` 使用、合成跨夜车次出发日期与段日期不一致、以及合成测试 lookup 未限制可选日期导致“不可行”未触发；修正夹具日期/能力边界后 6 项通过（未放宽产品断言）。
- **计划绑定授权**：NL 端到端首轮 `plan_trip` 被任务图以 `UNAUTHORIZED_OBJECT` 拒绝，原因是计划内模拟乘车人 ID 未授权；按共享约定为 `build_agent_context` 授权 1～5 号模拟乘车人后通过；既有测试同步更新旧的“modify 不可用/仅冲突取消版本”断言以匹配新契约。
- **旧测试调整（新契约变化，不弱化）**：`test_tool_registry_graph.py` 将 `modify_trip` 移入已交付可用列表；`test_tools_review_hardening.py` 旧断言更新为包含 `draft_trip_id` 及最新 trip revision 绑定（对应 #24“旧 refs 保留、最新为当前绑定”）。
- **前端首轮 E2E**：正式画布未出现，原因是 `parseCanvasData` 将 `budget_difference_fen` 负数按默认 `min=0` 拒绝导致 `canvas.updated` 负载被忽略；修正为允许负数预算差额并加入单测后，正式画布出现。
- **PATCH 后文字修改版本冲突**：E2E 发现直接 PATCH 修改计划后会话 `result_refs` 仍绑定旧 revision，后续自然语言 `modify_trip` 因版本冲突失败（不覆盖新计划）；按“文字和画布操作同一计划版本”补充 PATCH 成功后同步匹配会话的 `focus.active_plan`/`last_canvas`/`result_refs`（不触碰消息/分支/订单），并新增接口级 `test_patch_canvas_syncs_conversation_binding_without_touching_messages_or_branches` 回归。
- **刷新恢复画布自动展开**：正式会话刷新后从 `last_canvas`/GET 恢复较新画布但不显示，原因是恢复不改变 `mode`；将画布接受回调接入打开画布状态，刷新/重连恢复后正式画布自动展示，旧分支快照仍按快照 `mode` 恢复。
- **前端类型/行数**：`ApiError` 扩展字段初版变量遮蔽已修复；`main.tsx` 曾达 502 行，经压缩导入/快照行与拆分 hook 后保持 ≤500 行；全部新增/修改源与测试文件复核 ≤500 行。

## 6. 未测项

- **真实外部服务**：未调用真实 DeepSeek 模型或在线铁路 API（#14 不属本票），默认测试与 E2E 使用受控模型/mock OpenAI 与本地模拟铁路数据；真实 DeepSeek 对本轮新增画布工具结果/追问表达质量未做实测。
- **在线来源切换与在线经停/余票**：`CanvasData.source`/`CanvasLeg.source` 使用 `DataSource` 枚举，为 #14 预留 `ONLINE_JISU` 兼容，但本票未实现在线客户端、授权降级或在线经停补全（#14 范围）；当前正式画布经停来自本地模拟库，`stops=null` 明示不可用。
- **保存管理与票务交易**：未实现 #27 保存计划读写/管理、`#28` 订单票据；保存/交易按钮按约定提示“后续接入”，未验证真实保存或订单生成；订单表在本分支尚未交付（数据库计数断言为上界验证）。
- **组合对比**：`#25` 组合方案对比不属本票；正式画布“对比方案”按钮提示后续接入，未实现候选组合对比工作台。
- **多用户/并发**：本机单用户单进程范围；未做 SQLite 多进程并发 PATCH 压测；PATCH 同步匹配会话绑定按单用户设计，若未来多用户需改为显式会话归属（见待确认项）。
- **完整真实浏览器强杀断线**：断线续订/重连恢复由既有后端/前端恢复测试与本票 Playwright 刷新恢复覆盖，未强杀真实进程模拟；旧查询迟到/取消事件顺序由后端与 Vitest/单元级门控断言覆盖。
- **其他未改脚本**：未改动 `scripts/check.ps1`；已运行 `docs/agents/implement-spec.md` 之外要求的相关后端/前端/Playwright 检查，未重新运行本轮未涉及的语音/实验室/知识 E2E 脚本（`voice.py`、`studio.py`、`knowledge_qa.py` 等）。
- **真实三场景组合**：离线七场景由已验收 `planner.py`/`preview.py` 保持；正式画布多城市/同站换乘/跨夜/经停缺失通过后端合成固定数据与正式单程往返 E2E 组合验证，未在正式入口逐一发送自然语言生成多城市/换乘场景（多城市自然语言规划不在确定性规划器构造范围，契约要求不足时不强猜）。

## 7. 待用户确认项（新增协议/实现补充）

以下为向后兼容新增/实现补充，已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 标明“W08 #24 实现补充（待用户知悉）”，尚未获得用户明确确认：

1. **新增/补全端点与错误字段**：`GET /api/trips/{id}` 返回 `plan/revision/canvas`；`PATCH /api/trips/{id}` 请求必须携带 `expected_revision`（别名 `revision`，缺失返回 422）与 `changes`/平铺已知字段，并支持可选 `conversation_id`，响应 `plan/revision/changes/affected_segments/planning/canvas`；409 `REVISION_CONFLICT` 错误体新增 `latest_trip_id`、`latest_revision`，409 `PLAN_CONFLICT`，在线失败新增 503 脱敏 `RAILWAY_*` 错误并保留原计划。
2. **画布协议与 SSE**：`CanvasData`/`CanvasSegment`/`CanvasLeg`/`CanvasOption` 字段、`budget_difference_fen` 负数语义、`stops=null`/价格/余票 null 未知；`source`/`coverage_note`/`disclaimer` 随真实来源生成（在线来源不宣称本地模拟）；SSE `canvas.updated` 事件及 `{plan_id,revision,canvas}` 负载；会话 `focus["last_canvas"]`、`focus["active_plan"]` 与追加式 `result_refs` 绑定约定（冲突 revision 仅在 `active_plan` 确认最新版本时绑定，保留加固拒绝语义）；前端跨 plan/跨执行门控与分支快照仅本地恢复。
3. **工具启用与扩展**：启用 `modify_trip`；`PlanTripData`/`ModifyTripData` 新增可选字段；`AgentContext.draft_trip_id`/`cancel_event`；`plan_trip` 成功时持久化 DRAFT 计划（随机不存在乘客的纯 `TripPlan` 兼容不持久化）；`modify_trip` 修改预算超出时保留最便宜/原车次方案并记录负差额与预算冲突；`stay_extension` 未知城市返回校验错误（422/工具 INVALID_PARAMS）；确定性规划器对往返缺失返程日按出发+1 天、同日“周日回/第二天回/往返”且非当天往返回退 +1 天等明确规划默认。
4. **PATCH 会话绑定同步与来源**：`PATCH /api/trips/{id}` 成功后只对确实引用该计划的匹配会话同步 `focus.active_plan`/`focus.last_canvas`/`result_refs`（`bump_revision=False`，不改消息/分支/订单/无关会话），并支持可选 `conversation_id` 显式限定；PATCH 按该计划绑定会话 `focus["railway_source"].mode` 或服务端默认选择 REST 来源（有凭据在线优先，在线失败返回 503 不降级本地改写）；`expected_revision` 已改为必填。若用户希望多用户隔离或由显式会话参数驱动变更来源/同步策略，可按最小改动调整方案而不影响计划表与画布数据。
5. **正式画布编辑器范围**：沿用原 Editor 样式与人数/日期/席别/预算/偏好交互，正式模式仅映射契约支持的 changes；候选车次/席别锁定换车未接入新后端提交协议，仅展示已选方案与真实候选说明；保存/交易保持提示后续接入。

## 8. 最终合并与复验记录

- 合并后 W08 审查修复（`codex/w08-review-fixes`，详见 `docs/w08-review-fixes.md`）：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 190 source files`；W08 定向用例 `66 passed in 39.90s`；`python -m pytest -q` 最终 `587 passed in 392.02s (0:06:32)`；前端 `npm test` → `Test Files 12 passed (12)`、`Tests 69 passed (69)`、`npm run build` 通过；`w08_plan_canvas.py`、`planner.py`、`chat.py`、`streaming.py`、`branch_recovery.py`、`preview.py` 全部通过，既有截图基准未修改。
- 原先 #24 分支合并前记录：`535 passed in 368.72s (0:06:08)`、`14 passed in 9.67s`、`Tests 66 passed (66)`（仅作历史记录，以合并后复验结果为准）。
- 完成前执行 `git merge codex/railmind-integration --no-edit` 同步集成分支（本地集成分支 tip 与起点 `e206e8a` 一致时无新提交可合并；最终提交 SHA 与分支见交接报告）。
- 未 push、未合并 main、未修改或关闭任何 GitHub issue；W08 范围工作树所有改动/新增源文件与测试文件真实物理行数均 ≤500 行（380 个文件，最大 500）。
