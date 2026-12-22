# SQLite 数据与交易契约

Q80～Q83、Q86 已确认。下表是领域表基线，列出必要字段和约束，尚未创建数据库。按[工程规范](architecture.md)用 SQLAlchemy 2 建模、Alembic 迁移，每个连接启用外键。除关联表可用复合主键外，记录使用 UUID 主键 id。时间统一保存为可排序的 UTC 时间，业务日期按中国标准时间解释。人民币金额用整数分，未知值用 NULL。结构化 JSON 必须先校验。

## 七个领域与二十张表

| 表 | 核心字段与约束 |
| --- | --- |
| conversations | title、created_at、updated_at，按更新时间索引 |
| messages | conversation_id、client_message_id、role、content、citations、status、feedback、created_at。会话内客户端消息 ID 唯一，按会话与时间索引 |
| conversation_states | conversation_id 唯一，focus、slots、summary、result_refs、revision，仅原会话可读 |
| trips | title、trip_type、status、budget_amount_fen、budget_scope、constraints、preferences、revision、created_at、updated_at。状态 DRAFT 或 SAVED，偏好仅对本计划生效 |
| trip_segments | trip_id、position、origin、destination、constraints。同计划位置唯一，最多 4 段 |
| trip_legs | segment_id、position、service_snapshot、seat_type、price_fen、source。每段最多两个区间，段内位置唯一 |
| trip_passengers | trip_id 与 passenger_id 联合主键，完整计划关联 1～5 人 |
| passengers | display_name、position 唯一排序号。幂等预置本人、小王、小李、小张、小陈，显示名可改，不采集证件和联系方式 |
| orders | trip_id 可空、order_number 唯一、created_at。状态从票据计算，计划删除后保留订单 |
| tickets | order_id、passenger_id、replaces_ticket_id 可空且唯一、status、snapshot、price_fen、issued_at。按订单和乘车人索引，替换关系指向同订单中同一人的旧票 |
| pending_operations | conversation_id、order_id 可空、type、status、targets、quote、expected_revision、created_at、expires_at、result。每会话最多一个 PENDING，操作 ID 是幂等键 |
| order_events | order_id、operation_id、event_type、ticket_ids、amount_fen、created_at。按订单与时间索引，同一成功操作只产生一条汇总事件 |
| stations | station_code 唯一、name、city，按城市索引 |
| simulated_services | train_number、origin_station_id、destination_station_id、departure_at、arrival_at。车次、发站、到站与出发时刻联合唯一 |
| simulated_inventory | service_id、seat_type、capacity、remaining、price_fen。车次实例与席别联合唯一，余量在 0 与容量之间 |
| knowledge_documents | source_url、title、publisher、scope、version、effective_at、expires_at、verified_at。来源与版本联合唯一 |
| knowledge_chunks | document_id、parent_id、section、position、content、related_ids。文档内位置唯一，引用绑定具体版本 |
| agent_runs | conversation_id、message_id、status、started_at、finished_at、last_sequence、token_usage、error_code。按会话与执行时间索引 |
| tool_executions | run_id、task_id、tool_name、depends_on、status、started_at、finished_at、redacted_summary。同一执行内任务 ID 唯一 |
| experiment_runs | experiment_group、config、metrics、artifact_path、created_at。大文件另存，记录相对路径 |

### 模拟铁路实现补充（W02 #13，迁移 0003）

- 上表三张铁路表的核心字段、唯一约束与库存 CHECK（容量 > 0、余量在 0 与容量之间、价格非负）按原契约实现。
- `simulated_services` 增加可空 JSON 列 `stops`，保存有序经停（站名、可空站码、相对业务日天数偏移与当地到发时刻）。写入前与读取时均用 Pydantic 校验；`NULL` 表示经停信息未知，不根据起终点或线路推导补齐。这是对既有二十张表契约的最小扩展（理由、风险与待用户知悉状态见[本地模拟铁路查询](local-simulated-railway.md)）。
- 为查询添加 `ix_simulated_services_origin_departure` 与 `ix_simulated_services_departure_at` 索引；站码、车次实例与库存唯一性及外键语义不变。

### 知识库实现补充（W03 #18，迁移 0004）

- 上表 `knowledge_documents`（来源与版本联合唯一）与 `knowledge_chunks`（文档内位置唯一、`document_id` 外键级联、`parent_id` 可空自引用）按原契约实现。
- 为满足分类浏览、关键词检索、内容哈希冲突检测、启用/不可用说明与原文位置，文档增加 `category`、`keywords`（JSON）、`content_hash`、`enabled`、`unavailable_reason`；片段增加 `location`。日期字段使用可空 `DATE`，未知为 `NULL`。这是对既有契约的最小扩展，理由、风险与待用户知悉状态见[官方铁路知识库](knowledge-base.md)。

### 出行计划与乘车人实现补充（W04 #15，迁移 0005）

- 按原契约创建 `passengers`、`trips`、`trip_segments`、`trip_legs`、`trip_passengers` 五张表，未新增多余表或列。`passengers` 仅含 `id`、`display_name`、`position`（唯一、非负），不收集真实证件或联系方式。
- `revision` 按契约保存在 `trips`；行程段与乘车区间随所属计划的 `revision` 做并发校验，不另增列。`trip_segments.origin`/`destination` 以 JSON 保存城市或指定车站结构（含稳定站点 ID、站码、名称与城市），`constraints` 以受校验 JSON 保存出发日期、时间窗、车型/席别、仅直达、最短主动停留要求。
- `trip_legs.service_snapshot` 以受校验 JSON 保存标准化车次快照（车次、车型、起讫站、完整带时区到发时间、耗时、余票、可用性、来源与查询时间）；`seat_type`、`price_fen`、`source` 按契约列保存。
- 硬预算作用域与金额保存在 `trips.budget_amount_fen`/`budget_scope`；偏好预算保存在 `trips.preferences` JSON（`preferred_budget`，`mode=PREFERRED`），计划级硬约束保存在 `trips.constraints` JSON。预算作用域为 `TRIP_TOTAL`、`TRIP_PER_PERSON`、`SEGMENT_TOTAL`、`SEGMENT_PER_PERSON`。
- 数据库层含 `CHECK`：乘车人位置非负、计划 `status`/`trip_type`/`budget_scope` 合法、预算非负且金额与作用域成对、`revision >= 1`、段位置 1～4、区间位置 1～2、价格非负；`trip_segments`/`trip_legs`/`trip_passengers` 外键按契约级联，`trip_passengers.passenger_id` 对乘车人为 `RESTRICT`。1～5 人、1～4 个有序段、每段最多两个区间与 1～5 名完整计划乘车人由应用层严格校验。该实现未扩展既有表列契约，无需用户另行确认。

### 工具执行轨迹实现补充（W05 #22，迁移 0006）

- 按原契约创建 `tool_executions` 表：`id`（UUID 主键）、`run_id`（外键 `agent_runs.id`，`ON DELETE CASCADE`）、`task_id`、`tool_name`、`depends_on`（JSON 任务 ID 列表）、`status`（`RUNNING`/`COMPLETED`/`FAILED`/`SKIPPED`/`CANCELLED` 的 `CHECK`）、可空 `started_at`/`finished_at`、可空 JSON `redacted_summary`。同一执行内 `task_id` 唯一（`uq_tool_executions_run_id_task_id`），并按 `run_id` 建索引 `ix_tool_executions_run_id`。
- `redacted_summary` 写入前经 Pydantic `RedactedSummary`（`extra="forbid"`）校验，仅保存状态、耗时、结果状态、条目数、脱敏错误码、异常类名 `error_type`、降级标记、缺失字段、阻塞依赖与 `usage`（工具任务无模型 token 时显式 `null`，不补零伪造），不保存原始参数、密钥、异常栈或绝对路径。被跳过的任务 `started_at` 为空、`finished_at` 非空；取消的在途任务保留已记录的 `started_at` 并把状态置为 `CANCELLED`，晚到结果不覆写。run 实际 token 用量仍只保存在 `agent_runs.token_usage`，通过 `RunManager.execution_trace(run_id)` 与任务轨迹一起只读核对；无新增表/列或迁移。
- 删除会话时显式清理 `agent_runs`，由外键级联清理其 `tool_executions`；不触碰独立业务记录。本次未扩展其他表列契约。

### 分支版本与反馈实现补充（W07 #5，无迁移）

- 未新增表、列或迁移。回答版本树作为受 Pydantic `BranchLayout` 严格校验的 JSON 保存在既有 `conversation_states.focus["conversation_branches"]`（含 schema 版本、版本组活动位置、版本节点、来源动作、画布快照与后续追问引用）；消息正文/状态与反馈仍保存在既有 `messages` 表（反馈复用 `messages.feedback`），执行仍保存在 `agent_runs`。
- 单条失败消息传统重试的写保护执行 ID 保存在 `conversation_states.focus["write_guarded_run_ids"]`（有界最近 128 项）；`load_context` 结合分支版本来源动作与写保护集合决定是否允许派发写工具。分支状态更新只扩展既有 `conversation_states.focus` 结构化 JSON，不改动七域二十张表基线；这是对既有契约的最小实现补充，待用户知悉。

### 在线铁路来源状态（W08 #14，无迁移，待用户知悉）

- 未新增表、列或迁移（head 继续 `0006_tool_executions`）。在线/本地来源切换与故障待确认状态只复用既有 `conversation_states.focus["railway_source"]` JSON：`{"mode":"ONLINE"|"SIMULATED","pending_switch":bool,"last_error_code"?:str,"last_error_category"?:str,"failed_query"?:{"tool":str,...有界脱敏只读查询参数},"updated_at":iso}`。该键仅由后端在成功完成的轮次经既有 `persist_assistant_message` 更新，不覆盖无关 focus 键、结果引用、历史展示集合或业务表；失败/取消不提交该状态。新会话状态独立，不继承旧会话切换。
- 在线候选查询上下文仅保存在单进程内存的线程安全有界 LRU+TTL 缓存（默认 256 项/30 分钟），不落库、不跨进程持久化；进程重启或过期后 `get_train_details`/`check_availability` 返回 `NO_RESULT` 提示重新查询，不伪造缓存结果。在线凭据仅从后端配置/本地 `.env` 读取，不写入数据库、日志、响应或缓存。该 `focus` 保留键为对既有契约的最小实现补充，**待用户知悉**；如用户不同意，可仅移除该观察/授权状态，不影响既有表结构与本地模拟数据。

### 知识问答校验快照与引用（W07 #20，无迁移，待用户知悉）

- 未新增表、列或迁移。知识问答消息的经后端校验引用对象保存在既有 `messages.citations`（JSON，`list[object]`，字段见 `docs/api.md` 的 W07 #20 实现补充）；无引用轮次保持 `[]`。
- 最近一次知识问答的补全与校验快照保存在既有 `conversation_states.focus["last_knowledge_qa"]`（含 `status`、`resolution`、`validation`、`missing_fields`、`sufficiency_level`、`conflicts`、引用数量等受校验 JSON），仅用于可解释性与测试观察，不携带原文全量。该保留键为对既有 `focus` JSON 的最小实现扩展，不需数据库迁移，**待用户知悉**；如用户不同意，可仅移除该观察快照而不影响引用与安全校验。

### 行程画布联动实现补充（W08 #24，无迁移，待用户知悉）

- **无新增表/列/迁移**：迁移 head 继续为 `0006_tool_executions`。画布权威数据不另建表，计划/段/区间/乘车人仍复用既有 `trips`/`trip_segments`/`trip_legs`/`trip_passengers`/`passengers`；`modify_trip` 与 `PATCH /api/trips/{id}` 共用修改用例并通过既有 `trips_service.save_trip` 条件更新 `revision = revision + 1` 原子写回（失败/冲突/取消不部分写入，原计划保持）。
- **会话状态保留键（复用 `conversation_states.focus` JSON）**：成功完成包含画布更新的轮次后写入 `focus["last_canvas"]`（严格 `CanvasData` JSON）、`focus["active_plan"]={"trip_id","revision"}`，并在既有 `result_refs` 中追加 `{"kind":"trip","id","revision"}` 最新引用；旧引用保留作历史追踪。`build_agent_context` 对同一 trip 的冲突 revision 保持拒绝语义：追加式历史 refs 仅在 `focus.active_plan` 明确指向该 trip 的最新 ref revision 时才绑定当前版本，否则不绑定（防止伪造/冲突版本绕过）。不覆盖 `focus` 中 `last_knowledge_qa`、`conversation_branches` 等无关键；失败/取消不提交这些状态。
- **PATCH 绑定同步**：直接画布提交 `PATCH /api/trips/{id}` 成功后，仅在确实引用该计划的匹配会话（`focus.active_plan.trip_id` 或最新 `result_refs` 指向该计划）内同步 `focus["last_canvas"]`、`focus["active_plan"]` 并追加最新 `result_refs`，以 `bump_revision=False` 更新状态视图（与原 `conversation_branches`、消息、分支版本快照、订单/票据无关，不修改历史消息或分支树）；显式请求 `conversation_id` 时只同步该会话，无关会话不被修改。这是对既有 `focus/result_refs` 契约的最小实现扩展，**待用户知悉**；如用户不同意，可改用显式会话参数同步绑定，不影响计划表与画布数据本身。
- **REST 来源与在线失败**：`GET/PATCH /api/trips/{id}` 使用应用装配的 settings/在线客户端；`PATCH` 来源取绑定会话 `focus["railway_source"].mode` 或服务端默认（有凭据在线优先），在线失败返回 503 脱敏错误且不写入、原计划保持，不降级本地模拟改写。在线候选经停只在内存缓存与只读 `/train/line` 查询，不新增表列或持久化。

删除会话只清理其消息、状态、执行轨迹及未提交待办。已办理记录保留，解除失效会话关联；不能级联删除订单、车票及独立保存的计划。删除计划可级联删除段、区间和乘车人关联，不删除乘车人或历史订单。revision 只用于并发校验。

## 票据与事务

- 一次模拟购票产生一笔订单，每人每个乘车区间一张票。不可变快照含乘车人显示名、原行程段与区间标识、车次、站点、完整到发时间、席别、价格、来源及出票时间。查询订单直接读快照。按段退改须列明该段受影响的所有票。
- ISSUED 可转为 REFUNDED、CHANGED 或 COMPLETED。成功改签将原票标为 CHANGED，并创建关联原票的新 ISSUED 票。订单读取时，应用时钟达到或超过票据快照的到达时刻即将有效 ISSUED 票展示为 COMPLETED，保留库内状态、快照及办理历史。已完成的票不能再次办理。
- 订单聚合排除 CHANGED 的旧票。全部退票为 REFUNDED；存在未退票且这些票均已完成为 COMPLETED；其余有退票的订单为 PARTIALLY_REFUNDED；否则为 ISSUED。完成订单仍展示历史退改记录。
- 准备时生成 PENDING，初始有效期 10 分钟。撤销为 CANCELLED，到期为 EXPIRED，关键条件变化为 INVALIDATED。到期或条件变化需重新报价、再次明确确认。
- 明确确认后，外部复核先于短写事务。事务内按操作 ID、当前状态、有效期、版本、目标票状态与金额重新核验，条件更新为 CONFIRMED，执行库存与票据变更、写事件和 SUCCEEDED 结果后一次提交。库存扣减必须有余量条件。失败回滚，核实未成功后另记 FAILED。结果未知先按操作 ID 查询，重复请求返回同一结果。
- 在线数据仅供查询和快照，绝不修改外部库存。本地模拟库存仅对有对应模拟车次的操作扣减或返还。见[查询与交易隔离决策](adr/0002-simulated-ticketing.md)。

## 验收

验证两人直达往返产生四张票，单退小王返程仅影响一张；同一确认并发提交只生效一次；改名、删除原计划不改变票面；过期确认不扣库存；写入中断后库存、订单、票据、事件一致。检查初始化重复运行不覆盖已修改的乘车人昵称。

### 方案对比结果集快照（W09 #25，无迁移，待用户知悉）

- **无新增表/列/迁移**：迁移 head 继续为 `0006_tool_executions`。对比与采用不新增持久化表，复用既有 `conversation_states.focus` JSON 与 `trips`/`trip_segments`/`trip_legs` 等计划表；采用/组合与文字 `modify_trip`、REST `PATCH` 共用 `trips_service.save_trip` 原子递增 `revision`，失败/冲突/过期/数据不可用不部分写入，原计划保持。
- **`conversation_states.focus["planning_result_sets"]`**：以 `result_set_id` 字符串为键的 JSON 字典，值为严格 `PlanningResultSet`（`result_set_id`、`plan_id`、`revision`、`source`、`queried_at`、`expires_at`（`queried_at+30 分钟`，与展示 TTL 一致）、`plan: TripPlan`、`planning_result: PlanningResult`）。成功 `plan_trip`/`modify_trip` 工具输出与 REST `PATCH /api/trips/{id}` 成功后合并写入，按查询时间最多保留最近 3 个快照；成功采用后生成新 `result_set_id`（绑定新 revision）的新快照并复用原规划推荐候选，保证后续比较/推荐/对话与最新 revision 一致。缺失/损坏/过期/非当前计划 revision/越权的旧结果集拒绝采用或比较（返回中文冲突错误），不误选旧引用。失败、取消不写入该键，不覆盖 `working_memory`/`session_memory`/`last_knowledge_qa`/`conversation_branches` 等既有状态。
- **`CanvasData.comparison` 派生数据**：对比数据由快照 `planning_result` 与当前计划实时计算并随 `focus["last_canvas"]`/SSE 画布 JSON 保存，不单独建表；`GET /api/trips/{id}` 在未提供规划结果时返回 `comparison=null`。该 `focus` 保留键与 REST `selection` 采用语义为对既有契约的最小实现扩展，**待用户知悉**；如用户不同意，可仅移除结果集快照观察键并保留计划表/现有画布数据不受影响。

### 行程持久化管理补充（W10 #27，无迁移，待用户知悉）

- **无新增表/列/迁移**：#27 交付时迁移 head 为 `0006_tool_executions`（未创建 `orders`/`tickets` 等 #28 表）；W10 集成 #28 后迁移 `0007_orders_ticketing` 为当前 head。复用既有 `trips`/`trip_segments`/`trip_legs`/`trip_passengers`/`passengers` 与 `conversation_states.focus`/`result_refs` JSON。
- **单一事务与条件版本**：`save_trip` 领域新用例（`mark_trip_saved`）、`rename_trip`、`copy_trip`、`delete_trip` 均按 `trips.revision = expected_revision` 条件更新/删除（复制先校验源 revision），写入注入时钟 `updated_at`、同一事务内 `flush`/提交、失败回滚；不存在的计划与过期版本分别抛出 `TripNotFound`/`TripRevisionConflict(current_revision)`，不产生部分写入。修改出行内容（非仅标题）将 `SAVED` 计划状态置为 `DRAFT`；保存 `DRAFT→SAVED`（可带标题更新），重命名保留状态；标题去除首尾空白后非空且 ≤200 字符；复制生成新独立计划 ID、`revision=1`、状态 `DRAFT`、默认标题“原名称 · 副本”，新段/区间/乘车人关联行均独立创建，不共享子表行、不携带订单；删除仅级联删除该计划的 `trip_segments`/`trip_legs`/`trip_passengers`，不删除 `passengers`、其他计划或历史订单。
- **未来订单关联设计约束（待 #28 落实）**：`orders.trip_id` 必须为可空外键且 `ON DELETE SET NULL`（或等价解除关联），确保删除/复制计划不级联删除订单；本票未创建该表/迁移。删除计划后应用层清除引用该计划的会话 `focus.active_plan`/`focus.last_canvas` 并过滤对应 trip/plan `result_refs`；`POST /api/conversations` 接受显式 `trip_id` 时写入 `focus.active_plan`、`focus.last_canvas`、单个 trip 引用与续编基线 `focus["trip_resume_baseline"]={"trip_id","revision","plan":TripPlan}`（**待用户知悉**）作为明确续编绑定；保存/重命名/复制后沿用既有绑定同步规则追加 `result_refs`（旧引用保留作历史追踪），“更新原计划”保存成功后刷新基线；`POST /api/trips/{id}/copy` 的 `restore_original=true` 在复制同一事务内恢复原计划内容/状态到基线快照并清除该会话基线（revision 仍条件递增）。分类口径（规划中/待出发/进行中/已结束）与列表摘要 `today`/`total_price_fen` 由应用层计算，不新增数据库列。该实现未扩展既有五张计划/乘车人表列契约，**待用户知悉**。

### W10 #28 实现补充（订单、票据、待确认操作与历史，迁移 0007，待用户知悉）

- **迁移 0007_orders_ticketing（head 由 0006_tool_executions 升级）**：按契约创建 `orders`、`tickets`、`pending_operations`、`order_events` 四张表；`app/ticketing/models.py` 已在 `main.py`、`migrations/env.py`、`core/startup.py` 注册。`upgrade`/`downgrade` 均可用（降级回 `0006_tool_executions` 时仅删除这四张表）。
- **`orders`**：`id`、可空 `trip_id`（外键 `trips.id ON DELETE SET NULL`，删除或复制计划不级联删除订单）、唯一 `order_number`、`created_at`；按 `created_at`/`trip_id` 索引。状态不落库，由票据实时计算；订单号由操作 ID 确定性生成 `RM-<operation_id 前 12 位十六进制大写>`。
- **`tickets`**：`order_id`（`orders.id ON DELETE CASCADE`）、`passenger_id`（`passengers.id ON DELETE RESTRICT`）、可空且唯一 `replaces_ticket_id`（自引用 `tickets.id ON DELETE SET NULL`）、`status`（`ISSUED`/`REFUNDED`/`CHANGED`/`COMPLETED` CHECK）、严格 Pydantic `TicketSnapshot` 校验后写入的 `snapshot` JSON、非负整数 `price_fen` CHECK、`issued_at`；按订单、乘车人及订单+乘车人建索引。本票只写入 `ISSUED` 票且 `replaces_ticket_id` 恒为 `NULL`；替换关系“同订单同一人的旧票”的写入与校验入口属于后续退改票范围，本票未交付。快照固化办理时乘车人显示名、原计划 ID 与标题、段/区间标识、车次、站点、完整带时区到发时间、席别、票价、来源、查询时间与出票时间；计划改名/改期/删除、乘车人改名均不改票面。
- **`pending_operations`**：`id`（操作 ID/幂等键）、`conversation_id`（可空外键 `conversations.id ON DELETE SET NULL`）、可空 `order_id`（`orders.id ON DELETE SET NULL`）、`type`（`BOOKING`/`REFUND`/`CHANGE` CHECK）、`status`（`PENDING`/`CONFIRMED`/`SUCCEEDED`/`FAILED`/`CANCELLED`/`EXPIRED`/`INVALIDATED` CHECK）、`targets`/`quote` JSON、`expected_revision >= 1` CHECK、`created_at`、`expires_at`、可空 `result` JSON。部分唯一索引 `uq_pending_operations_pending_conversation(conversation_id) WHERE status = 'PENDING'` 与应用层事务共同保证每会话最多一个 `PENDING`；新报价会先将旧 `PENDING` 条件置为 `INVALIDATED` 并写入脱敏结果。`quote` 写入前经严格 `BookingQuote` 校验（`extra="forbid"`、金额整数分、带时区 UTC 时间、可选 `segment_positions` 与票据段一致，**待用户知悉**）；`result` 经严格 `PendingResult` 校验，成功操作保存订单/票数/金额与说明，重复确认按操作 ID 返回同一结果。终态写入（`FAILED`/`CANCELLED`/`EXPIRED`/`INVALIDATED` 等）使用 `WHERE status='PENDING'`（及所属会话校验）条件更新，重复/并发调用不覆盖已记录终态；确认异常先核实实际状态再条件记录终态，取消发生在提交后仍同步已成功待办/订单结果与引用。
- **`order_events`**：`order_id`（`orders.id ON DELETE CASCADE`）、唯一 `operation_id`（保证同一成功操作只产生一条汇总事件）、`event_type` CHECK、`ticket_ids` JSON、可空非负 `amount_fen` CHECK、`created_at`；按 `order_id`+`created_at` 索引。购票成功写入一条 `BOOKING_ISSUED` 汇总事件。
- **删除与状态策略**：删除会话时显式清理该会话非 `SUCCEEDED` 待办，由外键解除成功待办会话关联，已办理订单/票/事件独立保留；删除计划仅将 `orders.trip_id` 置空；删除会话/计划均不删除订单、票据或历史。`conversation_states.focus["working_memory"]["pending_operation"]` 与数据库待办状态保持同步（状态枚举扩展 `SUCCEEDED`/`FAILED`/`INVALIDATED`，成功时 `confirmed=true`），成功确认后在既有 `result_refs` 追加 `{"kind":"order","id":...}`；不新增其他持久化表或 focus 保留键。票据/订单 JSON 均在边界严格校验，未知/损坏数据拒绝返回或执行。上述表结构、部分唯一索引与状态同步语义为按 `docs/database.md` 契约的 #28 实现，**待用户知悉**。

### 算法实验室检索分析快照（W11 #32，无迁移，待用户知悉）

- **无新增表/列/迁移**：迁移 head 继续为 `0007_orders_ticketing`。实验结果、解析预览与执行追踪均不从数据库新建表：实验只读扫描 `artifacts/experiments`（或 `RAILMIND_EXPERIMENTS_DIR`）下的 `experiment_run.json`；执行追踪只读复用既有 `agent_runs` 与 `tool_executions` 脱敏记录；NLP 预览只在内存中调用既有语义服务与纯状态追踪函数，不写会话。
- **`tool_executions.redacted_summary.display_text`（可选脱敏字段，无新增列/迁移，待用户知悉）**：`RedactedSummary` 新增可选字段 `display_text`（默认 `None`，仅在需要时写入，为 `None` 时保持既有摘要结构不新增键）；确认内部任务 `confirm_pending_operation` 在开始与 `COMPLETED`/`FAILED`/`CANCELLED` 收尾时写入与聊天 SSE 一致的 `确认模拟购票`/`确认模拟退票`，实验室追踪优先读取该字段并在旧数据缺失时回退既有工具中文名（`confirm_pending_operation` 旧数据回退 `确认模拟购票`）。不新增数据库列或迁移。
- **`conversation_states.focus["retrieval_analyses"]`（新增保留键，待用户知悉）**：JSON 对象，键为 run ID 字符串，值为严格 `RetrievalAnalysisSnapshot`（字段见 `docs/api.md` W11 #32 补充：补全问题/条件、BM25/BGE/RRF/重排轨迹前 10/6、最终证据脱敏摘录、充分性、耗时、降级与错误、`mode`、`run_id` 等，`extra="forbid"`）。仅在执行成功完成时，由既有 `persist_assistant_message` 同一事务从本轮真实 `search_railway_knowledge` 工具输出（成功/无结果/需澄清）或失败结果（不可用/失败）构建并写入；同一 run 重写时替换旧项，最多保留最近 8 个 run（按写入顺序淘汰最旧），不覆盖 `last_semantic_parse`/`last_knowledge_qa`/`working_memory`/`session_memory`/`conversation_branches`/`planning_result_sets`/`last_canvas` 等既有键。失败且无正文或取消的执行不提交该快照；失败/取消轮次的任务状态仍由既有 `agent_runs`/`tool_executions` 保留。写入前与读取时均用 Pydantic 严格校验，损坏快照在读取接口返回 `INVALID_SNAPSHOT` 而不暴露原始内容。该保留键为对既有 `focus` JSON 的最小实现扩展，**待用户知悉**；如用户不同意，可仅移除该观察快照键与 `/api/lab/conversations/{id}/retrieval` 读取，不影响对话执行、消息、任务轨迹或知识引用校验。

### W11 #29 实现补充（退票交易、待办与事件，无新增迁移，待用户知悉）

- **无新增表/列/迁移（head 继续 `0007_orders_ticketing`）**：既有迁移 0007 的 `tickets.status` 已允许 `REFUNDED`，`pending_operations.type` 已允许 `REFUND`、状态 CHECK 已允许 `PENDING`/`CONFIRMED`/`SUCCEEDED`/`FAILED`/`CANCELLED`/`EXPIRED`/`INVALIDATED`，`order_events.event_type` CHECK 已允许 `REFUND_SUCCEEDED`（且 `operation_id` 唯一保证同一成功操作仅一条汇总事件）；本票不新增迁移 0008、不扩展枚举或表结构。订单状态仍不落库，由票据实时计算。
- **退票待办 `pending_operations`**：`type="REFUND"`、`status="PENDING"`、`order_id` 指向目标订单、`targets` 为目标票 ID 字符串列表、`expected_revision` 固定为 `1`（退票不绑定计划 revision，执行前直接核对订单/票据/规则/库存条件）、`expires_at` 为注入时钟 `now+10 分钟`；`quote` 写入前经严格 `RefundQuote`（`extra="forbid"`）校验：包含 `order_id`/`order_number`/订单退前退后状态/逐票 `RefundQuoteTicket`（票面价格、手续费、应退、规则版本及票面关键快照字段，校验手续费+应退=票面价格）/乘客/合计/`rule_version`/`rule_source`/`segments`/`impact`/`evaluated_at`，并校验票集、乘客、分段落与合计一致。同一会话新报价在同一事务将旧 `PENDING` 置 `INVALIDATED`（`SUPERSEDED`），部分唯一索引 `uq_pending_operations_pending_conversation` 保持每会话最多一个 `PENDING`；退票确认后 `result` 仍写入严格 `PendingResult`（新增可选 `fee_fen`、`rule_version`；`total_amount_fen` 为应退合计、`ticket_count` 为目标票数、`message` 含手续费/应退/当前订单状态），`order_id` 与待办关联指向目标订单。同一操作 ID 重复确认返回同一成功结果，不重复退票/返还库存/写事件。
- **票据与库存条件更新**：退票短写事务逐票条件更新 `tickets.status='REFUNDED'`（同时约束 `id`、`order_id`、`status='ISSUED'`），唯一命中一份当前 `ISSUED` 票；不修改不可变票面 `snapshot`、`price_fen` 或 `replaces_ticket_id`（改签替换关系仍属后续 #30 范围）。本地模拟库存返还仅针对目标票快照 `source='LOCAL_SIMULATED'`，按 `(service_id, seat_type)` 汇总 `restore_count` 后条件更新 `simulated_inventory.remaining = remaining + restore_count WHERE remaining IS NOT NULL AND remaining + restore_count <= capacity`；在线来源票据仅保留快照记录，绝不修改在线或本地库存；库存/票态条件不满足使整个事务回滚并另行条件置待办终态/`INVALIDATED`，不留下部分退票。退票事件仍使用 `order_events`：退票成功写入一条 `REFUND_SUCCEEDED` 事件，`ticket_ids` 为目标票、`amount_fen` 为应退合计（票价减手续费），`operation_id` 为退票待办 ID；订单历史在同时间戳时按 `created_at`、事件类型优先级（`BOOKING_ISSUED` 先于 `REFUND_SUCCEEDED` 先于 `CHANGE_SUCCEEDED`）与 ID 稳定排序，保证刷新后历史顺序一致。修改/重命名/删除原计划不修改订单、票据快照、退款事件或历史；删除计划仅将 `orders.trip_id` 置空，删除会话仍按既有策略仅解除成功待办会话关联、保留订单/票/事件。
- **已核验退票规则绑定（无新增表/列）**：退票费率结构化规则不落新表，代码内 `refund_rules.py` 定义严格规则模型与来源版本 `12306-window-refund@2026-12-20#qa-5`（来源 `https://kyfw.12306.cn/otn/gonggao/windowRefund.html`《售票窗口退票》版本 `2026-12-20` 第 5 片段/问答 5，含开车前 8 天/48 小时/24 小时档位、5 角尾数取整与最低 2 元），运行时只读校验 `knowledge_documents` 中该来源版本的启用/核验/生效/失效状态与 `knowledge_chunks.position=5` 的章节定位及内容 SHA-256；任一不满足即视为规则不可用，试算不报确定金额、准备退票拒绝，不读取原型演示费率。
- **规则查询不新增存储**：退票不修改知识库、不新增会话 `focus` 保留键；状态同步仅复用既有 `working_memory.pending_operation`（`operation_type="REFUND"`，报价摘要含 `order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`impact_summary` 等）与 `result_refs` 的 `order` 引用（按 `kind+id` 幂等去重）。以上均为对既有票务表 JSON 与状态契约的 #29 实现补充，**待用户知悉**。

### W12 #30 实现补充（改签交易、旧票替换与新票关联、无新增迁移，待用户知悉）

- **无新增表/列/迁移（head 继续 `0007_orders_ticketing`）**：既有约束已覆盖改签：`tickets.status` 允许 `CHANGED`，`tickets.replaces_ticket_id` 可空唯一自引用外键（同订单同人旧票替换关系唯一，`ON DELETE SET NULL`），`pending_operations.type` 允许 `CHANGE`，`order_events.event_type` 允许 `CHANGE_SUCCEEDED`；不新增迁移 0008 或改变表结构。订单状态仍不落库，由票据实时计算并排除 `CHANGED` 旧票。
- **改签待办 `pending_operations`**：`type="CHANGE"`、`status="PENDING"`、`order_id` 指向目标订单、`targets` 为原票 ID 字符串列表、`expected_revision` 固定为 `1`（改签依据票据快照、替代车次与已核验规则，不绑定计划 revision）、`expires_at=now+10 分钟`；`quote` 写入前经严格 `ChangeQuote`（`extra="forbid"`）校验：包含订单号、订单改前改后状态、逐票原票/新票快照字段、逐票 `change_fee_fen`/`difference_refund_fee_fen`（校验 `fee_fen=change_fee_fen+difference_refund_fee_fen`）、规则版本、原票合计、新票合计、手续费合计、改签手续费合计、差额退票费合计、价差合计、结算合计与结算方向、可选 `difference_fee_rule_version`/`difference_fee_rule_source`（逐票差额退票费 >0 时须与已核验退票规则 `12306-window-refund@2026-12-20#qa-5` 版本/来源一致，未收取时须为 `null`）、分段落影响、`ChangeImpact`、评估时间；并校验票集/乘客/分段/合计/结算方向一致、新旧本地库存返还条目与扣减条目分别对应本地旧票与本地新票、在线旧票不产生本地返还且 `modifies_online_inventory`/`real_payment` 恒为假。同一会话新报价在同一事务将旧 `PENDING` 置 `INVALIDATED`（`SUPERSEDED`，共享辅助按旧待办类型生成购票/退票/改签中文原因）；部分唯一索引保持每会话最多一个 `PENDING`。确认成功后 `result` 写入严格 `PendingResult`（`fee_fen` 为手续费合计（改签手续费+差额退票费）、`rule_version`、`total_amount_fen=abs(total_settlement_fen)`、`ticket_count=新票数`、`message` 含手续费构成/价差/结算/规则版本与来源/订单状态），同一操作 ID 重复确认返回同一结果。
- **旧票替换、新票关联与库存净额**：确认短写事务逐票条件更新 `tickets.status='CHANGED'`（`WHERE id=? AND order_id=? AND status='ISSUED' AND replaces_ticket_id IS NULL`），同单同人新建 `ISSUED` 票并写 `replaces_ticket_id=旧票 ID`（唯一约束防重复替换；旧票不可再改签，已改签生成的新票也不可再次改签）；旧票 `snapshot`、`price_fen`、`replaces_ticket_id` 不被修改，新票快照沿用旧票计划 ID/标题与乘客/段/区间/时间等固化字段并写入新替代车次、站点、时刻、席别、票价、来源和出票时间。本地库存按 `(service_id, seat_type)` 汇总新旧净变化 `delta = 旧本地票数 - 新本地票数`，单条条件更新 `simulated_inventory.remaining = remaining + delta WHERE remaining IS NOT NULL AND remaining + delta >= 0 AND remaining + delta <= capacity`；任一条件不满足整体回滚并置待办 `INVALIDATED`；在线旧票仅作快照不触碰在线库存。事件写入恰好一条 `CHANGE_SUCCEEDED`，`ticket_ids` 依次包含被替换旧票 ID 与对应新票 ID（便于追溯两张票），`amount_fen=abs(total_settlement_fen)`，`operation_id` 为改签待办 ID；订单历史仍按 `created_at`、事件类型优先级（`BOOKING_ISSUED` 先于 `REFUND_SUCCEEDED` 先于 `CHANGE_SUCCEEDED`）与 ID 稳定排序。订单详情同时返回旧票与关联新票；摘要的 `title`/`route_cities`/`departure_date`/`end_date`/`passenger_names`/`ticket_count`/`total_amount_fen` 与订单状态全部排除 `CHANGED` 旧票并计入新票（无活跃票时才回退全部票据防御），因此改签后摘要起止日期与 `departure_date` 过滤按新票计算，其他未改签票据不变。
- **改签与差额退票费规则不新增存储**：结构化改签规则定义于 `change_rules.py`，差额退票费复用 `refund_rules.py`（按问答 5/问答 6：新票低于原票时对差额按退票档位/开车后 20% 核收、5 角取整、最低 2 元、封顶差额基数），两规则共用 `rule_document.py` 校验既有 `knowledge_documents`（《改签》版本 `2026-12-20`、启用、已核验、生效/失效状态）与片段位置/章节定位/内容 SHA-256（改签问答 9、退票问答 5），并共用 `fee_rounding.py` 5 角尾数取整；改签规则不可用时不报确定金额、拒绝准备；需要差额退票费而退票规则不可用/未核验/失效/内容变化时同样不报确定金额、拒绝准备，确认复核置 `INVALIDATED`；不写知识库表、不新增列。工作记忆待办摘要与 `result_refs` 的 `order` 引用复用既有机制；改签摘要额外包含 `change_fee_fen`/`difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`（退票/购票摘要键集不变）；修改/重命名/删除原计划不失效改签待办、不修改票面快照或改签历史（删除计划仅置空 `orders.trip_id`）。以上均为对既有票务表/JSON/状态契约的 #30 实现补充，**待用户知悉**。
