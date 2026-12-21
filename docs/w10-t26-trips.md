# W10 票 #27（[T26] 我的行程与持久化管理）验证记录

本文件记录 `#27` 的实现范围、共享语义与协议补充（待用户知悉）、逐条验收对应自动化证据、真实运行命令与结果、失败与修复、未测项与待确认项。仅实现 `#27`；未实现 `#28` 订单/票据交易，未创建 `orders`/`tickets` 表或迁移；未 push、未合并 main、未修改或关闭 GitHub issue。

- 分支：`codex/w10-t26`（独立工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w10-t26`）
- 起点：集成起点 `c4cf50e98746f6527134445a04082bf5cd713604`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：#27 本票交付时无新增表/列/迁移，当时 head 为 `0006_tool_executions`；W10 集成 #28 后迁移 `0007_orders_ticketing` 为当前 head（#27 本身仍无迁移，只复用既有 `trips/trip_segments/trip_legs/trip_passengers/passengers` 与 `conversation_states.focus/result_refs` JSON）
- 默认测试不触网、不调用真实 DeepSeek/在线铁路 API、不消耗额度；使用临时 SQLite、固定/注入时钟、受控 mock OpenAI 与本地模拟车次

## 1. 实现范围与模块

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/app/trips/plan_mapping.py` | 计划持久化行↔`TripPlan` 转换拆分（`plan_from_trip`、`load_trip_plan`、段/区间构造、乘车人解析、时间戳归一）与严格 `TripSummaryRecord`（含 `cities`/`departure_date`/`end_date`/`passenger_count`/`passenger_names`/`segment_count`/`total_price_fen` 未知为 `null`） |
| `backend/app/trips/management.py` | 行程管理领域用例：`mark_trip_saved`（DRAFT→SAVED，可带标题更新）、`rename_trip`、`copy_trip`（新独立 ID、`revision=1`、状态 DRAFT、独立段/区间/关联行、引用同一批 passengers）、`delete_trip`（仅级联 trips/trip_segments/trip_legs/trip_passengers，保留 passengers/其他计划/未来订单）、`list_trip_summaries`（标题/城市搜索、严格摘要、按更新时间/创建时间/id 排序）；全部条件更新 `revision`、使用注入时钟、同一事务 flush/提交、失败回滚 |
| `backend/app/trips/primitives.py`、`schemas.py`、`service.py` | 新增统一 `validate_trip_title`（去空白后非空且 ≤200，供保存/重命名/复制与现有 schema 校验共用）；`service.py` 改为复用映射与重导出管理用例，保留既有 `create_trip/get_trip/save_trip` 原子语义；删除/隐藏超出单票范围的数据库列扩展 |
| `backend/app/planning/modification_plan.py`、`adoption.py` | 修改出行内容（非仅标题修改或 selection 采用）将 `SAVED` 计划状态置回 `DRAFT`（“修改出行内容后按规划中显示”）；仅标题修改保留原状态 |
| `backend/app/conversation/trip_binding.py` | 会话计划绑定读写共用：`bound_to_trip`/`matching_states`/`sync_conversation_binding`/`clear_conversation_binding`（同步 active_plan/last_canvas/追加 result_refs；删除计划时清 active_plan/last_canvas 并移除该计划引用，不碰消息/分支）；续编基线 `trip_resume_baseline` 读写/刷新/清理（另存副本恢复原计划，待用户知悉） |
| `backend/app/api/trip_support.py`、`backend/app/trips/canvas_view.py` | REST 共享辅助：应用装配数据库/铁路服务/注入时钟、统一 `error_body` 错误响应、统一 `TripGetResponse`；按实际来源只读重建画布的共享逻辑移至 `trips/canvas_view.py`（REST 与工具共用；在线经停/规划网络调用均在 SQLite 写事务关闭后执行） |
| `backend/app/api/trip_management.py` | 新增 `GET /api/trips`（可选 `q`，返回注入时钟当地 `today` 与摘要列表）、`POST /api/trips/{id}/copy`（201 返回 `{plan,revision,canvas}`，可选 `conversation_id` 同步绑定副本）、`DELETE /api/trips/{id}?expected_revision=n`（204，冲突 409 带最新版本，清除绑定会话）；严格 `extra="forbid"` 与 404/409/422 中文错误体 |
| `backend/app/api/trips.py` | `PATCH /api/trips/{id}` 扩展：`status="SAVED"`（可带 `title`）与仅标题重命名走专用领域用例，不再重新规划/查询；保留既有 `changes`/平铺字段修改、`selection` 采用、来源/在线失败语义与 409 `REVISION_CONFLICT`/`PLAN_CONFLICT`；保存/重命名同步匹配会话绑定；`planning` 字段对保存/重命名返回 `null`，既有修改路径仍非空 |
| `backend/app/api/conversations.py` | `POST /api/conversations` 新增可选 `trip_id`：读取最新 revision、构建 canvas、创建独立新会话并绑定 `focus.active_plan`/`focus.last_canvas`/`result_refs`（默认标题用计划标题）；仅显式调用，用于用户主动“继续规划/续编” |
| `backend/app/api/router.py` | 挂载行程管理 REST router |
| `backend/app/agent/trip_management_handlers.py` | 启用 `list_trips`/`save_trip`/`rename_trip`/`copy_trip`/`delete_trip` 真实 handler（`get_trip` 既有）：上下文授权与版本绑定、条件写入、冲突带最新 revision、严格标题/参数校验、取消标记检查、缺失/数据库不可用映射、取消不写入；保存/重命名同步当前绑定会话；删除清理匹配会话绑定 |
| `backend/app/agent/tool_registry.py` | 注册上述五个真实 handler；工具白名单仍 22 项、无任何交易提交工具；写工具保持 `ToolMode.WRITE`，由任务图校验强制 W07 写保护（分支版本/`write_guard` 返回 `WRITE_REPLAY_FORBIDDEN`） |
| `backend/app/agent/trip_management_intent.py`、`tool_planner.py` | 确定性工具规划器把显式 `LIST_TRIPS`/`SAVE_TRIP`/`RENAME_TRIP`/`COPY_TRIP`/`DELETE_TRIP` 意图映射到工具；仅针对服务端绑定的当前计划（`active_plan`/最新 `result_refs`）派发，无绑定不派发；`LOAD_TRIP` 不从模糊“第 N 个已保存计划”自动装载，遵守“只导入明确选择的计划” |
| 文档 | `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W10 #27 实现补充（待用户知悉）”；本文件记录验收证据 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/trips.ts` | 正式行程服务：严格解析列表摘要/详情/保存/重命名/复制响应为 camelCase（拒绝未知字段、非法枚举/日期/负数金额、计划与画布 revision/ID 不一致）、`fetchImpl` 可注入、错误转换（`ApiError` 保留 409 `latestRevision`/`latestTripId`、`tripErrorKind`/`tripErrorMessage`）；`listTrips`/`getTripDetail`/`saveTrip`/`renameTrip`/`copyTrip`/`deleteTrip` |
| `frontend/src/services/conversations.ts` | 新增 `createConversationForTrip`（`POST /api/conversations` 携 `trip_id`，不改变既有 `createConversation` 契约） |
| `frontend/src/trips/serverTripsModel.ts` | 纯逻辑（可 Vitest 覆盖）：分类口径（DRAFT=规划中 / SAVED 最后出发日≥today=待出发 / <today=已结束）、标题+城市搜索、分类筛选、出发时间/最近修改排序、最近待出发计划横幅与倒计时、无近期自动返回 `null`、日期范围、照片城市、空态文案、时长/停留计算、并排比较指标（实际费用/人均/耗时/席别/日期/车次，不生成排名）、预算展示、席别标签 |
| `frontend/src/trips/ServerTrips.tsx`、`ServerTripDetail.tsx`、`ServerTripDialogs.tsx` | 正式“我的行程”入口：复用已验收 C 版 `trips.css` 与 DOM class/布局/文案（`.trPage/.trWrap/.trC/.trTop/.trTabs/.trBanner/.trFeaturedTools/.trFilters/.trSelection/.trEmpty/.trGrid/.trCard/.trMetrics/.trDetails/.trTime/.trStay/.trModal` 等），支持加载/错误重试/详情加载/比较加载状态；分类/搜索/排序/12 城 CityGallery/照片/空态“开始规划”/倒计时横幅自动收起；详情复用 `ServerPlanner` 票面 `SegmentBlock`（票面、时间线、经停展开且 `stops=null` 显示“经停信息不可用”、城市停留、乘车人与费用、关联订单“暂未关联模拟订单”）；管理/重命名/复制/删除确认/保存确认对话框沿用离线 `LibraryDialog` 文案与样式；复制成功刷新并切到最近修改排序，删除二次确认且仅移除计划 |
| `frontend/src/planner/ServerTicket.tsx`、`serverTime.ts` | 从 `ServerPlanner` 抽出票面 `LegTicket`/`SegmentBlock` 与时间格式化的纯展示组件，供正式画布与正式行程详情共用（DOM/class/样式保持原样） |
| `frontend/src/planner/ServerPlanner.tsx`、`WorkspacePanel.tsx` | 保存按钮由占位改为真实保存流程：DRAFT 新计划直接保存；已保存/修改后的 DRAFT(revision>1) 或从行程库续编的计划弹出“保存行程”（另存为新计划/更新原计划）；保存/复制成功更新画布与按钮（已保存/版本）、失败提示可重试、409 冲突显示最新版本与“加载最新版本”；重复点击已保存不产生重复写入；复制请求携带当前会话 ID 以便服务端切换绑定；支持新计划画布门控 `allowNewPlan` |
| `frontend/src/trips/useResumedTrip.ts`、`services/conversationHistory.ts` | 仅在用户主动点击“继续规划”时读取计划详情与创建带 `trip_id` 的新会话、加载该计划最新 revision 的 plan/canvas、注册服务端会话 ID 保证后续对话/画布使用同一绑定计划；不自动恢复旧会话规划状态；不触碰离线页面路径 |
| `frontend/src/main.tsx`、`AppHeader.tsx` | 仅做必要接线：正式入口在“我的行程”渲染 `ServerTrips`，离线仍渲染已验收 `Trips`；WorkspacePanel 传入当前会话 serverId 与续编计划标识；重置后无消息的续编画布仍显示工作区而不是首页；页头与场景/画布开关抽至 `AppHeader.tsx`，`main.tsx` 降至 485 行（明显低于 500，无单行多语句新增） |

## 2. 共享语义与协议补充（待用户知悉）

已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W10 #27 实现补充（待用户知悉）”，要点：

1. **列表与保存/重命名协议**：`GET /api/trips` 返回 `{today, items}`（DRAFT+SAVED 严格摘要，`total_price_fen` 未知为 null，`today` 来自注入时钟）；`PATCH /api/trips/{id}` 支持 `status="SAVED"`（可选 `title`）与仅标题重命名，响应 `planning` 可为 null、`changes`/`affected_segments`/`canvas` 保持既有结构；版本冲突 409 带 `latest_trip_id`/`latest_revision`；标题非法 422；所有写入条件更新 revision。
2. **复制/删除语义**：复制创建新 ID/revision=1/DRAFT 独立计划（新段/区间/关联行，不携订单/保存状态），默认标题“原名称 · 副本”，可选 `conversation_id` 切换绑定；删除需要 `expected_revision`，只级联计划三张子表，保留 passengers/其他计划/未来订单（未来 `orders.trip_id` 设计为可空 `ON DELETE SET NULL`，本票不创建表），并清除绑定会话的 active_plan/last_canvas/trip 引用。
3. **明确续编**：`POST /api/conversations` 可选 `trip_id` 是正式“继续规划”唯一导入路径；只在用户主动选择已保存/已持久化计划时新建会话并绑定最新 revision/canvas；不自动恢复旧会话状态。
4. **保存确认语义（正式模式）**：画布编辑沿用既有单一 `modify_trip`/`PATCH` 路径即时写入绑定计划（无草案回退）；内容修改使 SAVED→DRAFT；“更新原计划”对当前绑定计划执行 DRAFT→SAVED、同 ID 递增 revision，并刷新该会话续编基线 `focus["trip_resume_baseline"]` 为最近保存内容；“另存为新计划”通过 `copy_trip` 携带 `conversation_id` 与新增可选字段 `restore_original=true`（**待用户知悉**）复制当前修订为独立 DRAFT 副本并切换当前会话绑定到副本，同时在同一事务内将原计划内容/状态恢复为续编基线快照（`restore_original` 缺省 false 保持普通复制语义；原计划 revision 仍按条件更新递增；若之前点击过“更新原计划”，恢复的是最近一次保存版本；缺失会话/基线返回 422）。该新增字段与基线键/恢复行为**待用户知悉**。
5. **工具启用与规划器**：22 项白名单不变；新增五个管理工具真实 handler（连同既有 get_trip 共六个可用），无直接交易提交工具；写工具遵守 W07 写保护（分支重放/编辑重试/`write_guard` 不自动重放）；确定性规划器只对绑定当前计划派发保存/重命名/复制/删除，不从模糊措辞自动装载保存计划。
6. **分类与前端显示口径（待用户知悉）**：DRAFT=规划中；SAVED 且末段结束日期<服务器 `today`=已结束；SAVED 且首段出发日≤当天≤末段结束日=进行中（当天出发显示“今天出发”，此前出发显示“进行中”）；其余 SAVED=待出发。待出发/进行中行程横幅与卡片不显示负倒计时；横幅展示最近待出发/进行中计划倒计时或“进行中/今天出发”，无近期计划/搜索/最近修改排序时自动收起；详情复用既有票面样式并如实展示经停不可用；正式旅行足迹在 #27 无订单票据时显示诚实空态（后续票联动）。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | 接入六个行程管理工具与 REST（GET /trips、GET/PATCH /trips/{id}、POST copy、DELETE），版本与标题校验、409 带最新 revision、422 标题非法、重启保留、extra=forbid、22 工具且无交易工具 | `backend/tests/test_w10_trips_domain.py`（保存 DRAFT→SAVED/时钟/标题校验/重复保存/冲突、重命名保留状态与内容、复制独立行与不共享、删除只级联计划子表保留 passengers、搜索/摘要/未知费用、重启持久化）；`backend/tests/test_w10_trips_api.py`（列表 `today`/搜索/摘要、保存/重命名/复制/删除 200/201/204、409 `REVISION_CONFLICT` `latest_revision`、422 标题空/空白/超长与混用字段、404、会话绑定同步与 copy 重绑/delete 清理）；`backend/tests/test_w10_trips_tools.py`（五个真实 handler 成功/冲突/越权/版本不匹配带最新/标题校验/无结果/取消不写入/数据库不可用、22 工具与写模式、会话绑定同步）；`backend/tests/test_w10_trips_planner.py`、`backend/tests/test_w10_trips_resume.py`（显式续编绑定后对话 `modify_trip` 成功、内容修改 SAVED→DRAFT、再保存/重命名保留 SAVED）；`backend/tests/test_tool_registry_graph.py`、`test_w09_t25_knowledge_linkage.py`、`test_knowledge_qa_api.py` 更新旧不可用断言并保留无交易工具与安全断言 |
| 2 | 后端领域保存/重命名/复制/删除语义、注入时钟、事务原子性、复制独立不携订单、删除不删乘客/不级联订单设计、列表摘要搜索（标题/城市），无新迁移 | `backend/tests/test_w10_trips_domain.py`（各写操作 `now` 注入/`updated_at`/`created_at`、条件 revision、复制段/区间 ID 互斥且 passengers 不变、删除后 `passengers` 5 人与其他计划完整、摘要字段及 `total_price_fen=null`、reopen 持久化）；`backend/tests/test_trips_save_atomic.py` 既有并发/原子回归通过；#27 本身无迁移（交付时 head 为 `0006_tool_executions`；W10 集成 #28 后迁移 `0007_orders_ticketing` 为当前 head） |
| 3 | 前端正式服务接入、严格解析、错误转换、fetchImpl 可注入；ServerPlanner 保存入口真实流程（状态/按钮更新、失败与 409 最新版/加载最新重试）、移除旧占位断言 | `frontend/src/services/trips.test.ts`（严格解析列表/详情/更新、未知/损坏字段拒绝、请求体路径、409 `ApiError.latestRevision`、`createConversationForTrip`）；`frontend/tests/w08_plan_canvas.py` 更新保存断言为真实 DRAFT→SAVED/revision 2/按钮“已保存”，保留其余画布/编辑/409/刷新回归；`frontend/tests/w10_trips.py` 真实保存→重复点击已保存无额外写入、编辑后保存对话框、过期 409 显示最新版本并“加载最新版本”后重试保存成功 |
| 4 | 正式“我的行程”：最近出发倒计时、无近期自动收起、全部/规划中/待出发/已结束分类、名称/城市搜索、出发时间/最近修改排序、12 城照片、空态“开始规划”建首份计划、2/3 计划并列核对实际费用/耗时/日期/车次不排名、详情票面/时间线/经停/城市停留/乘车人与费用 | `frontend/src/trips/serverTripsModel.test.ts`（分类/搜索/排序/倒计时/自动收起/日期范围/照片城市/空态文案/比较指标无排名字段/时长停留/预算）；`frontend/tests/w10_trips.py`（真实后端+受控 mock OpenAI+本地模拟车次：空态点击开始规划建首份计划并保存、列表 4 计划分类计数与筛选、搜索“成都”/不存在清除筛选、两种排序顺序对照后端字段、4 张卡片照片加载与 `CityGallery` 12 城、近期待出发计划横幅“距出发还有 3 天”及已结束/搜索时收起、详情对照 `GET /api/trips/{id}` 画布校验票面车次/2 段/上海停留/经停真实站名或不可用/乘客/费用/暂未关联订单、2/3 计划对比仅展示实际费用/人均/耗时/日期/车次且无排名词） |
| 5 | 正式续编只导入明确选择计划（新会话绑定最新 revision/plan/canvas）、多人续编/改期、更新原计划或另存为新计划、复制独立不携订单、删除确认且不删乘客、重复保存/过期冲突、写保护不重放、既有视觉基准 | `frontend/tests/w10_trips.py`（点击“继续规划”新增会话且 `focus.active_plan` 指向目标计划最新 revision、旧会话不变；画布编辑改期+增加第三位乘车人→PATCH→DRAFT rev3；保存遇外部改标题 409 提示最新版本 4 并加载最新后重试保存 rev5；再次改人数→另存为新计划 copy 请求更新会话绑定到独立副本（DRAFT rev1）且原计划 rev6 保留；管理对话框复制生成独立副本、删除关闭不生效、再次确认删除后 404 且 `/api/passengers` 仍 5 人；行程管理重命名保留 DRAFT）；`frontend/src/trips/serverTripsModel.test.ts`；`backend/tests/test_w10_trips_tools.py::test_write_guard_blocks_new_write_tools_and_chat_save_uses_bound_plan`（真实对话保存、分支 EDIT 与 `write_guard=true` 重试均 `WRITE_REPLAY_FORBIDDEN`、不重放、revision 不变）与 `test_w10_trips_planner.py::test_task_graph_rejects_new_write_tools_when_write_guard_active`；离线 `frontend/tests/trips.py`/`planner.py`/`preview.py`/`studio.py` 通过且基准未修改 |
| 6 | 多人续编、改期、重复保存、过期冲突、既有视觉基准与可复现验证 | `backend/tests/test_w10_trips_api.py`、`test_w10_trips_resume.py`、`test_w10_trips_domain.py`（重复保存、并发/版本冲突、多人/日期修改、重启持久化）；`frontend/tests/w10_trips.py`、`frontend/src/services/trips.test.ts`、`frontend/src/trips/serverTripsModel.test.ts`；离线视觉基准 `trips-C.png`/`planner-C.png` 未修改并通过 |
| 7 | 文档补充（实现范围、协议补充待用户知悉、验收证据、命令真实结果、失败修复、未测项） | 本文件 + `docs/api.md`/`docs/tools.md`/`docs/database.md` 末尾 W10 #27 补充 |

## 4. 真实检查命令与结果

> 下表为 #27 初次交付时的历史记录；W10 代码审查修复后的最终复跑结果见第 9 节（以第 9 节为准）。

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 205 source files` |
| `backend` | `python -m pytest -q tests/test_w10_trips_domain.py tests/test_w10_trips_api.py tests/test_w10_trips_tools.py tests/test_w10_trips_planner.py tests/test_w10_trips_resume.py tests/test_tool_registry_graph.py tests/test_w09_t25_knowledge_linkage.py tests/test_knowledge_qa_api.py tests/test_w08_plan_canvas_api_tools.py tests/test_w08_review_fixes.py tests/test_w08_plan_canvas_flow.py tests/test_w09_compare_flow.py tests/test_trips_service.py tests/test_trips_save_atomic.py` | `45 passed in 48.39s` |
| `backend` | `python -m pytest -q`（全量） | `624 passed in 374.34s (0:06:14)`（退出码 0；含本票新增与更新用例；拆分测试文件后另复跑 `tests/test_w10_trips_*.py`：`14 passed in 7.86s`） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 17 passed (17)`、`Tests 89 passed (89)`（含新增 `trips.test.ts` 5 项、`serverTripsModel.test.ts` 6 项与既有 78 项） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 生成，产物大小约 7.48 MB） |
| 仓库根 | `python frontend/tests/trips.py` | 通过；`Trips OK`（离线 Trips-*.html 与 `trips-C.png` 基准逐字节一致；首轮一次因 Chromium 像素栅格微小差异失败，重跑通过且基准文件未改动） |
| 仓库根 | `python frontend/tests/planner.py` | 通过；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan`（首两次因 Edge 截图栅格 ±1～23 RGB 差异失败，像素差异均 <30 且无结构/布局变化，第三次通过，基准文件未改动） |
| 仓库根 | `python frontend/tests/preview.py` | 通过；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | `python frontend/tests/studio.py` | 通过；`studio OK` |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 通过；`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery`（更新保存入口断言后复跑） |
| 仓库根 | `python frontend/tests/w10_trips.py` | 通过；`OK: formal trips real backend, empty start, save DRAFT->SAVED, list/category/search/sort/photos/banner countdown/hide, rename, detail tickets/stops/stay/fees, 2-3 compare without ranking, resume bound conversation, multi-passenger reschedule, save dialog update/save-as, stale 409 latest/retry, repeated save, copy independent, delete confirm keeps passengers` |
| 仓库根 | 文件行数检查（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`） | 全部 `.py/.ts/.tsx` 文件 ≤500 行（`main.tsx` 已抽页头降至 485 行；最大 `frontend/tests/w10_trips.py` 500 行；新增/拆分文件均 ≤500） |

### 测试受控方式说明

- 后端 pytest 使用临时 SQLite、注入固定时钟（`FIXED_NOW`/注入 `clock`）、真实 SQLAlchemy 事务与本地模拟车次/受控模型（`ControlledModel`），核对真实数据库行、版本与响应体，不使用 mock 后端替代。
- 正式入口 Playwright `w10_trips.py` 使用 `streaming_mock._mock_openai`（本地 OpenAI 兼容 mock，不触网、不消费 DeepSeek）与真实后端进程（临时 SQLite、按真实当前日期前后动态预置本地模拟车次），通过真实聊天 `plan_trip`/`modify_trip`、真实 REST 与 SSE 产生计划/版本/画布，并对照 `GET /api/trips`、`GET /api/trips/{id}`、`GET /api/conversations/{id}`、`GET /api/passengers` 的真实响应校验列表、详情、比较、绑定与删除结果。`TODAY` 取运行机器 Asia/Shanghai 当日日期，使“最近出发/倒计时/分类”基于真实当前日期；固定时钟的可控断言由后端 `test_w10_trips_api.py`（`FIXED_NOW` → `today=2026-12-20`）与前端 `serverTripsModel.test.ts`（显式传入 `today`）共同覆盖。
- 离线视觉回归未更新任何基准文件。

## 5. 失败原因与修复记录

- **新增领域测试首轮**：`test_w10_trips_domain.py` 合成跨城计划误用车站 `HKN/AOH` 与成都/重庆城市地点不匹配、摘要断言索引取错，修正测试夹具路线/索引后通过（未放宽产品断言）。
- **REST 列表/复制实现类型**：mypy 首次报告 `total_price_fen` 可选累加与复制路由联合返回类型；用显式未知价格标记与 `-> Any` 响应注解修复，未吞错或伪造金额。ruff 首次清理未使用导入/排序。
- **工具 handler 测试首轮**：`missing` 用例误把不同随机 trip id 传给上下文，实际触发 `UNAUTHORIZED_OBJECT` 而非 `NO_RESULT`；修正夹具为同一未知 ID 后通过，保留越权与缺失两个独立断言。
- **正式 E2E 首轮**：计划 3 过去日期自然语言被 NLP 语义层以 `DATE_IN_PAST` 拒绝（原有业务规则，不属于本票），改为先规划未来日期、通过正式画布编辑改期至过去并重新保存，既验证改期/保存对话又得到“已结束”分类；另修正图片加载断言（`evaluate_all`）与比较卡片金额断言（总额在 `.trInfo b`、人均在 `.trMetrics`）。
- **正式续编崩溃**：首次点击“继续规划”后页面报 `Cannot read properties of undefined (reading 'price')`，原因是 `main.tsx` 接入 hook 时误把 `S`（离线选中车次序号 setter）当作 `setActive` 传入 `useResumedTrip`，使离线 `id` 被置为会话 key；改为传入真正的 `setActive`。同时正式续编为无消息新会话但需直接展示画布，调整 `home` 条件为 `!page&&!turns.length&&!mode`，避免模式为 1 时仍渲染首页；并在 `conversationHistory` 增加 `registerServerConversation` 让新绑定会话 id 被后续消息提交复用，确保后续对话/画布继续绑定该计划而非新建无绑定会话。
- **保存确认失效边界**：正式画布编辑已通过既有单一 PATCH 写库，为覆盖刷新后“已保存/修改后的 DRAFT”保存确认，统一对 `status=DRAFT && revision>1` 或本次从行程库续编的计划显示“更新原计划/另存为新计划”对话框（新 DRAFT revision=1 直接保存）；该设计已在协议文档标明待用户知悉。
- **离线截图栅格偶发差异**：`trips.py` 一次、`planner.py` 两次出现字节断言失败；逐像素核对差异均为极小 RGB 差异（最大 23、无任何 >30 像素差异，且无布局/结构变化），重跑通过；未修改基准文件、未放宽截图断言。

## 6. 未测项与风险

- **真实外部服务**：未调用真实 DeepSeek 或在线极速数据 API；正式 E2E 使用本地 mock OpenAI 与本地模拟车次（不消耗外部额度）。在线来源计划在正式“我的行程”中的展示由既有 W08 离线/后端在线测试覆盖，本票 E2E 使用 `LOCAL_SIMULATED`。
- **跨日/午夜瞬间**：Playwright 使用真实系统日期动态计算测试日期，极端情况下跨午夜（00:00 前后）运行可能出现 today 变化导致倒计时/分类断言不稳定；固定时钟逻辑已由后端/前端单测覆盖。
- **多进程并发**：单机单用户范围，未做 SQLite 多进程高并发保存/删除压测；条件更新与事务原子性由既有并发保存测试与领域冲突测试覆盖。
- **正式旅行足迹/订单关联**：`#27` 无 `orders`/`tickets` 表，正式足迹页展示诚实空态、详情展示“暂未关联模拟订单”；订单关联展示、票据足迹联动与订单不随计划复制/删除的端到端验证留给 `#28`/后续票（数据库设计补充已约束 `orders.trip_id` 将来可空且不级联删除）。
- **未实现草案版本回退**：按设计共识不提供草案版本回退；正式“另存为新计划”复制当前已修订内容，并通过会话续编基线恢复原计划内容/状态（revision 仍条件递增；不提供任意历史 revision 回退）。
- **分支重放正式 UI 场景**：写保护由后端任务图/调度集成测试（真实 handler + 分支 EDIT + `write_guard`）与既有 W07 测试覆盖，未在正式浏览器 E2E 中再次手工构造分支重试；`frontend/tests/branch_recovery.py` 未在本票重新运行。
- **未修改脚本**：未改动 `scripts/check.ps1`；未重新运行本轮未涉及的语音/知识等独立 E2E 脚本（如 `voice.py`、`knowledge_qa.py`）。

## 7. 待用户确认项（新增协议/实现补充）

1. `GET /api/trips` 响应 `{today, items}`、摘要字段与包含 DRAFT/SAVED 的口径；`PATCH /api/trips/{id}` 新增 `status="SAVED"` 保存语义、仅标题重命名路径、保存/重命名返回 `planning=null`；`POST /api/trips/{id}/copy` 请求/201 响应字段、副本状态 `DRAFT` 与可选 `conversation_id` 重绑；`DELETE /api/trips/{id}?expected_revision=` 及删除清理会话绑定。
2. `POST /api/conversations` 新增可选 `trip_id` 明确续编绑定。
3. 工具启用五个行程管理工具与确定性规划器映射；`list_trips` 包含 DRAFT/SAVED 且空结果为 `NO_RESULT`。
4. 正式模式分类/倒计时口径（新增进行中/今天出发展示与无负倒计时）、保存为“更新原计划/另存为新计划”的实际语义（单一 PATCH 路径；另存复制当前修订并切换绑定，同时把原计划内容/状态恢复为续编基线，revision 条件递增）、复制状态 DRAFT 与正式足迹诚实空态。
5. `orders.trip_id` 将来可空 `ON DELETE SET NULL` 的设计约束（#27 未创建 orders/tickets 表或迁移；W10 集成 #28 后迁移 `0007_orders_ticketing` 为当前 head）。
6. 新增 `focus["trip_resume_baseline"]` 续编基线保留键与 `POST /api/trips/{id}/copy` 可选 `restore_original` 字段及其恢复语义；标题/保存名称输入上限统一 200 字符。

## 8. 初次交付复跑结果（历史记录；审查修复后最终结果见第 9 节）

- 后端：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 205 source files`；`python -m pytest -q` 全量 → `624 passed in 374.34s (0:06:14)`；拆分测试文件后 `python -m pytest -q tests/test_w10_trips_planner.py tests/test_w10_trips_resume.py tests/test_w10_trips_tools.py tests/test_w10_trips_api.py tests/test_w10_trips_domain.py` → `14 passed in 7.86s`。
- 前端：`npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 17 passed (17)`、`Tests 89 passed (89)`；`npm run build` 通过（`dist/index.html` 约 7.48 MB）。
- 仓库根 Playwright（最终 build 后）：`python frontend/tests/w10_trips.py` 通过（完整 OK 输出见第 4 节）；`python frontend/tests/w08_plan_canvas.py` 通过；`python frontend/tests/trips.py` → `Trips OK`；`python frontend/tests/planner.py` 通过（按第 4 节说明的 Edge 栅格偶发差异，第三次通过，基准未改动）；`python frontend/tests/preview.py` 通过；`python frontend/tests/studio.py` → `studio OK`。
- 文件行数（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`）：全部 `.py/.ts/.tsx` ≤500 行（复核修复后 `frontend/src/main.tsx` 485，`frontend/tests/w10_trips.py` 500，`frontend/src/trips/ServerTrips.tsx` 约 464，其余新增文件更小）。
- 未 push、未合并 main、未修改或关闭 GitHub issue；提交 SHA 由交接报告给出。

## 9. W10 代码审查修复复跑结果（#27 范围，最终结果以此为准）

- **网络请求不持有 SQLite 写事务**：共享画布重建逻辑移至 `backend/app/trips/canvas_view.py`；REST（PATCH 保存/重命名、复制、带 `trip_id` 创建会话、PATCH 修改/采用）与工具（`save_trip`/`rename_trip`/`modify_trip`）均改为“短读/短写事务关闭后再调用在线经停或规划网络”，`modify_trip_with_database` 新增分阶段生产路径；`backend/tests/test_w10_review_trips.py` 用注入 `stops_for`/`PlanningService.plan_trip` 断言连接池 `checkedout()==0` 覆盖上述路径。
- **“另存为新计划”保留原计划意义**：`POST /api/conversations` 新增 `focus["trip_resume_baseline"]` 续编基线；`POST /api/trips/{id}/copy` 新增可选严格字段 `restore_original`（缺省 false 保持普通复制），为 true 时同一事务内复制当前修订后在原计划上恢复基线内容/状态并清除会话基线（原计划 revision 仍条件递增），切换绑定到独立 DRAFT 副本；“更新原计划”保存成功后刷新基线。上述协议与行为**待用户知悉**，已在 `docs/api.md`/`docs/database.md`/`docs/tools.md` 标明；后端 `test_w10_review_trips.py`（恢复原计划、更新后刷新基线、缺失会话/基线 422）与正式前端 `frontend/tests/w10_trips.py`、`services/trips.test.ts` 覆盖。
- **进行中/今天出发行程展示**：`serverTripsModel.ts` 增加进行中/今天出发分类与无负倒计时文案，`ServerTrips.tsx`/`trips.css` 同步展示；Vitest `serverTripsModel.test.ts` 与正式 E2E `w10_trips.py`（今天出发横幅/卡片）覆盖；离线 Trips 基准未修改。
- **标题上限与行数**：`ServerTripDialogs.tsx` 重命名输入 `maxLength` 统一为 200 并在 `w10_trips.py` 断言；`main.tsx` 抽离 `AppHeader.tsx` 后 485 行（明显低于 500，无新增单行多语句）。
- **真实命令结果**：后端 `python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 224 source files`；定向 `python -m pytest -q tests/test_w10_review_intents.py tests/test_w10_review_ticketing_domain.py tests/test_w10_review_ticketing_flow.py tests/test_w10_review_trips.py tests/test_w10_ticketing_schema.py` → `38 passed in 26.95s`（含迁移 `0007` upgrade/downgrade 4 项）；全量 `python -m pytest -q` → `687 passed in 393.39s (0:06:33)`（退出码 0）。前端 `npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 19 passed (19)`、`Tests 94 passed (94)`；`npm run build` 通过（`dist/index.html` 约 7,497.65 kB）。仓库根 Playwright（构建后）：`studio.py` → `studio OK`；`trips.py` → `Trips OK`（首跑出现 Edge 像素栅格差异 276 像素、最大通道差 6，复跑逐字节通过且基准未改）；`planner.py` 通过；`preview.py` 通过；`w10_trips.py` 通过；`w10_orders.py` 通过；`w08_plan_canvas.py` 通过；`w09_compare.py` 通过。
- **行数与范围**：`backend/app`、`backend/tests`、`backend/migrations`、`frontend/src`、`frontend/tests` 全部 `.py/.ts/.tsx` ≤500 行（`frontend/tests/w10_trips.py` 500、`main.tsx` 485、`booking_confirm.py` 499 等）；未 push、未合并 main、未修改或关闭 GitHub issue。
