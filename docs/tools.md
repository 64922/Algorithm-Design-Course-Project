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

`search_railway_knowledge` 的既有自由键值 `conditions` 中，`refund_reason` 在 #20 中明确区分异常运输情形（如“列车晚点”“列车停运”）与普通情形（如“个人原因误车”）：前者用于匹配异常情形退票规则，后者用于匹配开车后普通退票限制；均为只读检索条件，不授权任何工具调用或交易。知识问答不新增或注册票务/写工具，文档正文仅作为数据。

### W08 #14 实现补充（在线查询接入与数据源切换，待用户知悉）

`resolve_station`、`search_trains`、`get_train_details`、`check_availability` 与 `plan_trip` 保持既有工具名、输入/输出 Pydantic 契约（`extra="forbid"`）与统一结果信封，仅按服务端绑定的有效来源选择本地模拟或极速数据在线实现；会话、执行、来源授权与取消检查均由服务端 `AgentContext` 绑定，模型不能传入或切换：

- **有效来源**：配置在线凭据时新会话默认 `ONLINE_JISU`，会话内 `focus["railway_source"].mode=SIMULATED` 后后续轮次使用 `LOCAL_SIMULATED`；未配置凭据时始终 `LOCAL_SIMULATED`（在线能力明确不可用）。`resolve_station` 始终使用本地目录；`search_trains`/`get_train_details`/`check_availability`/`plan_trip` 的 `source`、车次/区间来源与查询时间随有效来源输出。`PlanningService` 的规划查询与工具共用同一在线标准化网关/缓存（不复制第二套查询或规划算法）。
- **在线标准化与缓存**：`ONLINE_JISU` 沿用本地标准契约——站码/站名映射本地目录（站码缺失按站名映射，仍未知用确定性 UUID 与占位代码且不伪造实际字段）、Asia/Shanghai→UTC、优先 `costtime` 回退到发时间跨日、金额元→整数分（缺失/`-`/空→null）、席别映射 7 类 `SeatType`、余票数字→`remaining`/`AVAILABLE|INSUFFICIENT`、`无`→0/`INSUFFICIENT`、`有/充足`→余票未知 `UNKNOWN` 且 `remaining=null`（未知不当可用）、`-`/`--`/`----`→跳过席别；经停来自 `/train/line`，站点顺序按 `sequenceno`，`station_code` 缺失保持 `null`，`day_offset` 按业务日与到发时刻顺序推断，缺失时刻为 `null`，无数据 `stops=null`。候选 ID 为确定性 UUIDv5（`railmind:online:jisu:<车次>:<发站码>:<到站码>:<yyyymmdd>:<HH:MM>`）；进程内线程安全有界 LRU+TTL 缓存（默认 256 项/30 分钟，可注入时钟）保存候选查询上下文：`get_train_details` 缓存未命中返回 `NO_RESULT`（错误码 `ONLINE_CACHE_MISS`，提示重新查询）并调用 `/train/line`；`check_availability` 用原查询参数重调 `/train/ticket` 按车次+站码匹配刷新价格/余票/来源/查询时间，缓存未命中同样返回 `NO_RESULT` 提示重查，不伪造。
- **错误与空结果**：区分 `RAILWAY_TIMEOUT`（可重试）、`RAILWAY_AUTH_ERROR`/`RAILWAY_NOT_CONFIGURED`、`RAILWAY_QUOTA_EXHAUSTED`、`RAILWAY_RATE_LIMITED`/`RAILWAY_MAINTENANCE`/`RAILWAY_SERVICE_UNAVAILABLE`（按类别决定可重试）、`RAILWAY_INVALID_REQUEST`、`RAILWAY_MALFORMED_RESPONSE`/`RAILWAY_RESPONSE_TOO_LARGE`、`RAILWAY_NETWORK_ERROR` 与 `RAILWAY_CANCELLED`；空结果/无数据（含上游无信息）为 `NO_RESULT` 且 `items=[]`/`data=null` 不报故障；无票为 `SUCCESS` 且 `availability=INSUFFICIENT`。在线失败时 `search_trains`/`get_train_details`/`check_availability` 返回 `UNAVAILABLE` 或 `FAILED`（取消/畸形/非法请求为 `FAILED`）+脱敏中文错误，`plan_trip` 将失败查询标记为 `coverage_gaps` 的 `DATA_UNAVAILABLE`（`UNVERIFIED`，待核实，不判无票）并保留推荐/冲突语义；错误不含凭据、URL、上游正文或堆栈。
- **故障后授权降级**：在线失败且结果为非取消/非空数据时，在成功完成的轮次持久化 `conversation_states.focus["railway_source"]`（`mode=ONLINE,pending_switch=true,last_error_code,last_error_category,failed_query?,updated_at`），工具上下文包含引导模型询问用户重试或切换本地模拟的说明（不自动切换、不覆盖旧结果/旧计划）。下一轮仅在存在 `pending_switch` 时由后端确定性识别用户明确同意（切换 `SIMULATED`、清除 `pending_switch`；若保存了 `search_trains` 的 `failed_query` 且本轮无查票任务，自动以 `LOCAL_SIMULATED` 只读重跑）或拒绝（清除 `pending_switch`、保持 `ONLINE`、不运行模拟查询、保留原结果）；模型/文档不能授权切换，新会话不继承旧会话切换。
- **调用界限、取消与只读**：在线请求受 `railway_timeout_seconds`、2,000,000 字节最大响应（流式超限中止关闭）与单次请求约束，不自动重试；`AgentContext` 新增可选取消检查在请求前及流式读取中中止并关闭连接，取消返回安全 `FAILED`/`RAILWAY_CANCELLED`（不落为成功），调度器取消语义与单一终态不变；仅 GET 只读 `/train/ticket` 与 `/train/line`，不写本地模拟库存或在线库存/订单。`plan_trip` 的在线查询窗口按上海业务日最多 3 天，超限返回 `RAILWAY_INVALID_REQUEST` 并由规划标记待核实。
