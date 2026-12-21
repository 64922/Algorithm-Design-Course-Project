# W10 票 #28（[T27] 模拟购票与订单生成）验证记录

本文件记录 `#28` 的实现范围、共享语义与协议补充（待用户知悉）、逐条验收对应自动化证据、真实运行命令与结果、失败与修复、未测项与待确认项。仅实现 `#28` 模拟购票与订单生成（prepare_booking / list_orders / get_order_details 与只读订单 REST、确认处理器、迁移 0007、正式订单中心与行程关联）；未实现退票、改签或费用试算，未注册任何提交交易/出票/直接下单工具。未 push、未合并 main、未修改或关闭 GitHub issue。

- 分支：`codex/w10-t27`（独立工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w10-t27`）
- 起点：集成分支 `87af3e3`（合并 W10 #27 我的行程与持久化管理）
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：新增迁移 `0007_orders_ticketing`（head 从 `0006_tool_executions` 升级），创建 `orders`/`tickets`/`pending_operations`/`order_events`
- 默认测试不触网、不调用真实 DeepSeek/在线铁路 API、不消耗额度；使用临时 SQLite、注入时钟、受控 mock OpenAI、本地模拟车次与可注入只读在线复核器

## 1. 实现范围与模块

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/migrations/versions/0007_orders_ticketing.py` | 迁移 0007：四张票务表、唯一/CHECK/外键/索引、部分唯一索引 `uq_pending_operations_pending_conversation`（每会话最多一个 PENDING）；`upgrade`/`downgrade` 均可用 |
| `backend/app/ticketing/models.py` | ORM 模型：`Order`（`trip_id` 可空 `ON DELETE SET NULL`、唯一 `order_number`）、`Ticket`（`replaces_ticket_id` 可空唯一、状态 CHECK、非负价格、订单/乘车人索引）、`PendingOperationRecord`（部分唯一 PENDING、状态/类型 CHECK、`result` 可空 JSON）、`OrderEvent`（唯一 `operation_id`、订单+时间索引） |
| `backend/app/ticketing/schemas.py` | 严格 Pydantic 契约（`extra="forbid"`）：`QuotePassenger`/`BookingImpact`/`InventoryDeduction`/`QuoteTicket`/`QuoteData`（向后兼容扩展原字段并新增所选人/段/区间/票价/来源/影响/到期字段）、`PrepareBookingInput/Output`、`BookingQuote`/`TicketDraft`/`TicketSnapshot`（带时区 UTC 校验）、`OrderSummary`/`OrderTicketSnapshot`/`OrderEventRecord`/`GetOrderDetailsData`、`ListOrdersInput/Data/Output`、`GetOrderDetailsInput/Output`、`PendingResult`、`ConfirmationResult` |
| `backend/app/ticketing/errors.py` | 票务领域错误与状态码（版本冲突带最新 revision、越权、结果集缺失/过期、条件变化、数据无效等） |
| `backend/app/ticketing/common.py` | 待办快照/状态转换辅助（`load_pending_snapshot`/`mark_pending_terminal`，后者为 `WHERE status='PENDING'` 条件更新且仅一次生效）、10 分钟有效期 `QUOTE_TTL`、订单号确定性生成、本地模拟库存读取、乘车区间去重（`_leg_key`/`_unique_legs` 供报价/复核/确认共用）、`PendingSnapshot`；未保留无生产调用的未来退改辅助 |
| `backend/app/ticketing/booking_prepare.py` | `prepare_booking` 领域用例：计划授权后校验版本、乘车人、结果集归属/有效期/候选可行、可选严格 `segment_positions`（向后兼容，缺省全段；校验属于计划段）、所选行程段票价与余量已知且满足人数、本地模拟库存与 `simulated_services`/`simulated_inventory` 对应、在线仅快照不扣库存；同一事务旧 PENDING→INVALIDATED（`SUPERSEDED`）后写入新 PENDING 与完整报价快照（含 `segment_positions`），不写订单/票据/事件/库存；复用 `common._unique_legs` 无重复实现 |
| `backend/app/ticketing/booking_review.py` | 确认前外部复核：短读事务关闭后比对当前计划 revision、乘车人、本地库存价格/余量；在线区间调用注入的只读复核函数（默认基于既有只读查询）；不持有写事务，不写任何库存 |
| `backend/app/ticketing/booking_confirm.py` | `confirm_booking`：复核→短写事务条件 `PENDING→CONFIRMED`（并发唯一赢家）→再核验版本/乘客/价格/余量→条件扣本地库存→原子写订单、每人每区间 ISSUED 票快照、汇总事件、`pending_operations.result` 与 SUCCEEDED；终态 `_mark_terminal` 为 `WHERE status IN allowed_from` 条件更新且并发/重复只写一次；失败整体回滚并另行条件记录 FAILED/INVALIDATED/EXPIRED；异常捕获记录脱敏日志（异常类型+操作 ID，不含消息/栈）并先核实实际状态（已提交成功返回真实结果，不无根据断言已回滚）；同一 operation_id 幂等返回同一结果；`lookup_confirmation` 按操作 ID 核对并接入确认处理器异常核实生产路径 |
| `backend/app/ticketing/orders.py` | 订单状态计算（排除 CHANGED；全退 REFUNDED；均完成 COMPLETED；部分退 PARTIALLY_REFUNDED；否则 ISSUED）、只读订单列表/搜索/状态与出发日期过滤、详情与操作历史、票据快照严格校验与排序；删除仅测试调用且无生产入口的未用辅助 |
| `backend/app/ticketing/revalidation.py` | `OnlineReviewFn` 协议、默认在线只读复核适配器（仅调用 `RailwayQueryService.check_availability(..., source=ONLINE_JISU)` 只读查询，不改在线/本地库存） |
| `backend/app/ticketing/service.py` | 票务领域服务门面，重导出 prepare/confirm/order/pending 用例 |
| `backend/app/agent/ticketing_handlers.py` | 真实工具 handler：`prepare_booking`（WRITE 守卫上下文授权/版本冲突带最新/取消不保存/结合结果集快照/错误映射）、`list_orders`、`get_order_details`（只读真实数据库） |
| `backend/app/agent/tool_registry.py` | 注册上述三个真实 handler；白名单仍 22 项、无交易提交工具；`prepare_booking` 标记 `ToolMode.WRITE`（仅待确认报价写本地，由写保护拒绝分支/重试）；`estimate_fee`/`prepare_refund`/`prepare_change` 保持不可用；`ToolRegistry.online_review` 支持注入只读复核器；`AgentContext.order_references` 只读订单号映射 |
| `backend/app/agent/booking_intent.py`、`order_intent.py`、`tool_planner.py` | 确定性规划：`BOOK_TICKET` 基于绑定 `active_plan`/最新 `result_refs`/`last_canvas`（匹配 plan_id+revision、`selected_option_id` 或唯一推荐）与画布乘客/段集合派发 `prepare_booking`；乘车人支持“本人/我/自己”（`position=1` 本人）与姓名组合、`只给/给我和小王/所有人的票`等，未知/歧义不猜测不扩大到全员，未指定人仍默认全计划；行程段支持“只买去程/只买返程/买第 N 段/买某城市到某城市的票”，歧义/不存在不派发，“买往返车票”仍全段；`QUERY_ORDER` 解析订单号（已知则 `get_order_details`，否则 `list_orders(query=...)`）、状态与当前轮出发日期；`CONFIRM`/`CANCEL` 不派发模型工具 |
| `backend/app/agent/confirmation_stage.py` | 后端确认处理器（内部任务 `confirm_pending_operation`，事件/轨迹/取消/写保护复用统一路径）：纯 CONFIRM 执行确认（外部复核先于短写事务、失败/过期/失效/取消/幂等结果进入统一回答上下文）；取消发生在执行前不启动确认事务；提交后即使运行取消仍返回真实成功待办更新/订单引用并由取消收尾持久化；捕获异常记录脱敏日志并调用 `lookup_confirmation` 核实实际状态（已成功返回真实结果，未核实不伪造成功）；CANCEL/暂停置 CANCELLED；`confirmation_invalidated`（“确认，不过换成周一”）置 INVALIDATED 不执行原待办；计划修改完成后失效旧 PENDING；`allow_write_tools=false` 拒绝并返回 `WRITE_REPLAY_FORBIDDEN`；同步工作记忆待办状态与结果引用 `order` |
| `backend/app/agent/tool_stage.py`、`context_binding.py`、`ticketing_context.py`、`tool_state_records.py`、`context_stage.py`、`manager.py`、`manager_persist.py` | 标准路径接入确认阶段与订单引用作用域；上下文构造拆分到 `context_binding.py` 保持 ≤500 行；确认阶段事件/轨迹、结果上下文、状态同步（`pending_operation_update`/`order_refs`）；`pending_operation` 记录扩展覆盖/影响/有效期/版本/`segment_positions`；`result_refs` 的 `order` 引用按 `kind+id` 幂等去重；取消收尾通过独立短事务持久化已提交确认的待办状态/订单引用（即使无助手正文也不丢失）；不覆盖无关 `focus` 键 |
| `backend/app/conversation/state_models.py`、`service.py` | `PendingOperation.status` 扩展 `SUCCEEDED`/`FAILED`/`INVALIDATED`；删除会话仅清理非 SUCCEEDED 待办，成功待办由外键解除会话关联，订单/票/事件独立保留 |
| `backend/app/nlp/intent_rules.py` | 规则补充：“确认模拟购票/确认，就按这个办”等明确确认短语识别为 `CONFIRM`；订单查询语境（“确认订单状态/查看确认订单详情/确认订单”等）优先识别为 `QUERY_ORDER` 且绝不触发 CONFIRM/BOOK_TICKET/交易；否定购票表达（“先不买票/不要买票/不买票/别订票”等）识别为 CANCEL/不办理而不派发 `prepare_booking`；扩展购票表达（“按这个方案买往返车票/帮我买两个人的票/只买去程/只买返程/买第N段/所有人的票”）；已退票/已出票等订单状态查询识别为 `QUERY_ORDER` 而非退票/购票；“确认，不过换成周一”语义不变 |
| `backend/app/api/orders.py`、`router.py` | 只读 REST：`GET /api/orders`（q/status/departure_date/trip_id 过滤与 422 校验）、`GET /api/orders/{id}`、`GET /api/orders/{id}/events`；不存在 404、损坏 422、不可用 503；无任何 POST/PATCH/DELETE 写接口 |
| `backend/app/main.py`、`migrations/env.py`、`core/startup.py` | 注册票务模型；启动检查覆盖四张新表与索引 |
| 文档 | `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W10 #28 实现补充（待用户知悉）”；本文件记录验收证据 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/orders.ts` | 正式只读订单服务：严格解析订单列表/详情/票据/历史并转换 camelCase（拒绝未知/缺失/损坏字段、非法枚举/日期/负数/订单归属或票数不一致）、`fetchImpl` 可注入、保留 `ApiError`（404/422/503）、`listOrders`/`getOrderDetail`/`listOrderEvents`、`orderErrorMessage` |
| `frontend/src/studio/ordersModel.ts` | 纯逻辑（Vitest 覆盖）：全部/近期/历史筛选（按 Asia/Shanghai 当天与订单结束日期）、订单号/标题/城市/乘车人搜索、票/订单状态、席别、来源、事件标签、日期格式化 |
| `frontend/src/studio/ServerOrders.tsx`、`OrderCenter.tsx` | 正式入口订单中心复用已验收 `studio.css` 与 `.sx`/`.sxWrap`/`.sxLine`/`.sxTabs`/`.sxSearch`/`.sxSplit`/`.sxList`/`.sxDetail`/`.sxHero`/`.sxBox`/`.sxTicket` 等 DOM/class/文案/布局：真实列表、搜索、筛选、加载/错误重试/空态、详情票据（乘车人、日期、车次、站点、时间、席别、价格、来源、票状态）与真实历史；不提供假退票/改签/购买/确认写按钮，如实提示后续能力；离线仍渲染原 `Orders.tsx` 演示 |
| `frontend/src/studio/useOrderFocus.ts` | 从行程详情跳转订单中心定位订单的独立 hook |
| `frontend/src/trips/ServerTripDetail.tsx`、`ServerTrips.tsx` | 详情通过只读 `GET /api/orders?trip_id=` 展示关联订单并点击跳转订单中心定位；无订单显示“暂未关联模拟订单”；保留 #27 全部行程功能 |
| `frontend/src/main.tsx`、`AppHeader.tsx` | 仅抽取正式订单条件渲染/焦点接线到 `OrderCenter`/`useOrderFocus`，页头抽至 `AppHeader.tsx`，`main.tsx` 物理行数降至 485 行（≤490 且明显低于 500）；离线 Studio-2/3/4 与既有基准原样保留 |

## 2. 共享语义与协议补充（待用户知悉）

已在 `docs/database.md`、`docs/api.md`、`docs/tools.md` 末尾追加“W10 #28 实现补充（待用户知悉）”，要点：

1. **迁移 0007 与表约束**：四张票务表字段/唯一/CHECK/外键/索引按契约实现；`orders.trip_id` 可空 `ON DELETE SET NULL`；`pending_operations` 部分唯一索引保证每会话最多一个 PENDING；`order_events.operation_id` 唯一保证同一成功操作一条汇总事件；JSON 写入前严格 Pydantic 校验；订单状态由票据实时计算不落库。
2. **工具启用**：`prepare_booking`/`list_orders`/`get_order_details` 启用真实 handler（`prepare_booking` 为 WRITE 模式以纳入写保护，仅写待确认报价）；`estimate_fee`/`prepare_refund`/`prepare_change` 仍不可用；22 项白名单与无交易提交工具不变。
3. **确认处理器语义**：不在模型工具白名单注册确认工具；由统一标准路径内的确认处理器执行，外部复核先于短写事务；并发条件 `PENDING→CONFIRMED` 唯一赢家；本地库存条件扣减；原子写订单/票/事件/结果；终态条件更新仅一次生效不覆盖；失败回滚并另记终态；异常脱敏日志+按操作 ID 核实实际状态（不伪造成功/回滚）；操作 ID 幂等且 `order` 结果引用去重；确认提交后取消仍同步已成功状态/结果/引用，执行前取消不启动事务；在线来源仅只读复核绝不改库存；过期/条件变化/取消/带修改确认分别置 EXPIRED/INVALIDATED/CANCELLED/INVALIDATED；写保护拒绝并保留待办；事件/轨迹使用内部任务 `confirm_pending_operation`。
4. **状态同步**：`conversation_states.focus["working_memory"]["pending_operation"]` 与数据库待办同步（状态枚举新增 SUCCEEDED/FAILED/INVALIDATED，并含 `segment_positions` 摘要）；成功确认追加 `result_refs` 的 `order` 引用（重复确认幂等去重）；删除会话清理非成功待办并由外键解除成功待办关联，不影响订单/票/事件。
5. **正式前端**：`GET /api/orders` 新增只读筛选返回字段；正式订单中心与行程详情关联订单联动；正式入口不提供绕过对话的购买/确认/退改写按钮；离线演示与基准保留。
6. **指定行程段与乘客指代（#28 审查修复，待用户知悉）**：`PrepareBookingInput` 新增可选 `segment_positions`（1～4 不重复正整数且须属于当前计划行程段；缺省全段），`QuoteData`/`BookingQuote` 增设 `segment_positions` 并校验与票据段一致；报价、待确认快照、外部复核、短写事务、库存扣减、订单/票据/事件全部只作用于所选段；“只买去程/只买返程/买第N段/买某城市到某城市的票/只给我买票/给我和小王买票/所有人的票”等确定性解析，歧义/不存在/未知乘车人不猜测不派发，未指定人仍默认全计划。该扩展与解析语义**待用户知悉**。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | 迁移 0007 四表字段/约束/外键/部分唯一索引/事件唯一；upgrade/downgrade 可用；删除计划/会话保留订单/票/事件；模型注册 | `backend/tests/test_w10_ticketing_schema.py`（四表列集合、外键 ondelete、唯一/CHECK/部分唯一索引、删除计划置空 `trip_id`、删除会话解除待办关联并保留记录、降级回 0006 再升级、模型元数据/head）；更新 `test_database.py`/`test_knowledge_database.py`/`test_railway_schema.py`/`test_trips_schema.py` 的 head/表集合期望 |
| 2 | 订单状态从票据计算；prepare 校验计划授权/版本/乘车人/结果集归属与过期/未知价格/未知余量/本地库存对应/在线快照/每会话单 PENDING/新报价替换旧 PENDING/10 分钟/撤销/条件变化；不写订单票库存；指定行程段向后兼容扩展（缺省全段、所选段严格校验、报价/确认/库存/订单/票据/事件仅作用于所选段、双人/单人/换乘票数） | `backend/tests/test_w10_ticketing_domain.py`（状态 9 组、双人往返报价 4 票字段与影响、单会话单 PENDING 与旧报价 SUPERSEDED、跨会话独立、版本冲突带最新 revision、无效/重复/越界乘车人、选项缺失/过期/不可行/价格未知/余量未知/库存缺失、本地库存余量不足与价格变化、单人子集、同站换乘每人两票、在线来源无本地库存扣减与影响字段）；`backend/tests/test_w10_review_ticketing_domain.py`（`segment_positions` 校验与计划段存在性、只买去程/返程 2 票与金额/库存仅扣所选段、单人子集 1 票/缺省两票、换乘单人每区间 2 票、非法段不写待办）；`test_w10_ticketing_confirm.py`（过期/计划 revision/价格/余量变化不扣库存不建订单） |
| 3 | 确认执行：外部复核先于短写事务（含在线只读复核）、本地条件扣库存、原子写订单/票/快照/事件/结果、并发只生效一次、幂等重复确认、按 ID 核对（生产路径接入）、失败回滚另记 FAILED、终态条件更新仅一次、异常脱敏日志+核实实际状态、取消竞态与执行前取消、在线不扣本地/在线库存、过期确认、条件变化 INVALIDATED | `backend/tests/test_w10_ticketing_confirm.py`（双人 4 票一单/库存每区间扣 2/汇总事件；重复确认同结果不重复扣；`lookup_confirmation`；票面快照在原计划改名/删除与乘车人改名后不变及办理时昵称固化；单人与换乘票数/扣减；过期 EXPIRED；计划版本变化/价格变化/余量不足 INVALIDATED；注入事件写入异常回滚订单/票/库存并记 FAILED；4 线程并发确认仅一次新建其余返回同一结果；在线报价无复核器→INVALIDATED、复核回调断言连接池 checkedout=0 且订单为 0 待办仍 PENDING、通过后成功且本地库存不变、复核失败 INVALIDATED 不新增订单）；`backend/tests/test_w10_review_ticketing_domain.py`（4 线程 `_mark_terminal` 仅一赢家且不覆盖既有终态；异常脱敏日志无异常消息/栈、未提交失败置 FAILED 不宣称已回滚、提交后抛异常核实返回真实成功）；`backend/tests/test_w10_review_ticketing_flow.py`（确认处理器异常脱敏日志+不伪造成功；提交后置取消位运行 `run.cancelled` 仍持久化 SUCCEEDED 待办/订单结果/唯一 `order` 引用，重复确认引用不膨胀；执行前取消不启动确认事务） |
| 4 | 4 张票/单区间/换乘每区间票/原计划或昵称变化不改票面/删除计划保留订单；订单列表/搜索/详情/历史 REST 与工具；拒绝写接口 | 上述 domain/confirm 测试；`backend/tests/test_w10_ticketing_tools.py`（22 白名单、三工具可用/三工具仍不可用/无交易提交工具、prepare handler 参数/越权/版本冲突/无效乘客/缺失结果集/取消不落库/缺失计划 NO_RESULT/成功报价写 PENDING 不写订单、list_orders 空态/状态/日期/查询/乘客/城市/订单号、get_order_details 详情与 NO_RESULT/非法参数）；`backend/tests/test_w10_ticketing_api.py`（GET /api/orders 过滤 q/status/departure_date/trip_id 与 422、详情票据/历史字段、/events、404/422、POST/PATCH/DELETE 等写请求均 ≥400 且行数/库存不变、乘车人改名/复制计划/删除计划后票面不变与 trip_id 置空、会话删除保留订单票事件并清理未提交待办/解除成功待办关联、票据状态变化计算 REFUNDED/PARTIALLY_REFUNDED 过滤、计划删除后确认 INVALIDATED） |
| 5 | 对话确定性规划（`BOOK_TICKET` 绑定当前画布/结果集派发；乘车人本人/姓名/全员解析与歧义不派发；行程段“只买去程/返程/第N段/城市到城市”解析与歧义不派发；`QUERY_ORDER` 列表/按订单号详情/按已退票状态筛选且订单查询不误确认；否定购票取消不派发；`CONFIRM`/`CANCEL` 走确认处理器；取消竞态同步；图保护）；两轮确认结果进入回答上下文；状态同步；取消/暂停/带修改确认/模糊文本/写保护旧分支/重复确认 | `backend/tests/test_w10_ticketing_flow.py` 与 `backend/tests/test_w10_review_ticketing_flow.py`（规划→“按这个方案买往返车票” prepare 事件/上下文含报价影响/待办与 DB 一致/无订单无扣库存→“确认模拟购票”确认事件/订单四票/库存扣减/工作记忆 SUCCEEDED+confirmed 与 `result_refs` order→重复确认幂等且 order 引用唯一→“查看我的订单” list_orders→“查看订单号 … 详情” get_order_details→“查看已退票的订单”按状态筛选返回 NO_RESULT→“确认订单状态/查看确认订单详情”仅 `list_orders` 不触发确认待办仍 PENDING→“先不买票/不要买票/不买票/别订票”不派发 prepare 且有待办时置 CANCELLED→“只给我买票”仅本人 2 票/“给我和小王买票”2 人 4 票/“所有人的票”2 人/“给小赵买票/给小王和小李买”不派发→“只买去程的票”2 票且确认后订单 2 票/金额一致/仅扣去程库存，“只买返程/第2段/上海到武汉/武汉到上海”段位正确，“只买中间那段/北京到广州”不派发→取消竞态仍同步成功待办/订单引用→新报价取消/等等/知识文本/带修改确认/写保护/过期等原断言保留）；`backend/tests/test_w10_review_intents.py`（订单查询优先于 CONFIRM、否定购票、原有确认语义保留、乘车人/段落解析单元覆盖）；`test_tool_registry_graph.py`/`test_runs_tools.py`/`test_w09_t25_knowledge_linkage.py`/`test_knowledge_qa_api.py` 更新过时不可用断言为已交付/仍拒绝越权或不可用退改工具，保留 22 项、无交易工具与严格 `extra=forbid` 断言 |
| 6 | 前端订单服务严格解析/筛选/视图纯逻辑；正式订单中心真实只读 REST（列表/搜索/全部近期历史/详情/票面/来源/状态/历史/加载错误空态/无假写按钮）；行程详情关联订单跳转；离线保留；`main.tsx` ≤490；普通对话两轮确认/重复确认/SSE/库存/快照/过期与条件变化/写保护/指定段 E2E | `frontend/src/services/orders.test.ts`（严格解析与拒绝未知/缺失/损坏/归属不一致、fetchImpl 注入与查询参数、404/422/503 错误转换）；`frontend/src/studio/ordersModel.test.ts`（搜索/筛选/Asia/Shanghai 当天/各类标签）；`frontend/tests/w10_orders.py`（真实后端+本地模拟车次+mock OpenAI：自然语言规划双人往返→报价待确认且消息无业务按钮→确认后一单四票/库存每区间扣 2/SSE 任务与唯一终态/状态同步→重复确认幂等不新增/不重复扣→订单中心列表搜索筛选详情票面来源状态真实历史且无退票改签按钮→行程详情关联订单点击跳转定位→计划改名/改期/删除与乘车人改名后票面快照不变且删除计划保留订单→受控 DB 过期与计划变更确认 QUOTE_EXPIRED/PLAN_CHANGED 需重报→旧分支 EDIT 重放确认被写保护拒绝不执行不消耗待办→只买去程指定段报价 2 票/确认订单 2 票金额一致/仅去程库存扣 2 且返程不变）；`frontend/tests/ticketing_mock.py` 从真实工具上下文组织报价/确认/查询答复（仅测试 mock）；离线 `studio.py`/`trips.py`/`planner.py`/`preview.py` 及正式 `w10_trips.py`/`w08_plan_canvas.py` 通过且基准未改 |
| 7 | 文档补充实现范围/协议待用户知悉/验收证据/真实命令结果/失败修复/未测项 | 本文件 + `docs/api.md`/`docs/tools.md`/`docs/database.md` 末尾 W10 #28 补充 |

## 4. 真实检查命令与结果

> 下表为 #28 初次交付时的历史记录；W10 代码审查修复后的最终复跑结果见第 9 节（以第 9 节为准）。

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 223 source files` |
| `backend` | `python -m pytest -q tests/test_w10_ticketing_schema.py` | `4 passed`（实测迁移 upgrade/downgrade 往返） |
| `backend` | `python -m pytest -q tests/test_w10_ticketing_schema.py tests/test_w10_ticketing_domain.py tests/test_w10_ticketing_confirm.py tests/test_w10_ticketing_tools.py tests/test_w10_ticketing_api.py tests/test_w10_ticketing_flow.py` | `30 passed in 23.30s`（拆分票务模块并补齐替换关系/再次报价/暂停状态断言后复跑） |
| `backend` | `python -m pytest -q`（全量） | `654 passed in 425.83s (0:07:05)`（退出码 0；含本票新增/更新用例与既有 W01～W10 回归） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 19 passed (19)`、`Tests 93 passed (93)`（含新增 `orders.test.ts` 2 项、`ordersModel.test.ts` 2 项与既有 89 项） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 约 7,496.48 kB） |
| 仓库根 | `python frontend/tests/studio.py` | `studio OK` |
| 仓库根 | `python frontend/tests/trips.py` | `Trips OK` |
| 仓库根 | `python frontend/tests/planner.py` | `OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan` |
| 仓库根 | `python frontend/tests/preview.py` | `OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | `python frontend/tests/w10_trips.py` | 通过（完整 OK 输出见原 #27 记录；本次更新 #27 行程详情仍显示“暂未关联模拟订单”并验证关联订单无数据路径） |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 通过（`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery`） |
| 仓库根 | `python frontend/tests/w10_orders.py` | 通过（`OK: formal orders real backend dialogue quote/confirm SSE, one order four tickets, inventory deduction, idempotent confirm, order center list/search/filter/detail/tickets/history, trip detail order link jump, snapshot immutable after plan rename/reschedule/delete and passenger rename, expiry/condition invalidation re-quote, write-guard branch replay blocked`） |
| 仓库根 | `python frontend/tests/w09_compare.py` | 通过（`OK: formal compare real backend, 64% width, expand/restore draft, score, text compare/recommend, combo/lock/fuzzy clarify, PATCH adopt single/combo, follow-up modify, 1/2 option layouts, unknown-stock disabled, old reference reject, failure disabled + retry recovery`） |
| 仓库根 | 文件行数检查（`backend/app`、`backend/tests`、`backend/migrations`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`） | 全部 `.py/.ts/.tsx` ≤500 行（复核修复后 `frontend/src/main.tsx` 485；`backend/app/ticketing/booking_confirm.py` 499、`backend/app/nlp/rules.py` 499、`frontend/tests/w10_trips.py` 500；其余新增/拆分模块更小） |

### 测试受控方式说明

- 后端 pytest 全部使用临时 SQLite、真实 SQLAlchemy 事务/约束、本地模拟铁路种子与注入时钟；在线确认路径通过注入受控只读复核器验证先于短写事务（连接池 checkedout=0）且不扣任何库存；默认不访问网络。受控模型（`ControlledModel`）不消耗 DeepSeek 额度。
- 正式 E2E `w10_orders.py` 使用 `streaming_mock._mock_openai` 本地 OpenAI 兼容 mock 与真实后端进程（临时 SQLite，按真实当前日期动态预置本地模拟车次）；`ticketing_mock.py` 从真实工具上下文中提取报价/确认/订单事实组织中文答复（仅模拟模型行为，不伪造工具数据）；库存扣减通过只读 SQLite 查询核验；过期路径将测试临时数据库中的待办有效期置为过去以验证真实后端 `EXPIRED` 分支；条件变化通过真实 `PATCH /api/trips/{id}` 修改 revision 验证。
- 离线视觉回归未更新任何基准文件；离线 `Orders.tsx`/Studio 文件保持原行为。

## 5. 失败原因与修复记录

- **迁移/模型测试首轮**：`tickets.replaces_ticket_id` 唯一约束测试最初只插入一条替换票，未构造重复替换冲突；改为插入两条引用同一旧票的替换票后验证唯一约束，未放宽断言。`pending_operations.result` 可空 JSON 初次写入 SQLite 存成 JSON `null` 字符串，模型改为 `JSON(none_as_null=True)` 以写 SQL `NULL`。
- **领域测试夹具**：直接调用 `prepare_booking` 时使用了未持久化会话 ID 触发外键失败，测试支撑改为先创建真实会话；本地数据源测试最初取 `feasible[0]` 而非推荐方案选项，修正为按 `option_id` 定位评估；未知价格/余量修改变体改为对目标选项每条区间统一复制，保留真实规划结构。
- **工具测试**：`_context` 辅助使用 `planning_sets or (env.result_set,)` 导致显式传空元组被默认覆盖，改为 `None` 判定以真实验证缺失结果集拒绝。
- **模块拆分与静态检查**：票务实现初稿集中在一个文件超出 500 行上限，拆分为 `common.py`/`booking_prepare.py`/`booking_review.py`/`booking_confirm.py` 并重导出；`tool_stage.py` 因接入确认阶段增至 530 行，将 `build_agent_context` 拆分至 `context_binding.py` 并保持 `tool_stage` 导出兼容，最终全部文件 ≤500 行。ruff 修正导入排序/未使用导入与长行，mypy 修正 `rowcount` 结果类型与状态字面量收窄；未引入 `# type: ignore` 掩盖真实错误。
- **NLP 规则**：“确认模拟购票”最初被 `BOOK_TICKET` 关键词抢先识别，新增确认购票短语优先识别为 `CONFIRM`；“查看已出票的订单/查已退票的订单”最初误触发 `BOOK_TICKET`/`REFUND_TICKET`，补充订单查询上下文抑制交易意图并识别为 `QUERY_ORDER`；保留既有退票/改签/购票测试不变。确定性购票/订单规划改用当前轮 `normalized_fields` 而非上轮合并字段，避免把上一轮人数/日期/订单号带入新轮。
- **E2E**：`w10_orders.py` 首轮消息选择器误用 `.thread .assistant`，按既有 `Chat.tsx` 实际 DOM 改为 `.thread .reply` 后通过；测试 mock 票务答复从 `streaming_mock.py` 抽到 `ticketing_mock.py`，使 `streaming_mock.py` 保持 403 行（≤500）。
- **全量 pytest**：最终 `python -m pytest -q` 为 `654 passed in 425.83s (0:07:05)`（退出码 0）。期间一次后台全量运行被主动终止以便在补齐替换关系校验与暂停/状态查询断言后重新运行最终全量，未把中间结果作为最终证据。`test_w10_ticketing_flow.py` 新增“查看已退票的订单”断言最初误期望模型系统上下文包含自然语言回复文本，实际后端受控模型只接收工具事实上下文；改为断言工具上下文中 `list_orders` 返回 `NO_RESULT`（证明状态过滤生效），未放宽产品断言。

## 6. 未测项与风险

- **真实外部服务**：未调用真实 DeepSeek 或在线极速数据 API；在线来源确认执行使用注入的受控只读复核器与默认只读适配器单元覆盖，未在 E2E 中构造真实在线列车；真实在线复核的网络延迟/限流对确认耗时的影响未实测（复核不持有写事务，默认受既有时限与脱敏错误约束）。
- **多进程并发**：单机单用户范围；并发确认使用同进程多线程 + 独立 SQLite 事务验证唯一赢家；未做多进程 SQLite 高并发压测。SQLite 写入冲突超时在业务失败分支按回滚/另记终态处理，不重复生效。
- **退票/改签/费用**：本票未交付 `estimate_fee`/`prepare_refund`/`prepare_change` 及票状态变更流程；订单状态计算函数与票据表 `replaces_ticket_id` 数据库约束已按契约落地并测试，但本票不写入替换票（`replaces_ticket_id` 恒为 `NULL`，无替换关系业务校验入口），退票/改签业务入口留待后续票；正式订单中心不显示假写按钮。
- **E2E 历史筛选数据**：`w10_orders.py` 使用未来出发的真实订单验证“近期/全部/历史（空态）”与搜索筛选，未在 E2E 构造过去日期的历史订单；历史/状态过滤与订单状态计算由后端 `test_w10_ticketing_api.py` 与前端 `ordersModel.test.ts` 覆盖。
- **视觉基准**：未新增正式订单中心截图基准；复用已验收 `studio.css` 与离线基准保持不变，离线视觉回归 `studio.py/trips.py/planner.py/preview.py` 通过。其他未涉及的 E2E 脚本（语音、知识问答、对比页等）未在本票重跑；未修改 `scripts/check.ps1`。
- **多轮回退/旧 PENDING 清理**：`pending_operations` 保留历史操作供幂等核对，长期运行表体积会增长；未实现归档策略（不在本票范围）。

## 7. 待用户确认项（新增协议/实现补充）

1. 迁移 0007 四张票务表结构、`orders.trip_id ON DELETE SET NULL`、`tickets.replaces_ticket_id` 唯一、`pending_operations` 部分唯一索引、`order_events.operation_id` 唯一及状态枚举（含 `CONFIRMED`/`SUCCEEDED`/`FAILED`/`INVALIDATED`）。
2. 启用 `prepare_booking`（`ToolMode.WRITE`，仅待确认报价）、`list_orders`、`get_order_details`；`estimate_fee`/`prepare_refund`/`prepare_change` 继续不可用；白名单保持 22 项且无交易提交工具。
3. 确认处理器作为统一路径内部任务 `confirm_pending_operation` 的语义：外部复核先于短写事务、条件 `PENDING→CONFIRMED`、本地库存条件扣减、在线只读复核、操作 ID 幂等、过期/条件变化/取消/带修改确认处理与写保护拒绝。
4. `QuoteData`/`OrderSummary`/`OrderTicketSnapshot`/`GetOrderDetailsData` 的兼容扩展字段与 `ListOrdersInput.query`；`GET /api/orders` 的 `q/status/departure_date/trip_id` 只读筛选与响应字段；禁止写接口。
5. `conversation_states.focus["working_memory"]["pending_operation"]` 状态同步与 `result_refs` 追加 `order` 引用；删除会话清理非成功待办并解除成功待办会话关联。
6. 正式订单中心真实数据接入与行程详情关联订单跳转；正式入口不提供绕过对话的购买/确认/退改按钮，离线演示与基准保持不变。
7. 规则补充：“确认模拟购票”等明确确认购票短语与“按这个方案买往返车票/帮我买两个人的票/只买去程/只买返程/买第N段/所有人的票”等购票表达；订单查询语境（“确认订单状态/查看确认订单详情/确认订单”）识别为 `QUERY_ORDER` 并优先于 CONFIRM/退票/出票关键词；否定购票表达识别为取消/不办理（不派发 `prepare_booking`）；乘车人本人/姓名/全员指代解析规则；`segment_positions` 可选协议扩展。以上新增规则/协议**待用户知悉**。

## 8. 初次交付复跑结果（历史记录；审查修复后最终结果见第 9 节）

- 后端：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 223 source files`；本票定向 pytest（schema/domain/confirm/tools/api/flow 六文件）→ `30 passed in 23.30s`；全量 `python -m pytest -q` → `654 passed in 425.83s (0:07:05)`。
- 前端：`npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 19 passed (19)`、`Tests 93 passed (93)`；`npm run build` 通过（`dist/index.html` 约 7,496.48 kB）。
- 仓库根 Playwright（构建后）：`python frontend/tests/w10_orders.py` 通过（完整 OK 输出见第 4 节）；`python frontend/tests/w10_trips.py` 通过；`python frontend/tests/w08_plan_canvas.py` 通过；`python frontend/tests/w09_compare.py` 通过；离线 `studio.py` → `studio OK`；`trips.py` → `Trips OK`；`planner.py` 通过；`preview.py` 通过；全部既有基准未改动。
- 文件行数（`backend/app`、`backend/tests`、`backend/migrations`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`）：全部 `.py/.ts/.tsx` ≤500 行（复核修复后 `frontend/src/main.tsx` 485，`backend/app/ticketing/booking_confirm.py` 499，`frontend/tests/w10_trips.py` 500，其余新增/拆分文件更小）。
- 未 push、未合并 main、未修改或关闭 GitHub issue；提交 SHA 由交接报告给出。

## 9. W10 代码审查修复补验结果（#28 范围，最终结果以此为准）

- **写事务边界**：票务/行程写路径与在线经停、规划网络查询分离（详见 `w10-t26-trips.md` 第 9 节与 `test_w10_review_trips.py`）；确认外部复核与在线只读复核继续在短写事务外完成；确认处理器异常核实与取消收尾写入均走独立短事务。
- **异常/终态/取消竞态**：`_mark_terminal` 与 `mark_pending_terminal` 改为条件更新仅一次生效；确认及确认阶段异常捕获仅记录脱敏日志（异常类型+操作 ID，无消息/栈），先按操作 ID 核实实际状态（`lookup_confirmation` 已接入生产路径），不无根据宣称已回滚；运行在确认事务提交后被取消（`run.cancelled`）仍持久化 `SUCCEEDED` 待办、订单结果与唯一 `order` 引用，重复确认引用按 `kind+id` 去重；执行前取消不启动确认事务。
- **死代码/去重**：删除无生产调用的 `validate_replacement_ticket`、`local_order_date` 及对应过时测试/文档描述；`booking_prepare.py` 去掉重复 `_leg_key/_unique_legs`；`ticketing_handlers.py` 清理函数内重复导入；画布构建共享至 `trips/canvas_view.py`；`ticketing/orders.py` 只保留实际读取接口。`lookup_confirmation` 保留并作为确认处理器异常核实入口。
- **指定行程段与乘客/意图修复（待用户知悉）**：`PrepareBookingInput.segment_positions` 可选严格字段（1～4 不重复且属于计划段，缺省全段），`QuoteData`/`BookingQuote` 增设并校验 `segment_positions`；报价、待确认快照、外部复核、短写事务、库存扣减、订单/票据/事件只作用于所选段；确定性解析支持只买去程/返程、第 N 段、城市到城市、本人/我/自己、姓名组合与所有人的票，歧义/不存在/未知乘客不派发，未指定人仍默认全计划；“确认订单状态/查看确认订单详情/确认订单”识别为 `QUERY_ORDER` 不触发确认；否定购票表达识别为取消/不办理且不派发 `prepare_booking`；原有确认/修改确认语义保持。相关协议与行为已在 `docs/api.md`/`docs/tools.md`/`docs/database.md` 标注**待用户知悉**。
- **文档一致性**：`docs/w10-t26-trips.md` 已说明 #27 交付时 head=0006、W10 集成后 #28 迁移 0007 为当前 head；删除已移除替换校验/未用辅助的虚假描述；标题上限与前端分类/保存语义与代码一致。
- **真实命令结果**：后端 `python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 224 source files`；定向 `python -m pytest -q tests/test_w10_review_intents.py tests/test_w10_review_ticketing_domain.py tests/test_w10_review_ticketing_flow.py tests/test_w10_review_trips.py tests/test_w10_ticketing_schema.py` → `38 passed in 26.95s`（迁移 upgrade/downgrade 往返 4 项通过）；全量 `python -m pytest -q` → `687 passed in 393.39s (0:06:33)`（退出码 0；首轮全量暴露 W06 取消轮次误持久化展示集合，已将取消收尾限制为仅同步已提交确认的待办更新/订单引用并复跑通过）。前端 `npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 19 passed (19)`、`Tests 94 passed (94)`；`npm run build` 通过。Playwright：`w10_orders.py` 通过（含只买去程 2 票/金额一致/仅去程库存扣减、返程不变）、`w10_trips.py` 通过、`w08_plan_canvas.py` 通过、`w09_compare.py` 通过、`studio.py` → `studio OK`、`trips.py` → `Trips OK`（一次 Edge 栅格差异复跑通过）、`planner.py` 通过、`preview.py` 通过；无基准修改。
- **行数与未测项**：全部相关文件物理行数 ≤500（`booking_confirm.py` 499、`rules.py` 499、`main.tsx` 485、`w10_trips.py` 500）；未触网、未调用真实 DeepSeek/在线 API；未做多进程并发压测/真实在线列车 E2E；未 push、未修改或关闭 GitHub issue，未合并 main。
