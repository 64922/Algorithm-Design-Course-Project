# 智能体内部工具契约

Q85 已确认。以下工具仅供[统一编排器](orchestration.md)调用。每项定义独立 Pydantic 输入与结果类型，拒绝未知字段。表中 ? 表示可省略，方括号表示列表。命名、金额和时间遵循[接口规范](api.md)。会话、执行、数据源授权和确认上下文由服务端绑定，不能由模型传入。执行前检查对象存在、来源、版本、归属和允许操作。

## 公共结构

- 返回 status、data、error、missing_fields、degraded。成功为 SUCCESS，空结果为 NO_RESULT，需澄清为 NEEDS_INPUT，依赖不可用为 UNAVAILABLE，状态冲突为 CONFLICT，其他失败为 FAILED。失败不得伪造成功数据。缺失字段返回字段名，错误返回脱敏原因及能否重试。
- Location 为可解析的城市或指定车站。Train 含稳定候选 ID、车次、站点、完整到发时间、耗时分钟、席别、price_fen、availability、余量、来源和查询时间。余量未知不能证明满足多人要求。
- Plan 含 ID、revision、乘车人、行程段、约束与偏好。Option 含稳定 ID、区间明细、总价、总耗时、换乘数、得分与推荐理由数据。数量和边界遵循[规划规范](planning.md)。
- Quote 含 operation_id、类型、目标人和区间、明细、费用、差额、有效期与待确认状态。只有服务端确认处理器可以提交。Evidence 含片段 ID、正文、条号、来源、版本、核验状态和时间。

## 逐项契约

| 工具 | 输入 | 成功数据及限制 |
| --- | --- | --- |
| resolve_station | name、city? | 匹配的城市与站点列表；歧义时不得自行确定 |
| search_trains | origin、destination、departure_date、passenger_count、train_types?、seat_types?、departure_after?、arrival_before? | [Train]，人数 1～5，传入时间必须可比较 |
| get_train_details | candidate_id | Train 和有序经停站，不推测缺失经停信息 |
| check_availability | candidate_id、seat_type、passenger_count | 刷新后的价格、余量、来源与查询时间 |
| plan_trip | plan | 候选集合 ID、[Option]、搜索范围、冲突或待核实条件 |
| modify_trip | trip_id、revision、changes | 校验过的草案及差异，保留未涉及区间，不改订单 |
| compare_trips | result_set_id、option_ids | 至少两项同一展示集合的候选、价差与耗时差 |
| recommend_trips | result_set_id、preferences? | 最多三项去重的 Option 和可核对的推荐依据 |
| list_trips | query? | 已保存计划摘要列表 |
| get_trip | trip_id | Plan，不恢复其他会话的规划状态 |
| save_trip | trip_id、revision、title? | 保存当前明确选定的计划，返回 ID 和新版本 |
| rename_trip | trip_id、revision、title | 新标题与新版本，拒绝空标题 |
| copy_trip | trip_id、revision、title? | 独立计划 ID，不复制订单 |
| delete_trip | trip_id、revision | 删除的计划 ID，保留票据快照 |
| list_orders | status?、departure_date? | 订单摘要列表 |
| get_order_details | order_id | 订单、车票快照与退改历史 |
| estimate_fee | order_id、ticket_ids、action、replacement_id? | 退票或改签试算明细与费率依据，改签须指定替代车次，不建待办 |
| prepare_booking | trip_id、revision、option_id、passenger_ids | 复核席别、人数、价格后返回 Quote |
| prepare_refund | order_id、ticket_ids | 复核非空票集、票据状态和适用规则后返回 Quote |
| prepare_change | order_id、ticket_ids、replacements | 逐票核对替换对象和费用后返回 Quote |
| search_railway_knowledge | original_query、resolved_query、category?、conditions? | [Evidence] 与证据充分性，遵循 [RAG 规范](rag.md) |
| get_knowledge_source | chunk_id、version | 指定版本原文、出处及关联条款 |

参数绑定后再校验。所有票 ID 必须去重且属于目标订单，乘车人必须属于所选计划。交易准备与执行必须符合[数据库契约](database.md)。同一轮工具失败时保留独立任务的成功结果。

### W07 #20 实现补充（新增实现语义，待用户知悉）

`search_railway_knowledge` 的既有自由键值 `conditions` 中，`refund_reason` 在 #20 中明确区分异常运输情形（如“列车晚点”“列车停运”）与普通情形（如“个人原因误车”）：前者用于匹配异常情形退票规则，后者用于匹配开车后退票普通限制；均为只读检索条件，不授权任何工具调用或交易。知识问答不新增或注册票务/写工具，文档正文仅作为数据。

### W08 #24 实现补充（新增工具实现语义，待用户知悉）

以下为智能体与行程规划画布联动（#24）对 `plan_trip`、`modify_trip` 的向后兼容扩展，**新增行为待用户知悉**：

- **注册与边界**：`plan_trip` 保持可用；`modify_trip` 由未交付改为启用注册（含真实 handler），其余 20 项工具状态不变。两者只作用于草稿计划（写入 `trips`/`trip_segments`/`trip_legs`/`trip_passengers` 的 `DRAFT` 计划），不改变订单、票据、消息或历史分支；白名单仍不存在任何提交交易工具。
- **`plan_trip`**：确定性工具规划器由 `ParseResult` 字段与只读绑定构造 `TripPlan`（`origin`/`destination`/`departure_date` 必需；`return_date` 或原文含往返/回程构造 `ROUND_TRIP` 两段，缺失返程日按 `departure_date+1` 作为明确规划默认，`周日回/第二天回/往返` 且返程日等于出发日且非当天往返时回退 +1 天；人数 1～5；预算按 `amount_fen`/`total_fen`/`per_person_fen` 与作用域映射，UNKNOWN basis 按明示规则归一；席别/车型与到发时间窗进入段约束；缺核心槽位或解析冲突不派发）。`AgentContext` 新增默认 `None` 的 `draft_trip_id`；`build_agent_context` 每轮生成新草稿 ID 并加入 `allowed_trip_ids`/`trip_revisions`（revision=1），绑定模拟乘车人 1～5 的授权集合。handler 在草稿 ID 与上下文一致、乘客已存在时持久化 revision=1 的 DRAFT 计划（使用已选区间），保留 `result_set_id`/`planning_result` 并新增可选 `plan`、`canvas`（`CanvasData`）；测试用随机不存在乘客的纯 `TripPlan` 可不持久化但仍返回结果，保持旧契约兼容。
- **`modify_trip`**：输入仍为 `trip_id`、`revision`、`changes`（`changes` 严格校验，支持合同约定的标题、人数/乘车人、预算、全局席别、逐段日期、段局部修改、`stay_extension`/`stay_extensions` 及 `departure_dates` 别名；未知字段拒绝）。必须由服务端上下文绑定 trip ID 与当前 revision，未授权返回 `CONFLICT/UNAUTHORIZED_OBJECT`；revision 不一致返回 `CONFLICT/REVISION_CONFLICT` 且中文消息含当前最新 revision；修改后在忽略硬预算的副本上判断非预算硬冲突，无可选方案返回 `CONFLICT/PLAN_CONFLICT` 且不写库、保留原计划。未受影响且已有区间的段作为锁定区间保留，不调用铁路查询；受影响段清除区间后复用 `CandidateCollector`/`PlanningService`（`reuse_locked_legs` 复用 `search_options` 锁定机制）仅查询受影响段并复核全程。预算超出不丢弃已选方案，优先保留修改后仍存在的原车次/席别，否则取忽略硬预算推荐首选；通过 `trips_service.save_trip` 原子递增 revision 并返回扩展 `ModifyTripData`（原 `trip_id`/`revision`/`changes` 之外新增可选 `plan`、`planning_result`、`affected_segments`、`result_set_id`、`canvas`）。取消/停止时 handler 在写入前复核取消标记（`AgentContext.cancel_event` 可选，默认 `None`），晚到结果不写计划。`stay_extension` 找到到达城市后的后续段仅顺延其 `departure_date` 与 `departure_after`/`arrival_before` 的当地日期；城市为起点时全部顺延；找不到城市返回校验错误。
- **画布结果与状态**：两者成功结果中的 `canvas` 使用严格 `CanvasData`（字段见 `docs/api.md` 的 W08 #24 补充）；来源、查询时间、经停缺失 `null`、价格/余票未知、预算差额、冲突/待核实/覆盖说明均显式给出，不编造缺失字段；`source`/`coverage_note`/`disclaimer` 按实际规划/区间来源生成，在线来源标明时效与缺失未知、不硬编码本地模拟。`modify_trip` 在得到新 legs 后按**新 candidate_ids**（及当前有效来源）查询经停，不使用修改前计划的旧候选；在线经停失败或缺失保持 `stops=null`。工具阶段从成功结果提取一次画布更新，由 `RunManager` 发出 `canvas.updated`，并在成功完成时更新会话 `focus["last_canvas"]`、`focus["active_plan"]` 与 `result_refs`；失败/取消不提交。

### W08 #14 实现补充（在线查询接入与数据源切换，待用户知悉）

`resolve_station`、`search_trains`、`get_train_details`、`check_availability` 与 `plan_trip` 保持既有工具名、输入/输出 Pydantic 契约（`extra="forbid"`）与统一结果信封，仅按服务端绑定的有效来源选择本地模拟或极速数据在线实现；会话、执行、来源授权与取消检查均由服务端 `AgentContext` 绑定，模型不能传入或切换：

- **有效来源**：配置在线凭据时新会话默认 `ONLINE_JISU`，会话内 `focus["railway_source"].mode=SIMULATED` 后后续轮次使用 `LOCAL_SIMULATED`；未配置凭据时始终 `LOCAL_SIMULATED`（在线能力明确不可用）。`resolve_station` 始终使用本地目录；`search_trains`/`get_train_details`/`check_availability`/`plan_trip` 的 `source`、车次/区间来源与查询时间随有效来源输出。`PlanningService` 的规划查询与工具共用同一在线标准化网关/缓存（不复制第二套查询或规划算法）。
- **在线标准化与缓存**：`ONLINE_JISU` 沿用本地标准契约——站码/站名映射本地目录（站码缺失按站名映射，仍未知用确定性 UUID 与占位代码且不伪造实际字段）、Asia/Shanghai→UTC、优先 `costtime` 回退到发时间跨日、金额元→整数分（缺失/`-`/空→null）、席别映射 7 类 `SeatType`、余票数字→`remaining`/`AVAILABLE|INSUFFICIENT`、`无`→0/`INSUFFICIENT`、`有/充足`→余票未知 `UNKNOWN` 且 `remaining=null`（未知不当可用）、`-`/`--`/`----`→跳过席别；经停来自 `/train/line`，站点顺序按 `sequenceno`，`station_code` 缺失保持 `null`，`day_offset` 按业务日与到发时刻顺序推断，缺失时刻为 `null`，无数据 `stops=null`。候选 ID 为确定性 UUIDv5（`railmind:online:jisu:<车次>:<发站码>:<到站码>:<yyyymmdd>:<HH:MM>`）；进程内线程安全有界 LRU+TTL 缓存（默认 256 项/30 分钟，可注入时钟）保存候选查询上下文：`get_train_details` 缓存未命中返回 `NO_RESULT`（错误码 `ONLINE_CACHE_MISS`，提示重新查询）并调用 `/train/line`；`check_availability` 用原查询参数重调 `/train/ticket` 按车次+站码匹配刷新价格/余票/来源/查询时间，缓存未命中同样返回 `NO_RESULT` 提示重查，不伪造。
- **错误与空结果**：区分 `RAILWAY_TIMEOUT`（可重试）、`RAILWAY_AUTH_ERROR`/`RAILWAY_NOT_CONFIGURED`、`RAILWAY_QUOTA_EXHAUSTED`、`RAILWAY_RATE_LIMITED`/`RAILWAY_MAINTENANCE`/`RAILWAY_SERVICE_UNAVAILABLE`（按类别决定可重试）、`RAILWAY_INVALID_REQUEST`、`RAILWAY_MALFORMED_RESPONSE`/`RAILWAY_RESPONSE_TOO_LARGE`、`RAILWAY_NETWORK_ERROR` 与 `RAILWAY_CANCELLED`；空结果/无数据（含上游无信息）为 `NO_RESULT` 且 `items=[]`/`data=null` 不报故障；无票为 `SUCCESS` 且 `availability=INSUFFICIENT`。在线失败时 `search_trains`/`get_train_details`/`check_availability` 返回 `UNAVAILABLE` 或 `FAILED`（取消/畸形/非法请求为 `FAILED`）+脱敏中文错误，`plan_trip` 将失败查询标记为 `coverage_gaps` 的 `DATA_UNAVAILABLE`（`UNVERIFIED`，待核实，不判无票）并保留推荐/冲突语义；错误不含凭据、URL、上游正文或堆栈。
- **故障后授权降级**：在线失败且结果为非取消/非空数据时，在成功完成的轮次持久化 `conversation_states.focus["railway_source"]`（`mode=ONLINE,pending_switch=true,last_error_code,last_error_category,failed_query?,updated_at`），工具上下文包含引导模型询问用户重试或切换本地模拟的说明（不自动切换、不覆盖旧结果/旧计划）。下一轮仅在存在 `pending_switch` 时由后端确定性识别：明确同意模拟需“本地模拟/模拟/同意切换”且不含在线偏好或拒绝词（“切换到在线/改用在线/继续在线”与裸“同意”不算同意；否定优先）；拒绝清除 `pending_switch`、保持 `ONLINE`、不运行模拟查询、保留原结果；单独“重试”不当作拒绝，保持/恢复 `ONLINE` 并按保存的 `failed_query`（`search_trains`/`get_train_details`/`check_availability`）只读在线重跑，重试失败仍保持在线并重新记录待确认、绝不自动切模拟。模型/文档不能授权切换，新会话不继承旧会话切换。
- **调用界限、取消与只读**：在线请求受 `railway_timeout_seconds` 整体时限约束（从请求开始跨连接/读取/流式分块计算，慢速滴流总耗时超限中止并映射 `RAILWAY_TIMEOUT`/超时类别）、2,000,000 字节最大响应（流式超限中止关闭），不自动重试；`AgentContext` 新增可选取消检查在请求前及流式分块间中止并关闭响应，取消后不写缓存、不返回成功（安全 `FAILED`/`RAILWAY_CANCELLED`），调度器取消语义与单一终态不变；仅 GET 只读 `/train/ticket` 与 `/train/line`，不写本地模拟库存或在线库存/订单。`plan_trip`/`modify_trip` 的画布经停读取同样按来源走只读网关，在线经停失败或缓存未命中保持 `stops=null`。`plan_trip` 的在线查询窗口按上海业务日最多 3 天，超限返回 `RAILWAY_INVALID_REQUEST` 并由规划标记待核实。

### W09 #25 实现补充（方案对比与自定义组合联动，待用户知悉）

以下为 `#25` 的工具启用与扩展语义；工具白名单仍为 22 项、全部 `extra="forbid"`，仍不存在任何提交订单/交易工具。新增行为**待用户知悉**：

- **结果集快照绑定**：`plan_trip`/`modify_trip`（含 REST PATCH）成功输出生成严格 `PlanningResultSet` 快照，写入会话 `focus["planning_result_sets"]`（最多保留最近 3 个，详见 `docs/database.md`）；`AgentContext` 新增 `allowed_result_set_ids` 与可变 `planning_sets`，`allowed_option_ids` 补齐 `last_canvas.comparison`、`recommended_option_ids`、会话展示集合及结果集候选。`compare_trips`/`recommend_trips` 先查上下文快照再按当前会话读 DB；缺失/损坏/越权/非当前计划 revision 返回 `CONFLICT`（`RESULT_SET_NOT_FOUND`/`UNAUTHORIZED_OBJECT`），不伪造成功。
- **`compare_trips` 由不可用改为启用**（真实 handler）：输入仍为 `result_set_id` + `option_ids`（至少 2 项且去重），所有 `option_ids` 必须属于该结果集同一推荐候选集合，否则 `CONFLICT/UNAUTHORIZED_OBJECT`；输出保留原 `price_differences_fen`/`duration_differences_minutes`（以请求第 1 项为基线，第 1 项为 0，后续为该项减基线，缺失为 null），向后兼容新增可选 `options`（按请求顺序的 `RecommendedOption`）、`comparison`（子集 `CanvasComparison`，差值按请求基线重算）、`available_for_adoption`、`unavailable_reason`。过期/数据失败仍可展示候选但 `available_for_adoption=false` 并给出原因；不直接改计划。
- **`recommend_trips` 由不可用改为启用**（真实 handler）：输入仍为 `result_set_id`、可选严格 `preferences`；未提供偏好时使用快照中的推荐结果；提供偏好且快照含可行候选时基于快照 `feasible` 调 `recommend_trip_plan` 重算（无可行时保留原 `recommendation` 的 `relaxation` 语义、不伪造），输出 `option_ids` 最多 3 项去重、汇总理由 `reasons` 与完整 `recommendation`。
- **`modify_trip` 新增采用/组合变更**：`PlanChanges`/`ModifyTripInput.changes` 新增严格 `selection`（`result_set_id` + 单个 `option_id` 或 `segment_option_ids` 1～4 项，不可与其他修改混用）；`option_id` 按推荐方案替换各段，`segment_option_ids` 与当前计划段数一致并按段序取各候选对应段区间（允许第一套去程+第二套返程等自定义组合，重复同 id 表示整单采用）。采用路径要求结果集属于当前计划且 revision 一致、未过期、无 `DATA_UNAVAILABLE`/待核实，候选属于当前结果集推荐；随后按**当前数据库计划**重新校验日期、预算、换乘、跨段时间、人数余票与价格（未知库存/价格不可用；预算冲突含实际差额），通过才原子递增 revision 并返回新结果集/画布（comparison 的 plan/revision/result_set_id 更新，推荐候选保留以便继续比较），失败抛 `PLAN_CONFLICT` 且保留原计划/区间/继续后续对话使用新 revision。确定性工具规划器支持文字比较（`COMPARE_OPTIONS` 且无 `compare_dates` 时对当前结果集派发 `compare_trips`，原有“比较周五周六票价”双 `search_trains` 路径不变）、文字推荐（经济/最便宜→ECONOMY，时间/最快→TIME，舒适→COMFORT）与文字采用/组合（第 N 套/最便宜/最快/综合/经济/时间、去程/返程编号组合）；模糊时间（如“不要太晚/晚一点”无具体时刻）或无法唯一解析/候选不足时不派发选择，交由回答阶段澄清；旧引用由结果集/revision 校验拒绝，不误选。
- **结果集快照与对比生成**：`CanvasData`/PATCH 成功输出和 SSE `canvas.updated` 携带可选 `comparison`（结构见 `docs/api.md`）；`build_canvas_comparison` 按当前计划重新评估候选可采用性，预算冲突原因给出实际差额（如 `¥224.00`），过期/查询失败/待核实给出中文说明；`CanvasData` 仍向后兼容旧字段与旧调用方。

### W10 #27 实现补充（行程管理工具启用与语义，待用户知悉）

以下为 `#27` 行程管理工具的启用与实现语义；白名单仍为 22 项、全部 `extra="forbid"`，仍不存在任何提交订单/交易工具（`prepare_booking`/`prepare_refund`/`prepare_change`、`list_orders`、`get_order_details`、`estimate_fee` 仍不可用）。新增行为**待用户知悉**：

- 启用 `list_trips`、`save_trip`、`rename_trip`、`copy_trip`、`delete_trip` 真实 handler（`get_trip` 继续可用），6 个行程管理工具均已可用且写工具 `mode=WRITE`，严格遵循写保护：分支 EDIT/REGENERATE/RETRY 版本与 `write_guard=true` 重试在任务图校验阶段返回 `WRITE_REPLAY_FORBIDDEN`，不调用 handler、不重放写入。
- `list_trips(query?)`：返回持久化计划（含 DRAFT/SAVED）严格 `TripSummary`（`id`/`title`/`status`/`revision`/`updated_at`），`query` 匹配标题或城市（不区分大小写）；无匹配返回 `NO_RESULT` 且 `data.items=[]`；数据损坏 `FAILED/TRIP_INVALID`，数据库不可用 `UNAVAILABLE/DATA_SOURCE_UNAVAILABLE`。
- `save_trip(trip_id, revision, title?)`：按服务端上下文授权（`trip_id` 必须属于 `allowed_trip_ids` 且 `trip_revisions` 与 `revision` 一致，否则 `CONFLICT/UNAUTHORIZED_OBJECT` 或带最新 revision 的 `CONFLICT/REVISION_CONFLICT`）；条件更新 `DRAFT→SAVED`（可更新合法标题）并 `revision+1`（注入时钟），返回 `{trip_id, revision}`；成功后同步绑定会话的 `active_plan`/`last_canvas`/`result_refs`，若会话存在续编基线则刷新为最近保存内容（供后续另存副本恢复，**待用户知悉**）。缺失计划 `NO_RESULT`，标题空/纯空白/超长或非法入参 `FAILED/INVALID_PARAMS`，取消标记置位 `FAILED/TOOL_CANCELLED` 且不写入，数据库异常 `UNAVAILABLE`。
- `rename_trip(trip_id, revision, title)`：独立重命名用例（不重新规划/查询车次、保留状态与内容、`revision+1`），标题校验同上并返回 `{trip_id,title,revision}`；同步绑定会话。
- `copy_trip(trip_id, revision, title?)`：条件校验源 revision 后创建新独立计划 ID（`revision=1`、状态 `DRAFT`、默认标题“原名称 · 副本”或合法指定标题；新段/区间/乘车人关联行、引用同一批 passengers、不复制订单），返回新 `{trip_id, revision}`；不自动切换当前会话活动计划（工具文档仅“独立计划 ID”）；权限/版本/标题/取消/缺失错误语义同上。
- `delete_trip(trip_id, revision)`：条件删除计划并仅级联 `trip_segments`/`trip_legs`/`trip_passengers`，保留 `passengers`、其他计划与未来订单（`orders.trip_id` 将来可空 `ON DELETE SET NULL`）；返回被删除 `trip_id`；同步清除确实引用该计划的会话绑定；权限/版本/缺失/取消/数据库异常同 save。
- 确定性工具规划器：显式业务意图 `LIST_TRIPS` → `list_trips`；`SAVE_TRIP`/`RENAME_TRIP`/`COPY_TRIP`/`DELETE_TRIP` 仅针对服务端绑定的当前计划（`active_plan`/最新 `result_refs`）派发（重命名标题取解析出的 `trip_title`），无绑定计划时不派发；`LOAD_TRIP`/`get_trip` 不从模糊的“第 N 个已保存计划”措辞自动装载，避免违反“只导入明确选择的计划”。修改出行内容（非仅标题）通过 `modify_trip`/PATCH/selection 会把 `SAVED` 计划置回 `DRAFT`；`save_trip` 可再次置为 `SAVED`。

### W10 #28 实现补充（票务工具启用与确认执行语义，待用户知悉）

以下为 `#28` 模拟购票与订单只读工具的启用与实现语义；工具白名单仍为 22 项、全部 `extra="forbid"`，仍不存在任何提交订单/出票/直接下单/确认订单工具（绝不注册 `book_ticket`/`submit_order`/`confirm_order` 等）。新增行为**待用户知悉**：

- **工具启用与边界**：`prepare_booking`、`list_orders`、`get_order_details` 由未交付改为启用（真实 handler）；`estimate_fee`、`prepare_refund`、`prepare_change` 仍保持不可用（`TOOL_NOT_AVAILABLE`），不超范围实现退改。`prepare_booking` 在注册表中标记 `mode=WRITE`（仅生成/替换待确认报价，写本地 `pending_operations`，不写订单/票据/库存/事件），因此 W07 分支 EDIT/REGENERATE/RETRY 与 `write_guard=true` 重试在任务图校验阶段即以 `WRITE_REPLAY_FORBIDDEN` 拒绝，不调用 handler；`list_orders`/`get_order_details` 为只读。
- **`prepare_booking(trip_id, revision, option_id, passenger_ids, segment_positions?)`**：校验服务端上下文绑定计划授权与版本（冲突返回 `CONFLICT/REVISION_CONFLICT` 含最新 revision）、乘车人去重且 1～5 且全部属于当前计划（无效返回 `FAILED/INVALID_PASSENGERS`）、新增向后兼容可选严格字段 `segment_positions: list[int] | None`（**待用户知悉**；缺省为全部行程段，提供时须为 1～4 个不重复的正整数且都存在当前计划行程段，否则输入校验 422/工具失败 `INVALID_PARAMS` 或 `INVALID_SEGMENTS`，不写待办）、`option_id` 属于当前计划 revision 的会话结果集快照（`focus["planning_result_sets"]`，解析时结合 `AgentContext.planning_sets` 与数据库会话状态副本）推荐/可行候选且结果集未过期、候选可行无待核实（缺失/过期/越权/数据不可用分别返回 `RESULT_SET_NOT_FOUND`/`RESULT_SET_EXPIRED`/`DATA_UNAVAILABLE` 等中文冲突，不误用旧引用）。逐区间核对票价与余量已知且满足所选人数（价格未知 `PRICE_UNAVAILABLE`、余量未知 `REMAINING_UNKNOWN`、余量不足 `INVENTORY_INSUFFICIENT`）；本地模拟来源必须对应 `simulated_services`/`simulated_inventory` 当前价格与余量，在线来源仅记录只读快照与来源，不修改在线库存。所选行程段之外不校验/不报价/不扣库存/不出票，确认与外部复核沿用报价票据集合只作用于所选段（双人往返默认四票；只选去程两票；单人子集按人数；同站换乘每人每乘车区间一票）。生成 10 分钟有效（注入时钟）的数据库 `PENDING` 待办，新报价在同一事务内将旧 `PENDING` 置为 `INVALIDATED`（`SUPERSEDED`）保证每会话最多一个 `PENDING`。返回向后兼容扩展的严格 `QuoteData`（保留 `operation_id`/`quote_type`/`targets`/`fee_fen`/`difference_fen`/`expires_at`/`status`，新增 `plan_id`/`revision`/`option_id`/`passengers`/`tickets`/`total_amount_fen`/`sources`/`impact`/`segment_positions`，明确所选乘车人、段/区间、车次、站点、席别、单价、总价、来源、影响与到期时间；待确认快照 `BookingQuote.segment_positions` 同步保存并校验与票据段一致）。取消执行返回 `FAILED/TOOL_CANCELLED` 且不保存报价；数据库异常 `UNAVAILABLE/DATA_SOURCE_UNAVAILABLE`；缺失计划 `NO_RESULT`。不写订单/票据/事件/库存、不扣库存。
- **确认执行（确认处理器，非模型工具）**：当本轮语义为纯 `CONFIRM`（写保护开启）且当前会话存在待办时，统一 `RunManager` 标准执行路径的工具阶段调用后端确认处理器：先做外部复核（读取当前计划/revision/乘车人/报价/价格/余量/来源，核对结果集引用/报价快照；在线来源仅调用注入的只读复核函数，默认基于既有 `RailwayQueryService.check_availability` 只读查询，不写任何库存；复核在短读事务关闭后执行，绝不在网络调用或复核期间持有 SQLite 写事务），再进入短写事务按操作 ID/当前状态/有效期/版本/目标票状态与金额重新核验：条件将 `PENDING→CONFIRMED` 仅一次成功（并发只有一个赢家，其余按操作 ID 返回同一成功结果），条件扣减本地模拟库存，原子写订单/每人每区间 `ISSUED` 票快照/一条 `BOOKING_ISSUED` 汇总事件/`pending_operations.result` 与 `SUCCEEDED`，一次提交。失败整体回滚并另行条件记录 `FAILED` 与脱敏结果；本地价格/余量或计划/乘车人条件变化置 `INVALIDATED`；过期置 `EXPIRED`；取消/暂停置 `CANCELLED`；带修改确认（`confirmation_invalidated`，如“确认，不过换成周一”）置 `INVALIDATED` 且不执行原待办；模糊答复、询价、知识文本不触发确认。确认处理器事件与轨迹使用内部任务标识 `confirm_pending_operation`（`display_text=确认模拟购票`），结果进入统一回答上下文；不新增白名单工具。`CANCEL` 意图对真实 `PENDING` 待办同时落库取消并同步会话工作记忆；真实计划修改成功后既有 `PENDING` 报价也会置 `INVALIDATED`（`PLAN_CHANGED`）。写保护开启时（`allow_write_tools=false`）确认请求直接以 `WRITE_REPLAY_FORBIDDEN` 拒绝且不消耗待办。
- **`list_orders(status?, departure_date?, query?)` 与 `get_order_details(order_id)`**：严格只读真实数据库快照。`list_orders` 支持按计算状态、最早出发日期及新增可选 `query`（订单号/标题/城市/乘车人/计划标题）筛选，返回严格 `OrderSummary` 列表；空结果为 `NO_RESULT` 且 `items=[]`。`get_order_details` 返回订单摘要 + 票据快照 + 历史事件；订单不存在返回 `NO_RESULT`（`data=null`）；非法参数 `FAILED/INVALID_PARAMS`；数据损坏 `FAILED/ORDER_INVALID`；数据库异常 `UNAVAILABLE/DATA_SOURCE_UNAVAILABLE`。
- **确定性规划与状态同步**：`BOOK_TICKET` 意图下，确定性规划器基于服务端绑定 `active_plan` + 最新 `result_refs`、当前 `last_canvas`（`plan_id`/`revision` 匹配、`selected_option_id` 或唯一推荐方案）与画布乘车人集合生成 `prepare_booking`；乘车人指代支持“本人/我/自己”（计划中 `position=1` 的本人，昵称可改）与明确乘客显示名组合（如“只给我买票”“给我和小王买票”“只买小王的票”“所有人的票”），无法唯一匹配/不在计划/歧义时不派发并交由回答澄清，不静默扩大为全员；未指定乘车人的“买…票”仍默认全计划乘车人；行程段支持“只买去程/只买返程/买第 N 段/买某城市到某城市的票”等，无法唯一确定时澄清不猜测，“按这个方案买往返车票”仍为全段；`QUERY_ORDER` 意图下，订单号可解析为已知订单时派发 `get_order_details`，否则派发 `list_orders`（可从原文解析已出票/已退票/部分退票/已完成状态、当前轮出发日期与未解析订单号查询；`AgentContext.order_references` 由只读订单范围加载映射订单号/ID）。`CONFIRM`/`CANCEL` 不派发模型工具，由确认处理器处理；否定购票表达（如“先不买票/不要买票/不买票/别订票”）识别为取消/不办理而不派发 `prepare_booking`，订单查询语境（如“确认订单状态/查看确认订单详情/确认订单”）优先识别为 `QUERY_ORDER`，绝不触发确认或交易；“确认模拟购票”“确认，就按这个办”“确认，不过换成周一”等语义保持不变。`prepare_booking` 成功后 `conversation_states.focus["working_memory"]["pending_operation"]` 与数据库待办一致；确认/取消/过期/失效/失败后同步状态；成功确认追加 `result_refs` 的 `{"kind":"order","id":...}`（重复确认幂等去重）；确认提交后即使运行取消仍同步已成功的待办状态、订单结果与引用。
