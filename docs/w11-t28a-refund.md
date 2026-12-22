# W11 票 #29（[T28a] 按乘车人和区间模拟退票）验证记录

本文件记录 `#29` 的实现范围、共享语义与协议补充（待用户知悉）、逐条验收对应自动化证据、真实运行命令与结果、失败与修复、未测项与待用户确认项。仅实现 `#29` 按乘车人和区间模拟退票（只读试算 `estimate_fee`、退票报价准备 `prepare_refund`、统一确认处理器退票执行、正式订单中心退票入口与只读试算 REST）；未实现改签（`prepare_change` 仍不可用，未触碰 #32 实验室实现），未新增迁移 0008，未 push、未合并 main、未修改或关闭 GitHub issue。

- 分支：`codex/w11-t28a`（独立工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w11-t28a`）
- 起点：集成分支 `codex/railmind-integration` 提交 `9a47c9b0572bff90a9f47b59de54fb96a8cc5685`（`9a47c9b 合并 W10 代码审查修复`）
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：**无新增迁移**，head 继续 `0007_orders_ticketing`；复用 `orders`/`tickets`/`pending_operations`/`order_events` 既有字段与 CHECK（`pending_operations.type` 已允许 `REFUND`、`order_events.event_type` 已允许 `REFUND_SUCCEEDED`、`tickets.status` 已允许 `REFUNDED`）
- 默认测试不触网、不调用真实 DeepSeek/在线铁路 API、不消耗外部额度；使用临时 SQLite、注入时钟、受控 mock OpenAI、固定已核验知识快照与本地模拟车次

## 1. 实现范围与模块

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/app/ticketing/refund_rules.py` | 已核验结构化退票费规则：`RefundFeeRule`/`RefundFeeTier`/`RefundFeeAssessment`；规则来源绑定《售票窗口退票》（`https://kyfw.12306.cn/otn/gonggao/windowRefund.html`）版本 `2026-12-20` 第 5 片段/问答 5 的章节定位与内容 SHA-256；运行时核对 `knowledge_documents` 启用/已核验/生效/失效状态与片段哈希，任一不满足返回 `REFUND_RULE_UNAVAILABLE` 不报确定金额；实现开车前 8 天（含）以上免费、48 小时以上 5%、24 小时以上不足 48 小时 10%、不足 24 小时 20%，5 角尾数取整（<2.5 角舍去、2.5 含至 <7.5 角计 5 角、≥7.5 角进 1 元）与收费档最低 2 元；发站开车后 `AFTER_DEPARTURE`、改签后票条件不完整 `CONDITIONS_INCOMPLETE` 均不返回确定金额；**不使用原型 5% 演示假设** |
| `backend/app/ticketing/refund_schemas.py` | 严格 Pydantic 契约（`extra="forbid"`）：`FeeItem`（兼容旧字段并扩展退票金额/票面/段/区间/原因）、`InventoryRestoration`、`RefundSegmentImpact`、`RefundImpact`、`EstimateFeeInput/Data/Output`、`PrepareRefundInput`、`RefundQuotePassenger`/`RefundQuoteTicket`/`RefundQuote`（校验逐票手续费+应退=票面、合计、票集与分段落一致） |
| `backend/app/ticketing/refund_support.py` | 退票共用：`resolve_refund_targets` 逐票校验非空/去重/存在/同订单/金额与乘车人快照一致；`build_segments` 按段列出全部区间、票、手续费、退款金额与影响摘要；`local_restoration_entries` 仅对本地模拟来源按 `(service_id, seat_type)` 校验库存存在与容量余量，在线来源跳过（不写库存）；影响构建（订单状态前后、本地库存返还、在线仅快照、不真实退款） |
| `backend/app/ticketing/refund_evaluation.py` | 只读退票费用评估与报价组装：`estimate_refund` 输出逐票明细/未知原因/分段影响/总费用与应退（任一未知则总额 `null`），不写任何业务数据；`build_refund_quote` 对准备退票二次逐票校验状态、规则可用与费用确定、构建 `RefundQuote` 与订单对象 |
| `backend/app/ticketing/fee_estimate.py` | `estimate_fee` 领域用例：`action="REFUND"` 只读试算；`action="CHANGE"` 返回 `TOOL_NOT_AVAILABLE` 且不报确定金额、不查询/不写数据 |
| `backend/app/ticketing/refund_prepare.py` | `prepare_refund` 领域用例：调用 `build_refund_quote` 后同一事务将同会话旧 `PENDING` 置 `INVALIDATED`（`SUPERSEDED`）并写入 `type="REFUND"`、`status="PENDING"`、`targets` 票 ID、严格 `RefundQuote` JSON、固定 `expected_revision=1`、注入时钟 10 分钟有效的待办；返回扩展 `QuoteData`（`quote_type="REFUND"`、`fee_fen` 手续费合计、`total_amount_fen` 应退合计、`order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`refund_items`/`refund_segments`/`refund_impact`）；不写订单/票据/事件/库存 |
| `backend/app/ticketing/refund_confirm.py` | `confirm_refund`：先短读外部复核（订单存在、目标票同单且存在、票态均 `ISSUED`、票面/价格/乘车人/段/区间/车次/站点/时间/席别/来源与报价一致、规则版本仍核验且相同、按当前时钟重算手续费/应退与报价一致、本地库存可条件返还，在线来源仅票据快照）；短写事务条件 `PENDING→CONFIRMED`（唯一赢家）→逐票 `WHERE status='ISSUED'` 更新 `REFUNDED`→按 `(service_id, seat_type)` 汇总条件返还 `simulated_inventory`（`remaining IS NOT NULL AND remaining + restore_count <= capacity`）→写入恰好一条 `REFUND_SUCCEEDED` 汇总事件（`amount_fen` 为应退合计）→更新 `pending_operations.result`（`fee_fen`/`rule_version`/`total_amount_fen`/`ticket_count`/`message`）与 `SUCCEEDED` 并一次提交；失败整体回滚并条件记 `FAILED`（不覆盖既有终态），异常仅记脱敏日志（异常类型+操作 ID）并先按操作 ID 核实实际状态（提交后异常返回真实成功）；并发同操作幂等、不同待办抢同一票仅一赢家其余 `INVALIDATED`、过期/取消/带修改/改价/跨档/规则变化/结算终态语义完整 |
| `backend/app/ticketing/schemas.py` | `QuoteData` 向后兼容新增 `order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`refund_items`/`refund_segments`/`refund_impact`；`PrepareRefundOutput`；`PendingResult` 新增可选 `fee_fen`/`rule_version` |
| `backend/app/ticketing/orders.py` | 订单历史在同一时间戳下按 `created_at`、事件类型优先级（`BOOKING_ISSUED` 先于 `REFUND_SUCCEEDED` 先于 `CHANGE_SUCCEEDED`）与 ID 稳定排序，保证刷新后票态/退票历史顺序一致；订单状态仍从票据实时计算 |
| `backend/app/ticketing/service.py` | 门面重导出 `estimate_fee`/`prepare_refund`/`confirm_refund` |
| `backend/app/agent/tool_registry.py`、`tool_schemas.py` | 注册 `estimate_fee`（READ）与 `prepare_refund`（WRITE，仅待确认报价待办）真实 handler；`prepare_change` 仍不可用；白名单仍 22 项且无任何提交交易工具；`AgentContext` 新增只读 `ticket_scope` |
| `backend/app/agent/ticketing_handlers.py` | `estimate_fee`/`prepare_refund` 真实 handler：严格参数、绑定订单权限（不存在 `NO_RESULT`、越权 `CONFLICT/UNAUTHORIZED_OBJECT`）、取消标记 `TOOL_CANCELLED` 且不写、错误码映射（`TICKET_NOT_IN_ORDER`/`TICKET_NOT_REFUNDABLE`/`REFUND_RULE_UNAVAILABLE`/`TOOL_NOT_AVAILABLE`/`ORDER_INVALID`/`DATA_SOURCE_UNAVAILABLE` 等）、数据库异常不伪造成功 |
| `backend/app/agent/ticketing_context.py`、`context_binding.py`、`tool_stage.py` | 只读加载票据范围 `TicketScopeItem` 与 `allowed_ticket_ids`（仅快照摘要，供确定性规划与图校验绑定订单/票号归属）；不改变既有权限/范围语义 |
| `backend/app/agent/refund_intent.py` | 确定性退票规划：`estimate_fee`（仅 `fee_action=REFUND`，只询价不建待办）/`prepare_refund`；按订单号/显式票号/乘车人姓名与“本人/我/自己/我的/所有人/全员”/去程返程、第 N 段、城市到城市选票；同站换乘按乘车人+段包含全部区间票；歧义订单（多订单且会话结果引用不能唯一指向）、未知乘车人、跨单票号、不存在/歧义段位不派发；`CHANGE` 不估计 |
| `backend/app/agent/tool_planner.py` | 在既有优先级链中接入退票试算/退票准备任务（`ESTIMATE_FEE` → `estimate_fee`，`REFUND_TICKET` → `prepare_refund`），保持单一路径与只读/写工具语义 |
| `backend/app/agent/confirmation_stage.py` | 确认处理器兼容 `BOOKING`/`REFUND`：按待办类型分派 `confirm_booking`/`confirm_refund`；内部任务仍 `confirm_pending_operation`，显示文案退票 `确认模拟退票`（购票保持 `确认模拟购票`）；`pending_view` 按类型输出 `operation_type` 与退票报价摘要（`order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`impact_summary`/`sources`/`segment_positions`）；取消/暂停/带修改确认/回答上下文/异常说明按类型区分；写保护/取消竞态/异常核实/提交后取消同步保持一致；`invalidate_after_plan_change` 只失效 `BOOKING` 待办，不失效退票待办；成功后追加去重 `order` 引用 |
| `backend/app/agent/tool_state_records.py` | `pending_operation` 同步退票 `operation_type="REFUND"`、报价摘要扩展（`order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`）与固定 `expected_revision=1` |
| `backend/app/api/orders.py` | 新增只读 `POST /api/orders/{order_id}/refund-estimate`（严格请求 `ticket_ids` 1～50 去重；返回 `EstimateFeeData`；404 `ORDER_NOT_FOUND`、422、409、503 错误体；不写待办/订单/票/库存/事件）；仍无任何写交易接口 |
| `backend/app/nlp/intent_rules.py` | 扩展退票表达（如“退小王的返程票”）；新增“确认退票/确认模拟退票”明确确认短语识别为 `CONFIRM`（“确认退票，不过换成周一”置修改确认失效）；否定退票表达（“先不退票/不要退票/不退了”）识别为 `CANCEL`；保持“只退…要多少钱”为 `ESTIMATE_FEE` 且不派发退票准备；保持“查看已退票的订单/确认订单状态”为 `QUERY_ORDER` 不触发确认/退票 |
| 测试更新 | `test_w10_ticketing_tools.py`、`test_tool_registry_graph.py`、`test_w09_t25_knowledge_linkage.py`、`test_knowledge_qa_api.py` 更新过时“退票工具不可用”断言为已交付/仍需拒绝越权或不可用退改工具，保留 22 项白名单、无交易提交工具与严格 `extra=forbid` 断言 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/refundProtocol.ts` | 严格解析退票试算响应（明细/分段/影响/库存返还/未知金额）与会话待确认退票报价摘要（拒绝未知/缺失/损坏字段，校验枚举/数量/布尔/可选兼容字段 `plan_id`/`revision`/`option_id`）；导出 camelCase 类型与 `REFUND_CONFIRM_TEXT="确认退票"` |
| `frontend/src/services/refunds.ts` | 正式退票服务：`estimateRefund`（只读 `POST /api/orders/{id}/refund-estimate`、可注入 `fetchImpl`、保留 `ApiError`）；`submitRefundRequest`（`POST /api/conversations` 新建独立退票会话 → 标准 `POST /messages` 提交 `申请退票 订单号 <订单号> 车票 <票号...>` → 轮询 `GET /runs/{id}` 至终态 → 读取会话待办并校验目标票集与所选完全相同才返回）；`confirmRefund` 仅接受精确文字“确认退票”后才经同一会话消息标准路径提交；`cancelRefund` 发送“取消”；等待运行函数支持注入等待；无任何直接订单写接口调用 |
| `frontend/src/studio/refundModel.ts` | 纯逻辑（Vitest 覆盖）：仅可选 `ISSUED` 票、按乘车人+行程段分组（含换乘多区间）、逐票/整段切换、确认门控（精确“确认退票”且待办 `PENDING` 且非忙碌）、未知费率不可提交与“待核实”金额文案、待办状态文案、同批目标票比较、成功判定 |
| `frontend/src/studio/ServerOrderRefund.tsx` | 正式订单中心退票入口（复用 `.sxBox`/`.sxLine`/`.sxQuote`/`.sxTicket` 既有样式与 DOM 结构）：逐票复选框与“选择本段/取消本段”、只读试算展示逐票手续费/应退、分段落摘要、规则版本/来源、影响与未知金额提示、不能确定金额时禁用提交；提交退票申请后展示待确认报价与确认方式，要求输入精确“确认退票”才启用发送确认，支持取消待确认；加载/忙碌/错误/禁用/空态与 `aria-live` 反馈；成功后回调刷新订单列表与详情 |
| `frontend/src/studio/ServerOrders.tsx` | 接入 `ServerOrderRefund`；仅在无详情时显示 loading 占位，同一订单办理后刷新详情时保留详情与退票反馈；不绕过对话/确认处理器；离线 `Orders.tsx` 未改动 |
| `frontend/src/studio/studio.css` | 仅在末尾新增 `.sxRefundGroup`/`.sxRefundActions`/`.sxQuote[aria-label] small` 等 ServerOrders 专用样式，不修改既有 `.sx*` 规则；离线 `Studio-2/3/4.html` 与基准不变；`main.tsx` 行数未增加（仍 485 行，≤490） |
| E2E 辅助 | `frontend/tests/ticketing_mock.py` 为本地 mock 增加 `estimate_fee`/`prepare_refund`/退票确认中文答复组织（仅测试 mock，不伪造工具数据）；`frontend/tests/w10_orders.py` 更新为已交付退票入口断言（保留改签不可用与离线基准断言）；新增 `frontend/tests/w11_refund.py`（真实后端 + 已导入固定已核验知识 + 本地模拟车次 + 本地 mock OpenAI，不触网） |

## 2. 共享语义与协议补充（待用户知悉）

已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W11 #29 实现补充（待用户知悉）”，要点：

1. **无迁移 0008**：复用迁移 0007 的既有表与 CHECK（`pending_operations.type="REFUND"`、`tickets.status="REFUNDED"`、`order_events.event_type="REFUND_SUCCEEDED"` 均已被既有约束允许）；新增 `wallet`/规则表或扩展枚举均未做。
2. **已核验结构化费率绑定**：使用来源版本 `12306-window-refund@2026-12-20#qa-5`（《售票窗口退票》版本 `2026-12-20` 问答 5 片段内容哈希），实现官方档位/尾数取整/最低 2 元；无数据/未核验/内容变化/条件不完整/发站开车后/改签后票条件不完整/票据非 ISSUED 时一律不报确定金额；不固化原型 5% 假设。规则模型与知识片段绑定**待用户知悉/确认**。
3. **工具启用与写保护**：`estimate_fee`（READ）与 `prepare_refund`（WRITE，仅写待办）启用；`prepare_change` 仍不可用；白名单仍 22 项且无提交交易工具；`prepare_refund` 在分支 EDIT/REGENERATE/RETRY 与 `write_guard=true` 下被 `WRITE_REPLAY_FORBIDDEN` 拒绝且不消耗待办；`estimate_fee` 只读可用。
4. **退票报价与确认协议**：`prepare_refund` 生成 10 分钟有效、固定 `expected_revision=1` 的 `PENDING` `REFUND` 待办；`quote` 严格 `RefundQuote`；返回扩展 `QuoteData`（`fee_fen` 手续费合计、`total_amount_fen` 应退合计及 `refund_items`/`refund_segments`/`refund_impact`）；确认处理器按待办类型分派、显示文案 `确认模拟退票`、内部任务仍 `confirm_pending_operation`；短写事务条件 `PENDING→CONFIRMED`、逐票条件 `ISSUED→REFUNDED`、按 `(service_id, seat_type)` 汇总条件返还本地库存、恰好一条 `REFUND_SUCCEEDED` 汇总事件（`amount_fen` 为应退合计）、`PendingResult` 新增可选 `fee_fen`/`rule_version`、订单状态由票据实时重算；失败回滚与条件终态、幂等、过期/取消/带修改/改价/跨档/规则变化/终态票/跨单/并发唯一赢家语义；修改或删除原计划不失效退票待办、不抹去退款历史；在线来源退票不写任何库存。
5. **只读 REST**：新增 `POST /api/orders/{order_id}/refund-estimate` 只读试算端点（请求/响应与错误码见 `docs/api.md`），不提供任何直接交易写接口；订单页退票准备/确认/取消全部复用会话标准消息路径与后端确认处理器。
6. **确定性意图与选票**：“只退小王的返程要多少钱”只询价；“退小王的返程票/退本人的去程票/退所有人的返程票/按段选择”等生成退票准备；“确认退票/确认模拟退票”识别为 `CONFIRM`（带修改确认失效）；“先不退票/不要退票/不退了”识别为 `CANCEL`；显式“申请退票 订单号 <订单号> 车票 <票号...>”逐票选择；歧义/未知人不猜测不派发；订单查询语境保持不触发确认/退票。
7. **正式订单中心入口**：逐票/按乘车人区间选择（含整段选择）、先只读试算展示费用/影响/规则版本、再经独立会话生成待确认退票报价、必须输入精确“确认退票”才经会话确认处理器办理、支持取消；加载/错误/禁用/空态明确；离线 `Orders.tsx`、`Studio-2/3/4.html` 与既有截图基准不变；`main.tsx` ≤490 行。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | `estimate_fee` 退票试算只读，使用已核验结构化规则及来源版本；条件或费率不全不报确定金额，不固化原型 5% 假设 | `backend/tests/test_w11_refund_rules_domain.py`（规则来源版本 `12306-window-refund@2026-12-20#qa-5`、8 天/48h/24h/10h 档位、5 角尾数取整多组、最低 2 元、边界 8d/48h/24h、发站开车后与改签后票不报确定金额、知识缺失/停用/未核验/内容哈希篡改规则不可用、试算只读对比订单/票据/事件/待办/库存不变、非 ISSUED 返回 `TICKET_NOT_REFUNDABLE`、`CHANGE` 返回 `TOOL_NOT_AVAILABLE`、无规则时 `prepare_refund` 拒绝且不建待办）；`test_w11_refund_api.py`（REST 只读试算返回明细/分段/影响/规则版本/来源、全部校验 422/404/未知字段、无规则返回 `fee_fen=null`/`total=null` 与 `REFUND_RULE_UNAVAILABLE` 且库存不变、写接口拒绝）；`test_w11_refund_tools.py`（22 白名单、`estimate_fee` READ 只读、handler 授权/缺失订单/无效参数/`CHANGE` 不可用、无副作用）；`test_w11_refund_schema.py`（head 仍 0007、既有 CHECK 允许 `REFUND`/`REFUND_SUCCEEDED` 并拒绝未知事件类型） |
| 2 | `prepare_refund` 逐票校验去重、非空、同订单、状态和归属；按段列出所有区间、手续费、退款金额及影响 | `test_w11_refund_rules_domain.py`（`PrepareRefundInput` 空/重复校验、缺失订单、跨单票据 `TICKET_NOT_IN_ORDER`、终态票 `TICKET_NOT_REFUNDABLE`、单票/两段/双人明细与分段金额一致、`RefundQuote` 待办严格校验、旧 PENDING `SUPERSEDED`、固定 `expected_revision=1`/10 分钟有效期、库存/票态/订单/事件不写）；`test_w11_refund_tools.py`（handler 越权/取消/无效/跨单/成功 PENDING 落库不写票据库存）；`test_w11_refund_intents.py`（乘车人/段/区间/显式订单号+票号选择、换乘段两区间、跨单/未知人/歧义段不派发） |
| 3 | 只有有效文字确认才在一个事务把指定 `ISSUED` 票改为 `REFUNDED`、返还对应本地库存、写一条汇总事件、重算部分退与全退状态 | `test_w11_refund_confirm.py`（双人往返仅退小王返程一票：其余三票保持 ISSUED、订单 `PARTIALLY_REFUNDED`、单条 `REFUND_SUCCEEDED` 汇总事件 `ticket_ids` 仅目标票且 `amount_fen` 为应退合计、仅对应本地库存 +1、待办结果 `fee_fen`/`total_amount_fen`/`rule_version`/`order_id` 完整；重复确认幂等不重复退票/返库存/写事件；`lookup_confirmation`；全退 `REFUNDED`、终态票拒绝；先部分再全退恢复全部库存；成功流程 `test_w11_refund_flow.py` 经确定性意图“只退小王…要多少钱”→“退小王的返程票”→“确认退票/确认模拟退票”确认真实 SSE `task.started display_text=确认模拟退票`、回答上下文、工作记忆同步与 `result_refs`；`test_w11_refund_stage.py` 提交后取消仍持久化成功状态/引用、异常脱敏与状态核实） |
| 4 | 双人往返仅退小王返程其他三票不变；验证全退、终态、跨单、改价、取消、到期、并发重复及失败回滚 | `test_w11_refund_confirm.py`（部分/全退、终态、过期 `EXPIRED`、取消 `CANCELLED`、两个不同待办争同一票先赢后 `INVALIDATED/TICKET_STATE_CHANGED`、4 线程同操作并发仅一次真实生效其余返回同一成功结果、事件写入故障整体回滚票态/库存/事件并条件记 `FAILED`、脱敏日志无敏感消息/栈、提交后异常核实返回真实成功）；`test_w11_refund_edges.py`（准备后票据改价 `TICKET_CHANGED`、时间跨档 `REFUND_FEE_CHANGED`、规则原文变更 `REFUND_RULE_UNAVAILABLE`、库存返还条件变化 `INVENTORY_RESTORE_UNAVAILABLE` 全部 `INVALIDATED` 不部分写入；在线来源退票不触碰任何库存；改名原计划不失效退票待办、退款后删除原计划保留票面/状态/历史且幂等重放不变）；`test_w11_refund_flow.py`（带修改确认 `INVALIDATED/CONFIRMATION_MODIFIED`、取消/暂停、写保护 `write_guard=true` 拒绝且待办不消耗） |
| 5 | 刷新后票态和退票历史一致；修改或删除原计划不抹去退款事实；与改签共用已定交易契约 | `test_w11_refund_confirm.py::test_full_refund...` 与 `test_w11_refund_edges.py::test_plan_rename_before_confirm_keeps_pending_and_plan_delete_keeps_refund_history`（删除计划后 `trip_id=null` 仍 `PARTIALLY_REFUNDED`、票面/历史不变、重复确认返回同一结果）；`test_w11_refund_api.py`（REST 刷新重复 GET 票态/历史一致、删除原计划后订单详情仍保留退款票与历史）；`test_w11_refund_flow.py`（修改计划后待办仍可确认、删除计划后历史保留）；`orders.py` 同时间戳事件稳定排序；共享 `pending_operations`/`order_events`/`QuoteData`/确认处理器契约（`CHANGE` 类型与 `CHANGE_SUCCEEDED` CHECK 保留，未实现改签业务） |
| 6 | 以用户可观察结果或可复现实验验证并补充自动化用例；railmind 环境运行检查，前端构建与视觉回归；不消耗外部额度；记录真实结果、失败原因与未测项 | 本文件第 4、5、6、7 节；`frontend/src/services/refunds.test.ts`（严格解析/错误/fetchImpl 注入/会话消息准备确认取消编排/目标票集校验/精确确认文字门控）；`frontend/src/studio/refundModel.test.ts`（可选票/分组/整段与逐票切换/未知费率/确认门控/状态标签）；`frontend/tests/w11_refund.py`（Edge 1440×900 正式订单中心真实后端：只读试算不改数据 → 准备 PENDING → 精确确认门控 → 确认处理器部分退仅一票/库存/历史 → 刷新一致 → 全退 `REFUNDED` 且库存恢复购买前）；`frontend/tests/w10_orders.py`（既有正式订单中心回归更新）、`studio.py`（离线 Studio-2/3/4 基准与跨页回归）、`w10_trips.py`（行程管理与关联订单回归）；未触网、未调用真实 DeepSeek/在线铁路 API |

## 4. 真实检查命令与结果

> 以下为本次 #29 分支实际执行的命令与结果；全量 pytest 结果以本节末尾最终复跑为准。

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 232 source files` |
| `backend` | `python -m pytest -q tests/test_w11_refund_rules_domain.py tests/test_w11_refund_confirm.py tests/test_w11_refund_edges.py tests/test_w11_refund_tools.py tests/test_w11_refund_intents.py tests/test_w11_refund_flow.py tests/test_w11_refund_api.py tests/test_w11_refund_stage.py tests/test_w11_refund_schema.py` | `31 passed in 23.87s`（9 个 #29 新增测试文件覆盖规则/领域/确认/边界/工具/意图/对话/阶段/API/REST/schema 用例） |
| `backend` | `python -m pytest -q tests/test_w10_ticketing_tools.py tests/test_w10_ticketing_confirm.py tests/test_w10_ticketing_api.py tests/test_w10_ticketing_flow.py tests/test_w10_review_ticketing_domain.py tests/test_w10_review_ticketing_flow.py tests/test_tool_registry_graph.py tests/test_w09_t25_knowledge_linkage.py tests/test_knowledge_qa_api.py tests/test_w11_refund_rules_domain.py tests/test_w11_refund_confirm.py tests/test_w11_refund_edges.py tests/test_w11_refund_tools.py tests/test_w11_refund_intents.py tests/test_w11_refund_flow.py tests/test_w11_refund_api.py` | `71 passed in 68.65s`（#29 新用例与受影响既有票务/知识/工具/确认回归；随后新增 stage/schema 2 个文件另通过 `3 passed`） |
| `backend` | `python -m pytest -q`（全量） | `718 passed in 329.91s (0:05:29)`（退出码 0；含本票 31 项新增用例与既有 W01～W10 全部回归；后台首次运行同为 `718 passed in 353.75s`，最终在补齐 schemas 重导出与测试清理后复跑以 `329.91s` 为准） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 21 passed (21)`、`Tests 100 passed (100)`（含新增 `refunds.test.ts` 3 项、`refundModel.test.ts` 2 项与既有 95 项） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 约 7,516.12 kB） |
| 仓库根 | `python frontend/tests/w11_refund.py` | 通过（`OK: formal order-center refund real backend read-only estimate, per-ticket/segment selection, conversation prepare PENDING, exact-text confirmation guard, confirm processor partial refund one ticket only, inventory restore, history/refresh consistency, full refund restores all inventory`） |
| 仓库根 | `python frontend/tests/w10_orders.py` | 通过（`OK: formal orders real backend dialogue quote/confirm SSE, one order four tickets, inventory deduction, idempotent confirm, order center list/search/filter/detail/tickets/history, trip detail order link jump, snapshot immutable after plan rename/reschedule/delete and passenger rename, expiry/condition invalidation re-quote, write-guard branch replay blocked, selected outbound segment only two tickets and selected segment inventory`） |
| 仓库根 | `python frontend/tests/studio.py` | `studio OK`（离线 Studio-2/3/4 截图基准未改动并通过） |
| 仓库根 | `python frontend/tests/w10_trips.py` | 通过（`OK: formal trips real backend, ... today-departure banner`，既有行程管理与关联订单回归） |
| 仓库根 | 文件物理行数检查（`backend/app`、`backend/tests`、`backend/migrations`、`frontend/src`、`frontend/tests`，排除 `node_modules`/`dist`） | 全部 `.py/.ts/.tsx` ≤500 行；`frontend/src/main.tsx` 485；`backend/app/ticketing/booking_confirm.py` 499、`backend/app/nlp/rules.py` 499、`frontend/tests/w10_trips.py` 500 未增加；新增 `refund_support.py` 219、`refund_evaluation.py` 395、`refund_confirm.py` 476、`refund_schemas.py` 263、`ticketing/schemas.py` 490、`tool_schemas.py` 346、`ticketing_handlers.py` 391、`test_w11_refund_rules_domain.py` 497、`refundProtocol.ts` 329、`refunds.ts` 219、`ServerOrderRefund.tsx` 246 等均 ≤500 |

### 测试受控方式说明

- 后端 pytest 使用临时 SQLite、真实迁移 0007、注入时钟、本地模拟车次与已核验固定知识快照 `data/knowledge`（经既有 `import_knowledge` 导入临时库）；在线来源退票路径通过修改票据快照来源为 `ONLINE_JISU` 验证不触碰库存，不访问网络；确认/取消/并发/异常/回滚均通过真实事务/线程与受控 monkeypatch（仅替换故障注入点）验证，不伪造结果。
- 前端 Vitest 使用严格协议样例与可注入 `fetchImpl` 模拟会话/REST 响应；Playwright `w11_refund.py` 使用 `streaming_mock._mock_openai` 本地 OpenAI 兼容 mock、真实后端进程、临时 SQLite、真实当前日期动态预置本地模拟车次与固定知识导入，通过真实聊天确认购票、真实 REST 只读试算与真实会话消息标准路径完成退票，并直接用只读 SQLite 核对库存恢复；`ticketing_mock.py` 仅根据真实工具上下文组织中文答复，不伪造工具数据。
- 离线视觉回归未更新任何基准文件；离线 `Orders.tsx` 未改动，`studio.css` 仅追加 ServerOrders 专用新类。

## 5. 失败原因与修复记录

- **TDD 红阶段**：规则测试首轮因 `app.ticketing.refund_rules` 不存在收集失败（红），实现规则模块后 2 项通过；随后逐片加入领域/确认/工具/意图/对话/API 测试并修复。
- **测试夹具共享数据库**：`test_w11_refund_rules_domain.py` 初稿在同一测试函数内先构造带知识库的环境再构造“无知识库”环境，因共用同一测试 SQLite 导致规则已存在、`prepare_refund` 未按预期拒绝；拆分为独立测试 `test_estimate_and_prepare_without_verified_rule_report_unknown_and_refuse` 后通过（未放宽断言）。
- **固定时钟下事件顺序不稳定**：确认测试/固定时钟流程中购票与退票事件 `created_at` 相同，`orders.py` 原仅按 `created_at,id` 排序导致历史顺序随机；改为 `created_at`、事件类型优先级（`BOOKING_ISSUED`→`REFUND_SUCCEEDED`→`CHANGE_SUCCEEDED`）、ID 稳定排序，修复刷新历史一致性；全退后再退的时间顺序补充在测试中使用递增时钟验证。
- **城市到城市段位解析误匹配**：`refund_intent.py` 初版通用 OD 正则把“只退上海到北京的票”中“退上海”当作出发地，导致未匹配到段位却继续默认全段；改为按已知 12 城与站点目录边界匹配（避免把动词并入城市名），已知城市到城市不匹配任何段则拒绝派发；修复后“退上海到武汉的票”按第 2 段选择、“只退上海到北京的票”不派发。
- **E2E 暴露前端严格解析缺字段**：首轮 E2E 提交退票申请后待确认报价未出现，页面提示 `服务返回待确认退票报价包含未知字段 plan_id`；排查发现（1）`QuoteData` 未包含 `order_number`，工作记忆待办摘要缺该键导致严格解析报缺失；（2）`tool_state_records` 的通用摘要含 `plan_id/revision/option_id`（值可空），而确认处理器 `pending_view` 的退票摘要未包含这三个旧键。修复：`QuoteData` 增加可选 `order_number` 并按退款准备填充、待办摘要写入 `order_number`；前端协议将 `plan_id`/`revision`/`option_id` 作为可选兼容键校验（存在时校验类型、不强制两边摘要都出现），必需退款键仍严格校验。修复后 E2E 通过。
- **E2E 确认后反馈丢失**：首轮确认成功后刷新详情时 `ServerOrders` 的 `detailEffect` 将 `detail` 置空，`OrderDetailView` 在 `loading` 为真时整体替换为加载占位，导致退票组件卸载、成功反馈为空；改为同一订单刷新时保留现有详情（仅在已有详情为空时显示加载占位），并移除重置 `detail`，确认后保留反馈且刷新票态/历史；E2E 通过。
- **CSS 编码问题**：使用 PowerShell `Add-Content` 追加中文注释到 `studio.css` 时因默认编码写入非 UTF-8 字节；通过 `git checkout -- frontend/src/studio/studio.css` 恢复原文件后用 Python UTF-8 重新追加 ServerOrders 专用样式，`studio.py` 通过、基准未改。
- **E2E 既有断言更新**：`w10_orders.py` 原断言正式订单页“退票、改签等后续能力尚未开放”且无退票按钮，与本票新增退票入口冲突；按新范围更新为断言“改签等后续能力尚未开放”、`.sxRefundBox` 可见与“试算退票费”按钮存在、无“改签”按钮，保留其余全部断言；离线 `studio.py` 基准未改并通过。
- **其他小修**：`test_w11_refund_edges.py` 在线来源快照修改使用 `DataSource.ONLINE_JISU` 枚举消除 Pydantic 字符串枚举警告；请求测试中待办计数期望由 5 修正为实际的 4（两次成功、一次取消、一次失效）；`refund_support.py` 初稿 569 行超限，拆分为 `refund_support.py`（219 行）与 `refund_evaluation.py`（395 行），`refunds.ts` 初稿 520 行拆分为 `refundProtocol.ts`（329 行）与 `refunds.ts`（219 行），保持全部文件 ≤500 行。

## 6. 未测项与风险

- **真实外部服务**：未调用真实 DeepSeek 或在线极速数据 API；E2E 使用本地 mock OpenAI 与本地模拟车次 + 固定知识快照导入；在线来源退票仅通过票据快照来源单测验证不触碰库存，未构造真实在线列车 E2E。
- **改签与替换票**：`#29` 未实现改签（`prepare_change` 仍不可用），未触碰 #32；改签替换票（`replaces_ticket_id` 非空）的退票费条件按“条件不完整”不报确定金额并拒绝准备，待后续改签票实现时按官方特殊条款补充核验；共享交易契约的 `CHANGE` 类型/`CHANGE_SUCCEEDED` 枚举与确认处理器分派扩展点保留。
- **多进程并发**：并发确认使用同进程 4 线程 + 独立 SQLite 事务验证唯一赢家与幂等；未做多进程 SQLite 高并发/锁超时压测。
- **视觉基准**：未新增正式订单中心退票入口的固定截图基准；正式入口用 Playwright 功能/布局断言覆盖，离线 `Studio-2/3/4.html` 与既有基准未改且 `studio.py` 通过；其他未涉及 E2E 脚本（语音、知识问答等）未在本票重跑。
- **PHP/浏览器差异**：Playwright 使用本机 Edge；未在所有屏幕尺寸/缩放上重复正式订单中心，代码复用既有响应式 `.sx*` 样式；`main.tsx` 未新增行。
- **性能/容量**：退票待办与事件历史保留策略沿用 #28，长期增长未归档；未做大数量票据/并发压测。

## 7. 待用户确认项（新增协议/实现补充）

1. **已核验结构化退票费规则绑定**：新增 `refund_rules.py` 结构化规则模型并绑定《售票窗口退票》版本 `2026-12-20` 问答 5 片段内容哈希，运行时校验知识库已启用/已核验/生效状态与哈希；实现官方 8 天/48/24 小时阶梯、5 角取整与最低 2 元；知识缺失/未核验/内容变化/条件不完整/发站开车后/改签后票不报确定金额。若用户希望改为独立结构化规则表/文件或仅保留“无法确定”路径，请确认。
2. **只读 REST 扩展**：新增 `POST /api/orders/{order_id}/refund-estimate`（只读，不写待办/票据/库存/事件），仍无任何直接退票写接口。
3. **协议字段扩展**：`QuoteData` 新增 `order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`refund_items`/`refund_segments`/`refund_impact`；`FeeItem`/`EstimateFeeData` 扩展退票金额/明细/分段/影响字段；`PendingResult` 新增可选 `fee_fen`/`rule_version`；`pending_operations.quote` 采用严格 `RefundQuote`；`order_events.amount_fen` 对 `REFUND_SUCCEEDED` 记录应退合计（票面减手续费）；`pending_operations.expected_revision` 对 `REFUND` 固定为 `1`；订单历史同时间戳按事件类型稳定排序。
4. **确定性意图/选票与前端消息格式**：新增“退小王的返程票”等退票准备表达、“确认退票/确认模拟退票”确认短语、“先不退票/不要退票/不退了”取消表达；显式“申请退票 订单号 <订单号> 车票 <票号...>”消息格式（正式订单中心使用）；多订单歧义默认不派发、仅会话结果引用明确指向时确定。
5. **正式订单中心退票流程**：逐票/按乘车人区间选择 → 只读试算 → 新建独立退票会话经标准消息生成待确认报价 → 输入精确“确认退票”经会话确认处理器办理/发送“取消”取消；不绕过对话或确认处理器；离线演示与既有基准不变。
6. **计划变更语义**：修改或删除原计划不失效退票待办、不删除已固化票面/退款历史/事件；删除计划仅置空 `orders.trip_id`。

## 8. 最终全量复跑结果（最终文件状态）

- 后端：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 232 source files`；#29 定向 9 文件 → `31 passed in 23.87s`；全量 `python -m pytest -q` → `718 passed in 329.91s (0:05:29)`（退出码 0，含 #29 新增 31 项与 W01～W10 全部回归）。
- 前端：`npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 21 passed (21)`、`Tests 100 passed (100)`；`npm run build` 通过（`dist/index.html` 约 7,516.12 kB）。
- Playwright（构建后，仓库根）：`python frontend/tests/w11_refund.py` → 通过（`OK: formal order-center refund ... full refund restores all inventory`，退出码 0）；`python frontend/tests/w10_orders.py` → 通过（退出码 0）；`python frontend/tests/studio.py` → `studio OK`（退出码 0，离线三张截图基准未改）；`python frontend/tests/w10_trips.py` → 通过（退出码 0）。
- 文件物理行数（`backend/app`、`backend/tests`、`backend/migrations`、`frontend/src`、`frontend/tests`，排除 `node_modules`/`dist`）：全部 `.py/.ts/.tsx` ≤500 行；`frontend/src/main.tsx` 485、`backend/app/ticketing/booking_confirm.py` 499、`backend/app/nlp/rules.py` 499、`frontend/tests/w10_trips.py` 500 未增加；新增文件均 ≤500。
- 未 push、未合并 main、未修改或关闭 GitHub issue；提交 SHA 由交接报告给出。

## 9. W11 集成差异审查修复补记（2026-12-22）

本次按 W11 集成差异审查在 `codex/w11-review-fixes` 修复 #29 相关差异：

- **RefundQuote 严格一致性校验补全**：`refund_schemas.py` 现在校验票据 `passenger_id` 必须属于 `passengers`、乘客集合与票据乘车人集合一致且每名乘客的 `display_name`/`position` 与票据一致；每个分段影响的 `ticket_ids`（去重且集合等于该段票据）、`ticket_count`、`passenger_names`、`leg_positions`、`total_price_fen`/`total_fee_fen`/`total_refund_fen` 必须与票据一致且分段不重不漏；`impact` 的订单状态前后、票数、乘客数、分段列表、`ticket_ids` 顺序/去重与票据一致；本地库存返还不重复且仅对应 `LOCAL_SIMULATED` 票据（服务与候选一致、数量与票据一致），在线来源不产生本地返还且 `online_snapshot_only` 与来源一致，禁止 `real_payment`。
- **确认复核补全**：`refund_confirm.py` 外部/前置复核新增核对 `Ticket.passenger_id` 与报价/快照乘客一致，以及 `pending_operations.targets` 与报价票集完全一致（去重/数量/顺序，支持有序 UUID 解析比较）；篡改时返回终态 `INVALIDATED/TICKET_CHANGED` 或 `FAILED/QUOTE_CORRUPT`，不修改票、库存、事件或订单状态。移除了 `confirm_refund` 未使用的 `online_review` 参数及 `del online_review`，调用处同步更新。
- **确认执行辅助共享**：新增 `ticketing/confirmation_common.py`，购票/退票共用 `parse_result`/`order_detail`/`success_result`/`non_pending_result`/`mark_terminal`/`terminal_outcome`，`refund_confirm.py` 不再导入 `booking_confirm` 私有辅助，行为与既有测试保持一致。
- **死代码/重复逻辑**：删除 `fee_estimate.py` 无生产调用的 `estimate_refund_by_ids` 与导出并清理未使用 import；`refund_intent.py` 提取私有 `_segment_endpoints` helper 消除重复端点构造；前端 `sameTicketBatch` 移至共享纯协议模块 `services/refundProtocol.ts`，`services/refunds.ts` 与模型测试共用，消除内联重复并更新测试导入。
- **报价摘要键集统一**：新增 `agent/pending_quote.py` 共享待确认报价摘要构造（booking/refund 分派），`confirmation_stage.py` 与 `tool_state_records.py` 共用；工作记忆与确认阶段视图字段键集完全一致（含 `order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`segment_positions`/`impact_summary`/`sources` 及既有 `plan_id`/`revision`/`option_id`）。
- **追踪与文档**：确认任务 `display_text` 持久化与实验室追踪回退（见 `docs/w11-t29-lab.md` 第 7 节与 `docs/api.md`/`docs/database.md` W11 补充），确保购票/退票确认轨迹显示名与 SSE 一致；新增/更新回归测试覆盖非法乘客/分段/影响/返还校验、确认乘客与 `targets` 篡改无副作用、摘要键集一致、追踪显示名与旧数据回退。
- **非代码项保留**：“新协议未先征得用户确认”仍保留为待用户知悉项，不改流程；既有离线截图基准未修改。

审查修复后复跑结果（真实命令，工作目录按说明）：

- 后端：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 246 source files`；W11 退票/实验室定向集合 → `39 passed in 21.39s`；W10/工具/知识/追踪回归集合 → `79 passed in 61.32s`；全量 `python -m pytest -q` → `742 passed in 349.98s (0:05:49)`（含新增 `test_w11_review_fixes.py` 4 项与既有全部回归）。
- 前端：`npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 23 passed (23)`、`Tests 108 passed (108)`；`npm run build` 通过（`dist/index.html` 7,555.43 kB）。
- Playwright（仓库根）：`python frontend/tests/w11_refund.py` → 通过（`OK: formal order-center refund ... full refund restores all inventory`，退出码 0）；`python frontend/tests/w11_lab.py` → 通过（退出码 0）；`python frontend/tests/studio.py` → `studio OK`（退出码 0，离线基准未改）。
- 行数：本次新增/修改文件均 ≤500 行；`backend/app/ticketing/refund_confirm.py` 492 行、`backend/app/ticketing/refund_schemas.py` 388 行。
