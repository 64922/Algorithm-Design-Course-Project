# W12 票 #30（[T28b] 按乘车人和区间模拟改签）验证记录

本文件记录 `#30` 的实现范围、共享语义与协议补充（待用户知悉）、逐条验收对应自动化证据、真实运行命令与结果、失败与修复、未测项与待用户确认项。仅实施 W12 授权范围 `#30`（按乘车人和区间模拟改签：只读改签试算 `estimate_fee(action="CHANGE")`、改签报价准备 `prepare_change`、统一确认处理器改签执行、正式订单中心改签候选/试算/准备/确认入口与只读 REST）；未实现 #31 对账/足迹，未修改或关闭其他波次任务，未合入 main，未修改或关闭父规格 #1。

- 分支：`codex/w12-t28b`（独立工作树 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w12-t28b`）
- 本波起始 SHA：集成分支 `codex/railmind-integration` 提交 `cfa93e3f82f95256cf16f3155c33ce7d69680be0`（`cfa93e3 合并 W11 代码审查修复`）
- 依赖核对：#30 原生 `blocked_by` 仅 #28（已关闭），无开放阻塞；#30 仍阻塞 #33（保持开放）。
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 数据库：**无新增迁移**，head 继续 `0007_orders_ticketing`；复用既有 `tickets`（`CHANGED`、`replaces_ticket_id` 可空唯一自引用）、`pending_operations`（`type="CHANGE"`）、`order_events`（`CHANGE_SUCCEEDED`）约束
- 默认测试不触网、不调用真实 DeepSeek/在线铁路 API、不消耗外部额度；使用临时 SQLite、注入时钟、受控 mock OpenAI、固定已核验知识快照与本地模拟车次

## 1. 实现范围与模块

### 1.1 后端

| 模块 | 职责 |
| --- | --- |
| `backend/app/ticketing/change_rules.py` | 已核验结构化改签费规则：`ChangeFeeRule`/`ChangeFeeAssessment`/`ChangeRuleResolution`；绑定《改签》（`https://kyfw.12306.cn/otn/gonggao/windowEndorse.html`）版本 `2026-12-20` 问答 9 片段（位置 9、章节定位与内容 SHA-256 `0a87c9a8…7519`）并返回来源版本 `12306-window-endorse@2026-12-20#qa-9`；运行时核对 `knowledge_documents` 启用/已核验/生效/失效状态与片段哈希，任一不满足返回 `CHANGE_RULE_UNAVAILABLE` 不报确定金额；实现开车前 ≥48 小时免费、<48 小时改到原乘车日期及以前免费、24～48 小时改到之后按低票价 5%、<24 小时按低票价 15%、开车后当日改当日其他列车免费、开车后当日改次日及以后按低票价 40%、5 角尾数取整（与退票规则同一舍入实现）；替代车次已发车 `REPLACEMENT_DEPARTED`、原票已过乘车日 `AFTER_DEPARTURE_DAY_END` 不报确定金额；未使用原型“改签费示例为零” |
| `backend/app/ticketing/inventory_schemas.py` | 退票/改签共用严格库存模型 `InventoryRestoration` 与改签新票扣减模型 `ChangeInventoryDeduction`（`extra="forbid"`） |
| `backend/app/ticketing/change_schemas.py` | 严格 Pydantic 契约（`extra="forbid"`）：`TicketReplacement`、`PrepareChangeInput`（目标票与逐票替换对象一一对应且不重复）、`ChangeQuotePassenger`/`ChangeSegmentImpact`/`ChangeImpact`/`ChangeQuoteTicket`/`ChangeQuote`（校验逐票原票与新票、价差=新票−原票、结算=价差+手续费、合计/分段落/乘客/影响/新旧本地库存返还与扣减条目、在线来源仅快照、不真实支付一致）、`ChangeCandidate`/`ChangeCandidateListData` |
| `backend/app/ticketing/change_support.py` | 改签共用：`resolve_change_targets` 校验目标票非空去重、存在、同订单、票面与快照一致；`replacement_map` 统一/逐票替代对象映射；`resolve_replacement` 校验替代服务存在、起终站同站码、非原票同车次同席别、席别存在、票价/余量已知且余量>0；`local_change_inventory_entries` 汇总本地旧票返还与新票扣减条目并要求库存存在；`validate_change_inventory_feasibility` 按 `(service, seat_type)` 计算净额并校验 `0 <= remaining + delta <= capacity`；`list_change_candidates` 只读列出同起终站未来本地候选（票价/余量已知且余量≥1，排除原票车次席别，最多 80 项） |
| `backend/app/ticketing/change_view.py` | 试算明细/错误项构造、改签分段影响、结算文案、订单改后状态计算（旧票 `CHANGED` 排除并计入新票 `ISSUED`） |
| `backend/app/ticketing/change_evaluation.py` | 只读改签试算 `estimate_change`：逐票校验状态/未改签过/规则/替代对象/聚合余票/费用档位，输出原票、新票、手续费、价差、结算方向与金额、分段影响与 `ChangeImpact`；任一票条件不完整时对应项 `fee_fen=null`、总额 `null`、`reason_code`/`message` 明确且不写任何业务数据 |
| `backend/app/ticketing/change_quote.py` | 改签报价组装 `build_change_quote`：逐票校验并一次汇总规则版本/手续费/价差/结算/新旧库存/分段落/影响，生成严格 `ChangeQuote`；校验换乘衔接与行程时间；失败抛领域错误不写待办 |
| `backend/app/ticketing/change_conditions.py` | 确认前条件复核：旧票快照与报价逐字段比对、票态 `ISSUED`、`replaces_ticket_id IS NULL` 且无既有替换票、规则版本与重新试算费用/价差/结算一致、替代车次车次/站点/时刻/席别/票价/余量一致、聚合余票充足、本地库存净额可行、同段同站换乘等待 30～180 分钟与相邻行程段先到后发时间顺序；条件变化返回明确原因码 |
| `backend/app/ticketing/change_prepare.py` | `prepare_change` 领域用例：生成严格 `ChangeQuote` 后同一事务将同会话旧 `PENDING` 置 `INVALIDATED`（`SUPERSEDED`），写入 `type="CHANGE"`、`status="PENDING"`、`targets` 为原票 ID、`expected_revision=1`、注入时钟 10 分钟有效的待办；返回扩展 `QuoteData`（`quote_type="CHANGE"`、`fee_fen`、`difference_fen` 带符号结算、`total_amount_fen=abs(difference_fen)`、`order_id`/`order_number`/`fee_rule_version`/`fee_rule_source`/`change_items`/`change_impact`）；不写订单/票据/事件/库存 |
| `backend/app/ticketing/change_confirm.py` | `confirm_change`：外部复核先于短写事务；短写事务条件 `PENDING→CONFIRMED`（唯一赢家）→逐票条件旧票 `CHANGED`（`ISSUED` 且无替换）→同单同人新建 `ISSUED` 票并写 `replaces_ticket_id=旧票`（唯一约束）→按 `(service_id, seat_type)` 汇总净额条件更新 `simulated_inventory`（`remaining IS NOT NULL AND remaining+delta >= 0 AND remaining+delta <= capacity`；在线旧票仅快照）→写入恰好一条 `CHANGE_SUCCEEDED` 事件（`ticket_ids` 为旧票 ID+新票 ID、`amount_fen=abs(total_settlement_fen)`）→更新待办 `result`（`fee_fen`、`rule_version`、`total_amount_fen`、`ticket_count`、`message` 含手续费/价差/结算/订单状态）与 `SUCCEEDED` 并一次提交；失败回滚并条件记 `FAILED`；异常仅脱敏日志（类型+操作 ID）并先核实实际状态；重复/并发同操作幂等；过期 `EXPIRED`、取消 `CANCELLED`、带修改 `INVALIDATED`、不同待办争同一票先赢后 `INVALIDATED`；禁止重放 |
| `backend/app/ticketing/fee_estimate.py` | `estimate_fee`：`action="REFUND"` 保持既有退票试算；`action="CHANGE"` 调用 `estimate_change` 并要求替代对象 |
| `backend/app/ticketing/refund_schemas.py` | `TicketReplacement`、`FeeItem` 扩展改签新票字段、`EstimateFeeInput` 扩展 `replacement_seat_type` 与 `replacements`（与统一替代字段互斥且逐票一一对应；`REFUND` 拒绝替代字段）、`EstimateFeeData` 扩展 `total_price_difference_fen`/`total_settlement_fen`/`settlement_direction`/`change_segments`/`change_impact`；复用 `InventoryRestoration` |
| `backend/app/ticketing/schemas.py` | `QuoteData` 向后兼容新增 `change_items`/`change_impact` |
| `backend/app/ticketing/service.py` | 门面重导出 `prepare_change`/`confirm_change`/`list_change_candidates` |
| `backend/app/agent/tool_registry.py`、`tool_schemas.py`、`task_graph_scope.py` | 注册 `prepare_change`（`ToolMode.WRITE`，仅待确认改签报价待办）真实 handler；`estimate_fee` 启用改签试算；白名单仍 22 项且无交易提交工具；`AgentContext` 新增只读 `change_candidates`；`replacement_id` 纳入候选归属校验 |
| `backend/app/agent/ticketing_context.py`、`context_binding.py`、`tool_stage.py` | `TicketScopeItem` 补充候选/席别/起终站码摘要；`load_change_candidate_scope` 只读加载未来本地候选（最多 400 项）并在标准路径合并候选权限；`build_agent_context` 支持候选范围参数（向后兼容默认空） |
| `backend/app/agent/ticketing_handlers.py` | `estimate_fee` 改签试算与 `prepare_change` 真实 handler：严格参数、订单权限（不存在 `NO_RESULT`、越权 `CONFLICT/UNAUTHORIZED_OBJECT`）、替代候选权限（不存在 `NO_RESULT`、越权 `CONFLICT/UNAUTHORIZED_OBJECT`）、取消标记 `TOOL_CANCELLED` 不写、错误码映射、数据库异常不伪造成功 |
| `backend/app/agent/change_intent.py` | 确定性改签规划：显式“申请改签 订单号 … 车票 <票> 替代 <候选> 席别 <席别> …”逐票精确绑定；自然表达按唯一车次号+席别/可选日期+同区间候选匹配；多个车次号/匹配/无车次号/未知乘客/跨单/歧义段/歧义订单不猜测不派发；未知/未授权候选不派发；`ESTIMATE_FEE`+`CHANGE` 只读试算、`CHANGE_TICKET` 准备改签；不影响退票规划 |
| `backend/app/agent/tool_planner.py` | 接入改签试算/准备任务（`ESTIMATE_FEE` 退票规划为空时尝试改签，`CHANGE_TICKET` → `prepare_change`），保持单一路径与只读/写工具语义 |
| `backend/app/agent/confirmation_stage.py` | 确认处理器分派 `CHANGE` 到 `confirm_change`；显示文案 `确认模拟改签`（内部任务仍 `confirm_pending_operation`）；取消/暂停、带修改确认、异常脱敏与状态核实、提交后取消同步、写保护拒绝与计划变更不失效改签待办保持一致 |
| `backend/app/agent/pending_quote.py` | 待确认报价摘要支持 `CHANGE`：`difference_fen` 为带符号结算金额、`total_amount_fen=abs(settlement)`、`fee_fen` 手续费、`impact_summary` 取改签影响摘要，键集与退票一致 |
| `backend/app/nlp/intent_rules.py` | 新增“确认改签/确认模拟改签”明确确认短语识别为 `CONFIRM`；“确认改签，不过换成周一”置 `confirmation_invalidated=true` 且不产生 `CONFIRM`/`CHANGE_TICKET`；订单查询语境（含已改签）保持 `QUERY_ORDER` |
| `backend/app/api/orders.py` | 新增只读 `GET /api/orders/{order_id}/change-candidates?ticket_id=` 与只读 `POST /api/orders/{order_id}/change-estimate`（严格请求/响应与 404/422/409/503 错误体；不写待办/票据/库存/事件；仍无直接交易写接口） |
| 测试更新 | `test_tool_registry_graph.py`、`test_w09_t25_knowledge_linkage.py`、`test_knowledge_qa_api.py`、`test_w10_ticketing_tools.py`、`test_w11_refund_rules_domain.py`、`test_w11_refund_tools.py` 将过时“`prepare_change` 不可用 / `estimate_fee CHANGE` 返回 `TOOL_NOT_AVAILABLE`”断言更新为已交付/正确错误语义，保留 22 项白名单、无交易提交工具与严格 `extra="forbid"` 断言；W11 退票测试全部保留通过 |

### 1.2 前端

| 模块 | 职责 |
| --- | --- |
| `frontend/src/services/changeProtocol.ts` | 严格解析候选车次列表、改签试算响应与待确认改签报价摘要（拒绝未知/缺失/损坏字段，校验枚举/金额/分段/影响/库存返还与扣减、`settlement_direction` 与 `CHANGE` 类型）；导出 `CHANGE_CONFIRM_TEXT="确认改签"` |
| `frontend/src/services/changes.ts` | 正式改签服务：`listChangeCandidates`（只读 GET，可注入 `fetchImpl`，保留 `ApiError`）、`estimateChange`（只读 POST `change-estimate`，校验非空/去重）、`buildChangePrepareMessage`（显式逐票替代消息）、`submitChangeRequest`（新建独立`订单改签 <订单号>` 会话经标准消息路径生成待确认改签报价并校验类型/目标票集）、`confirmChange` 仅接受精确“确认改签”经同一会话消息路径确认、`cancelChange` 发送“取消”；无任何直接订单写接口调用 |
| `frontend/src/studio/changeModel.ts` | 纯逻辑（Vitest 覆盖）：仅可选 `ISSUED` 且未被替换票据、按乘车人+行程段分组、整段/逐票切换、候选标识/中文标签、结算与价差文案、试算可提交性、确认门控、状态标签 |
| `frontend/src/studio/ServerOrderChange.tsx` | 正式订单中心改签入口（复用 `.sxBox`/`.sxLine`/`.sxQuote`/`.sxRefundGroup`/`.sxRefundActions` 既有样式与 DOM 结构，不改 `studio.css`）：逐票选择 → 只读加载候选车次下拉并选择确切替代车次/席别 → 只读试算展示原票/新票/手续费/价差/结算/影响与规则版本/来源 → 可提交时经会话标准路径生成待确认改签报价 → 输入精确“确认改签”发送确认或取消待确认；加载/错误/空态/禁用/`aria-live` 反馈；成功后刷新列表与详情并保留反馈；不绕过对话/确认处理器 |
| `frontend/src/studio/ServerOrders.tsx`、`ServerOrderRefund.tsx` | 接入 `ServerOrderChange`；更新说明文案与改签历史显示计数（旧票+新票按 1 张改签计）；保留既有退票组件全部行为；离线 `Orders.tsx`、`Studio-2/3/4.html` 与基准不变 |
| `frontend/src/services/orders.ts` | 订单详情严格解析适配改签后“旧票 `CHANGED` + 关联新票 `ISSUED`”：按非 `CHANGED` 活跃票数校验 `ticket_count`，校验替换关系指向同订单同人且旧票 `CHANGED`、同一旧票仅一个替换票 |
| `frontend/src/services/refundProtocol.ts` | 退票试算严格解析兼容领域新增改签扩展字段（允许后端返回的 `new_*`/价差/结算/`change_segments`/`change_impact` 字段，旧必填字段仍严格校验） |
| E2E 辅助 | `frontend/tests/ticketing_mock.py` 增加 `estimate_fee(CHANGE)`/`prepare_change` 及改签确认中文答复组织（仅测试 mock，不伪造工具数据）；`frontend/tests/w10_orders.py` 更新订单中心入口断言；新增 `frontend/tests/w12_change.py`（真实后端 + 已导入固定已核验知识 + 本地模拟车次 + 本地 mock OpenAI，不触网） |

## 2. 共享语义与协议补充（待用户知悉）

已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 末尾追加“W12 #30 实现补充（待用户知悉）”，要点：

1. **无迁移 0008**：复用迁移 0007 的既有表与 CHECK（`pending_operations.type="CHANGE"`、`tickets.status="CHANGED"`、`order_events.event_type="CHANGE_SUCCEEDED"`、`tickets.replaces_ticket_id` 可空唯一自引用均已被既有约束允许）；不新增表/列/枚举。
2. **已核验结构化改签费规则与结算口径**：使用 `change_rules.py` 绑定《改签》版本 `2026-12-20` 问答 9 片段哈希，实现官方 48 小时/24 小时/开车后阶梯；尾数与退票规则相同按 5 角取整。**待用户知悉**：本系统“应补或应退差额”定义为 `new_price - old_price + change_fee`（正=应补、负=应退、0=无需补退）；未单独实现官方问答 6 中“新票低于原票时对差额另按退票费标准核收”的细分条款；不支持变更到站（替代车次起终站须与原票一致）与已改签车票再次改签（每票一次）。
3. **工具启用与写保护**：`prepare_change` 启用（`ToolMode.WRITE`，仅写本地待确认改签报价）；`estimate_fee` 启用 `CHANGE` 只读试算并支持统一替代对象（`replacement_id`+可选 `replacement_seat_type`）或逐票 `replacements`；候选纳入任务图归属校验；白名单仍 22 项且无提交交易工具；`prepare_change` 在分支 EDIT/REGENERATE/RETRY 与 `write_guard=true` 下 `WRITE_REPLAY_FORBIDDEN` 且不消耗待办，`estimate_fee` 只读允许。
4. **改签报价与确认协议**：`prepare_change` 生成 10 分钟有效、固定 `expected_revision=1` 的 `PENDING` `CHANGE` 待办，严格 `ChangeQuote` JSON；`QuoteData` 扩展 `change_items`/`change_impact`，`EstimateFeeData` 扩展改签字段；确认处理器按待办类型分派 `confirm_change`，显示文案 `确认模拟改签`；短写事务条件 `PENDING→CONFIRMED`、旧票条件 `ISSUED→CHANGED`、同单同人新建 `ISSUED` 新票且 `replaces_ticket_id` 关联旧票、库存按净额条件更新（旧本地票返还 + 新本地票扣减，单条 `remaining + delta` 校验）、恰好一条 `CHANGE_SUCCEEDED` 事件（`ticket_ids` 旧票+新票、`amount_fen=abs(settlement)`）、待办结果与幂等/过期/取消/带修改/条件变化/并发/回滚语义；修改或删除原计划不失效改签待办、不抹去改签历史。
5. **只读 REST 扩展**：新增 `GET /api/orders/{order_id}/change-candidates?ticket_id=` 与 `POST /api/orders/{order_id}/change-estimate`（只读，不写待办/票据/库存/事件），仍无任何直接交易写接口。
6. **确定性意图与替代车次绑定**：订单中心使用显式逐票消息格式（示例见 `docs/api.md`/`docs/tools.md` W12 补充）；自然表达要求车次号唯一匹配同区间候选（可带席别/日期），未指定/歧义/未知/跨单/未授权均不派发；新增“确认改签/确认模拟改签”确认短语，“确认改签，不过换成周一”置确认失效；订单查询语境保持 `QUERY_ORDER`。
7. **正式订单中心入口**：新增改签区选择票据、只读候选车次下拉、只读试算、经独立会话标准消息路径生成待确认改签报价、精确“确认改签”文字确认门控与取消；复用既有 `.sx*` 样式不改 `studio.css` 与离线基准；订单详情严格解析支持旧票 `CHANGED` + 新票 `ISSUED` 替换关系与活跃票数。

## 3. 逐条验收与自动化证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | `estimate_fee` 改签试算需指定替代对象，核验结构化费率及来源；列出原票、新票、手续费、应补或应退差额，缺可靠依据不能精算 | `backend/tests/test_w12_change_rules_domain.py`（规则来源版本 `12306-window-endorse@2026-12-20#qa-9`、≥48h/<48h 同日或以前免费/24～48h 5%/<24h 15%/开车后当日免费/次日 40%、5 角取整、已过乘车日/替代已发车不报确定金额、知识缺失/停用/未核验/过期/内容篡改规则不可用、缺失替代对象与混用字段校验）；`backend/tests/test_w12_change_domain.py`（只读试算原票/新票/手续费/价差/结算正负零方向、规则不可用不报确定金额、只读不改订单/票据/库存/待办）；`backend/tests/test_w12_change_api.py`（REST 只读试算返回全部改签字段、只读不变、非法请求 422/404、未知替代 200 原因码不报金额）；`backend/tests/test_w12_change_tools.py`（22 白名单、`estimate_fee` READ、CHANGE 参数与候选授权、只读无副作用） |
| 2 | `prepare_change` 逐票复核同订单、归属、状态、席别、余量、时间和换乘衔接；不局限于原型一班替代车次 | `backend/tests/test_w12_change_domain.py`（准备报价 PENDING 落库、旧 PENDING 被 `SUPERSEDED`、非 `ISSUED`/跨单/无席别/余票为 0/路线不匹配/同车次席别无差异均拒绝且不改票/库存）；`backend/tests/test_w12_change_edges.py`（路线不匹配 `REPLACEMENT_ROUTE_MISMATCH`、同票同席别 `CHANGE_NO_DIFFERENCE`、两乘客不同候选席别逐票替换、终态票拒绝、换乘段同站等待 30～180 分钟通过/非法连接拒绝、方案改名后待办保留、删除计划后历史保留）；`backend/tests/test_w12_change_tools.py`（handler 参数/权限/取消/成功待办、候选列表返回多个本地替代车次）；`backend/tests/test_w12_change_intents.py`（显式逐票绑定、自然车次席别匹配、歧义/未知/跨单不派发） |
| 3 | 变更关键条件要重新报价；有效确认后原票转 `CHANGED`，同单同人新建关联旧票的 `ISSUED` 票，替换关系唯一 | `backend/tests/test_w12_change_confirm.py`（确认后旧票 `CHANGED`、新票 `ISSUED` 且 `replaces_ticket_id=旧票`、同订单同乘车人、其余三票完全不变、重复确认幂等、新票/旧票不可再次改签、零价差/负价差方向；替代价格变化 `REPLACEMENT_CHANGED`、余票不足、规则篡改 `CHANGE_RULE_UNAVAILABLE`、过期 `EXPIRED`、取消 `CANCELLED`、带修改确认 `INVALIDATED`）；`backend/tests/test_w12_change_schema.py`（head 仍 0007、既有 CHECK 允许 `CHANGE` 待办/`CHANGE_SUCCEEDED` 事件/`CHANGED` 票、未知事件拒绝）；`backend/tests/test_w12_change_flow.py`（真实 SSE/确认处理器显示 `确认模拟改签`、工作记忆与订单引用同步、重复确认不新增、取消与带修改确认不重放） |
| 4 | 原子处理本地新旧库存和事件，聚合排除被替换旧票；单改一人返程其余票不变，详情可追溯两张票 | `backend/tests/test_w12_change_confirm.py`（旧库存 +1、新库存 -1、事件 `CHANGE_SUCCEEDED` 含旧票+新票 ID 与 `abs(settlement)`；失败注入事件异常整体回滚票据/库存/事件并记 `FAILED`、脱敏日志无敏感消息/栈；提交后异常核实返回真实成功不重复办理；并发 4 线程同操作仅一次真实生效；两个不同待办争同一票先成功后 `INVALIDATED`）；`backend/tests/test_w12_change_api.py`（订单详情返回旧票 `CHANGED` + 新票 `ISSUED`、`ticket_count` 排除旧票、历史事件可追溯）；`backend/tests/test_w12_change_edges.py`（删除原计划后两票与历史仍可查、重复确认幂等）；`frontend/src/services/orders.test.ts`（前端严格解析替换关系与活跃票数） |
| 5 | 验证重复提交、价差正负与零、无余票、已终态、过期和写入中断，禁止重放，复用既定试算契约 | 上述 `test_w12_change_confirm.py`/`test_w12_change_edges.py`/`test_w12_change_domain.py`/`test_w12_change_tools.py`/`test_w12_change_flow.py` 覆盖；`test_w12_change_confirm.py::test_change_negative_zero_difference_and_full_refund_after_change_interaction`（正/负/零价差与改签后新票退票条件不完整）；`test_w12_change_confirm.py::test_change_failure_rolls_back_tickets_inventory_event_and_logs_sanitized`（写入中断回滚与提交后异常核实）；既有 `test_w11_refund_*` 全部保留通过（回归已落地退票流程） |
| 6 | 以用户可观察结果或可复现实验验证，补充自动化用例；railmind 环境运行检查，前端另跑构建与视觉回归；不消耗外部额度；记录验证、失败原因与未测项 | 本文件第 4、5、6、7 节；`frontend/src/services/changes.test.ts`（严格解析候选/试算/待确认报价、fetchImpl 与 API 错误、会话标准路径准备/目标票集校验/精确确认文字/取消）；`frontend/src/studio/changeModel.test.ts`（可选票排除被替换、分组切换、结算与价差文案、可提交性、确认门控与状态标签）；`frontend/tests/w12_change.py`（Edge 1440×900 正式订单中心真实后端：候选下拉选择确切替代车次 → 只读试算不改数据 → 会话准备 PENDING → 精确确认门控 → 确认处理器旧票 `CHANGED` + 新票关联 `ISSUED`、其余票不变、库存净额、历史与刷新一致）；`frontend/tests/w11_refund.py`/`w10_orders.py`/`w10_trips.py`/`studio.py` 回归通过；未触网、未调用真实 DeepSeek/在线铁路 API |

## 4. 真实检查命令与结果

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根（工作树根）执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 257 source files` |
| `backend` | `python -m pytest -q tests/test_w12_change_rules_domain.py tests/test_w12_change_domain.py tests/test_w12_change_confirm.py tests/test_w12_change_tools.py tests/test_w12_change_api.py tests/test_w12_change_intents.py tests/test_w12_change_flow.py tests/test_w12_change_edges.py tests/test_w12_change_schema.py` | `25 passed in 19.38s`（#30 新增 9 个测试文件，覆盖规则/领域/确认/边界/工具/意图/对话/API/REST/schema） |
| `backend` | `python -m pytest -q`（全量） | `767 passed in 427.43s (0:07:07)`（退出码 0；含 #30 新增 25 项用例与既有 W01～W11 全部回归） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test -- --run` | `Test Files 25 passed (25)`、`Tests 114 passed (114)`（含新增 `changes.test.ts` 3 项、`changeModel.test.ts` 2 项与既有 109 项） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 约 7,580.59 kB） |
| 仓库根 | `python frontend/tests/w12_change.py` | 通过（`OK: formal order-center change real backend read-only candidates and estimate, exact alternative train binding, conversation prepare PENDING, exact-text confirmation guard, confirm processor old CHANGED + linked new ISSUED ticket, other tickets unchanged, inventory net delta, history/refresh consistent`） |
| 仓库根 | `python frontend/tests/w11_refund.py` | 通过（`OK: formal order-center refund real backend ... full refund restores all inventory`，退票流程回归） |
| 仓库根 | `python frontend/tests/w10_orders.py` | 通过（`OK: formal orders real backend ...`，订单中心/摘要/关联订单/快照回归） |
| 仓库根 | `python frontend/tests/w10_trips.py` | 通过（`OK: formal trips real backend ...`，行程管理回归） |
| 仓库根 | `python frontend/tests/studio.py` | `studio OK`（离线 Studio-2/3/4 截图基准未改动并通过） |
| 仓库根 | 文件物理行数检查（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests`，排除 `node_modules`/`dist`；另含 `backend/migrations` 无改动） | 本次新增/修改文件均 ≤500 行；`backend/app/agent/ticketing_handlers.py` 496、`backend/app/ticketing/schemas.py` 493、`frontend/src/services/changeProtocol.ts` 483、`backend/tests/test_w12_change_confirm.py` 438、`frontend/src/studio/ServerOrderChange.tsx` 318；既有 `frontend/src/main.tsx` 485 未改；仅既有无改动的 `experiments/railway/tests/test_live.py`（560）与 `test_validation.py`（597）>500，非本次改动 |

### 测试受控方式说明

- 后端 pytest 使用临时 SQLite、真实迁移 0007、注入固定时钟、本地模拟车次与固定已核验知识快照 `data/knowledge`（经 `import_knowledge` 导入临时库）；改签规则/库存/确认/并发/异常/回滚均通过真实事务、条件更新、线程与受控 monkeypatch（仅替换故障注入点）验证，不伪造结果；在线旧票路径通过票据快照来源 `ONLINE_JISU`/来源语义验证不触碰库存，不访问网络。
- 前端 Vitest 使用严格协议样例与可注入 `fetchImpl` 模拟会话/REST 响应；Playwright `w12_change.py` 使用 `streaming_mock._mock_openai` 本地 OpenAI 兼容 mock、真实后端进程、临时 SQLite、按当前日期动态预置本地模拟车次与固定知识导入，经真实聊天确认购票、真实 REST 只读候选/试算、真实会话标准消息准备与确认改签，并直接用只读 SQLite 核对库存；`ticketing_mock.py` 仅根据真实工具上下文组织中文答复，不伪造工具数据。
- 离线视觉回归未更新任何基准文件；未修改 `studio.css`、`Orders.tsx`、`Studio-2/3/4.html`。

## 5. 失败原因与修复记录

- **测试夹具共享数据库**：`test_w12_change_domain.py` 初稿在同一测试先构造带知识库环境再构造“无知识库”环境，因共用同一临时 SQLite 知识库仍存在导致规则可用；拆分为独立测试 `test_estimate_and_prepare_change_without_verified_rule_report_unknown_and_refuse` 后通过（未放宽断言）。
- **固定测试时钟与真实时钟候选选择**：测试支持 `pick_replacement` 初版用固定 `NOW` 与数据库 naïve 时间比较引发 offset-naive/aware 错误，统一转为 `to_utc`；同时要求默认替代车次晚于原票出发时刻以避免无意构造“返程早于去程”的时间顺序冲突。
- **换乘与时间复核接入准备阶段**：自查验收条款发现初版仅在确认阶段校验换乘衔接与相邻段时间顺序，`build_change_quote` 未校验；补充 `validate_change_times_and_connections` 在准备阶段即校验并转换为 `QuoteConditionError`，新增换乘段测试覆盖；确认阶段继续复核。
- **任务图替代候选归属**：`replacement_id` 初版未被任务图对象扫描识别，非法候选未被拒绝；在 `task_graph_scope.py` 将 `replacement_id` 映射为 `candidate`，`estimate_fee CHANGE` 与 `prepare_change` 的替代候选均受 `allowed_candidate_ids` 约束；新增写保护/越权断言。
- **前端订单详情严格解析与改签后票据数**：改签后订单详情含旧票 `CHANGED` + 新票 `ISSUED` 共 5 条而摘要 `ticket_count=4`，前端 `parseOrderDetail` 原以 `tickets.length === ticket_count` 校验导致 E2E 确认后刷新详情解析失败、改签组件被错误占位替换；改为按非 `CHANGED` 活跃票数校验，并补充替换关系（同订单同人、旧票 `CHANGED`、唯一替换票）校验与单测。
- **E2E 确认后反馈/定位**：w12_change.py 首轮 E2E 在订单详情解析差异上暴露上述问题；修复后通过。另将测试中同一乘客同段旧票/新票两行精确过滤为“已改签”/“已出票”各 1 行（旧票与新票均显示在明细中，符合可追溯要求）。
- **退票协议兼容扩展**：`EstimateFeeData`/`FeeItem` 新增改签字段后，前端 `refundProtocol.ts` 严格解析原仅允许旧字段；扩展允许改签字段且保留旧必填字段校验，W11 退票 E2E/Vitest 全部回归通过。
- **行数与静态检查**：拆分 `change_evaluation.py`（240 行）与 `change_quote.py`（251 行）、`change_view.py`（217 行）、`change_conditions.py`（392 行）等保持全部文件 ≤500；ruff/mypy 无 `# type: ignore` 掩盖新增真实错误；修正循环变量复用类型错误/未使用导入/长行。

## 6. 未测项与风险

- **真实外部服务**：未调用真实 DeepSeek 或在线极速数据 API；E2E 使用本地 mock OpenAI、本地模拟车次与固定知识快照；在线旧票改签仅在领域单测中验证不触碰任何库存，未构造真实在线列车 E2E。
- **官方问答 6 差额退票费细分条款**：本实现按已核验改签费问答 9 计手续费并定义结算=价差+手续费；未单独对“新票低于原票时差额另按退票费标准核收”做二次精算（已在 docs 与待确认项标明，需用户决定是否按问答 6 收紧应退金额）。
- **变更到站与同城异站**：当前替代候选限定与原票同出发/到达站（同站码），未支持官方“变更到站”（启动前 48 小时以上且影响行李等）及同城异站换站改签；已改签车票不允许再次改签（每票一次）；若用户要求放宽，需要新协议决策与测试。
- **多进程并发**：并发确认使用同进程 4 线程 + 独立 SQLite 事务验证唯一赢家与幂等；未做多进程 SQLite 高并发/锁超时压测；不同待办并发争同一票的测试覆盖先成功后 `INVALIDATED`（同事务条件更新）。
- **视觉基准**：未新增正式订单中心改签区固定截图基准；改签区复用既有 `.sx*` 样式，以 Playwright 功能/布局断言覆盖；离线 `Studio-2/3/4.html` 基准未改且 `studio.py` 通过；其他未涉及 E2E 脚本（语音、知识问答等）未在本票重跑。
- **浏览器/屏幕**：Playwright 使用本机 Edge 1440×900 reduce motion；未在所有屏幕尺寸/缩放重复正式订单中心，代码复用既有响应式样式。
- **性能/容量**：候选列表最多 80 项、候选作用域最多 400 项；未对大量票据/候选做性能压测；待办与事件长期保留策略沿用既有表，未归档。

## 7. 待用户确认项（新增协议/实现补充）

1. **已核验结构化改签费规则绑定与结算口径**：新增 `change_rules.py` 绑定《改签》版本 `2026-12-20` 问答 9 片段哈希，实现官方阶梯；结算定义为 `new_price - old_price + fee`，未单独实现问答 6 低于原票差额另扣退票费条款；如用户要求严格按问答 6 或独立规则表，请确认。
2. **只读 REST 扩展**：新增 `GET /api/orders/{order_id}/change-candidates?ticket_id=` 与 `POST /api/orders/{order_id}/change-estimate`（只读，不写待办/票据/库存/事件），仍无直接交易写接口。
3. **协议字段扩展**：`EstimateFeeInput` 新增 `replacement_seat_type`/`replacements`；`EstimateFeeData` 新增 `total_price_difference_fen`/`total_settlement_fen`/`settlement_direction`/`change_segments`/`change_impact`；`FeeItem` 新增 `new_*`/`price_difference_fen`/`settlement_fen`；`QuoteData` 新增 `change_items`/`change_impact`；待办摘要 `difference_fen` 对改签承载带符号结算；`order_events.CHANGE_SUCCEEDED.ticket_ids` 同时包含旧票与新票 ID、`amount_fen=abs(settlement)`。
4. **确定性意图/消息格式与前端入口**：显式逐票改签消息格式“申请改签 订单号 … 车票 <票> 替代 <候选> 席别 <席别> …”；自然表达要求唯一车次号匹配；新增“确认改签/确认模拟改签”确认短语；正式订单中心改签区选择候选车次、只读试算、经标准会话路径准备/精确确认/取消；订单详情支持旧票 `CHANGED` + 新票 `ISSUED` 与替换关系严格解析。
5. **改签范围约束**：当前仅支持同出发/到达站替代车次、每票改签一次、不支持已改签新票再次改签；请确认是否满足课程验收范围。
