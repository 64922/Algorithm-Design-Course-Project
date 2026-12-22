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
2. **已核验结构化改签费与差额退票费规则（QA9/QA5/QA6）**：使用 `change_rules.py` 绑定《改签》版本 `2026-12-20` 问答 9 片段哈希，实现官方 48 小时/24 小时/开车后阶梯；尾数与退票规则相同按 5 角取整。**新票低于原票时**同时校验已核验退票规则 `12306-window-refund@2026-12-20#qa-5`，按《售票窗口退票》问答 5/问答 6 对差额部分核收退票费：差额基数=原票价−新票价；原票已过发站开车时刻按“开车后改签产生差额退还按开车前不足 24 小时标准”20% 计；未开车按退票档位（≥8 天免费、≥48h 5%、≥24h 不足 48h 10%、不足 24h 20%），收费档 5 角尾数取整、最低 2 元且封顶不超过差额基数，免费档 0。`fee_fen = change_fee_fen + difference_refund_fee_fen`，`settlement_fen = price_difference_fen + fee_fen`（正=应补、负=应退、0=无需补退）。**待用户知悉**：需要差额退票费而退票规则不可用/未核验/失效/内容变化时该票 `fee_fen=null`、差额为空、`REFUND_RULE_UNAVAILABLE`，不报确定金额，准备拒绝、确认前复核置 `INVALIDATED`；不支持变更到站（替代车次起终站须与原票一致）与已改签车票再次改签（每票一次）。
3. **工具启用与写保护**：`prepare_change` 启用（`ToolMode.WRITE`，仅写本地待确认改签报价）；`estimate_fee` 启用 `CHANGE` 只读试算并支持统一替代对象（`replacement_id`+可选 `replacement_seat_type`）或逐票 `replacements`；候选纳入任务图归属校验；白名单仍 22 项且无提交交易工具；`prepare_change` 在分支 EDIT/REGENERATE/RETRY 与 `write_guard=true` 下 `WRITE_REPLAY_FORBIDDEN` 且不消耗待办，`estimate_fee` 只读允许。
4. **改签报价与确认协议**：`prepare_change` 生成 10 分钟有效、固定 `expected_revision=1` 的 `PENDING` `CHANGE` 待办，严格 `ChangeQuote` JSON；`QuoteData` 扩展 `change_items`/`change_impact`，`EstimateFeeData` 扩展改签字段；确认处理器按待办类型分派 `confirm_change`，显示文案 `确认模拟改签`；短写事务条件 `PENDING→CONFIRMED`、旧票条件 `ISSUED→CHANGED`、同单同人新建 `ISSUED` 新票且 `replaces_ticket_id` 关联旧票、库存按净额条件更新（旧本地票返还 + 新本地票扣减，单条 `remaining + delta` 校验）、恰好一条 `CHANGE_SUCCEEDED` 事件（`ticket_ids` 旧票+新票、`amount_fen=abs(settlement)`）、待办结果与幂等/过期/取消/带修改/条件变化/并发/回滚语义；修改或删除原计划不失效改签待办、不抹去改签历史。
5. **只读 REST 扩展**：新增 `GET /api/orders/{order_id}/change-candidates?ticket_id=` 与 `POST /api/orders/{order_id}/change-estimate`（只读，不写待办/票据/库存/事件），仍无任何直接交易写接口。
6. **确定性意图与替代车次绑定**：订单中心使用显式逐票消息格式（示例见 `docs/api.md`/`docs/tools.md` W12 补充）；自然表达要求车次号唯一匹配同区间候选（可带席别/日期），未指定/歧义/未知/跨单/未授权均不派发；新增“确认改签/确认模拟改签”确认短语，“确认改签，不过换成周一”置确认失效；订单查询语境保持 `QUERY_ORDER`。
7. **正式订单中心入口**：新增改签区选择票据、**逐票独立只读加载候选车次与独立下拉框**（逐票保存 `${candidateId}|${seatType}`，换乘段两区间可分别选择合法衔接车次；加载/空候选/错误/未选时禁用试算与提交并明确提示）、只读试算、经独立会话标准消息路径生成待确认改签报价、精确“确认改签”文字确认门控与取消；复用既有 `.sx*` 样式不改 `studio.css` 与离线基准；订单详情严格解析支持旧票 `CHANGED` + 新票 `ISSUED` 替换关系与活跃票数。
8. **手续费构成协议扩展（待用户知悉）**：`FeeItem`/`ChangeQuoteTicket` 新增 `change_fee_fen`/`difference_refund_fee_fen`（非负，校验 `fee_fen` 等于两者之和）；`EstimateFeeData` 新增 `total_change_fee_fen`/`total_difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`；`ChangeQuote` 新增 `total_change_fee_fen`/`total_difference_refund_fee_fen` 与可选 `difference_fee_rule_version`/`difference_fee_rule_source`（逐票差额退票费 >0 时与已核验退票规则版本/来源一致，未收取时为 `null`）；`QuoteData` 新增 `change_fee_fen`/`difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`；改签待确认摘要新增 `change_fee_fen`/`difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`（退票/购票摘要键集不变）；确认结果 `message` 解释改签手续费+差额退票费构成及规则版本/来源。
9. **订单摘要聚合与过滤**：订单列表/详情摘要 `title`/`route_cities`/`departure_date`/`end_date`/`passenger_names`/`ticket_count`/`total_amount_fen`/`status` 全部排除 `CHANGED` 旧票（无活跃票才回退全部票据防御），改签后摘要日期与 `GET /api/orders?departure_date=` 过滤按新票计算，旧票日期不匹配。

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
- **官方问答 6 差额退票费细分条款**：已在集成审查修复中按官方问答 5/问答 6 核验口径实现（新票低于原票时对差额按退票规则核收、5 角取整、最低 2 元、封顶差额基数；开车后 20%），并校验退票规则启用/已核验/有效/内容哈希一致；见第 8 节。
- **变更到站与同城异站**：当前替代候选限定与原票同出发/到达站（同站码），未支持官方“变更到站”（启动前 48 小时以上且影响行李等）及同城异站换站改签；已改签车票不允许再次改签（每票一次）；若用户要求放宽，需要新协议决策与测试。
- **多进程并发**：并发确认使用同进程 4 线程 + 独立 SQLite 事务验证唯一赢家与幂等；未做多进程 SQLite 高并发/锁超时压测；不同待办并发争同一票的测试覆盖先成功后 `INVALIDATED`（同事务条件更新）。
- **视觉基准**：未新增正式订单中心改签区固定截图基准；改签区复用既有 `.sx*` 样式，以 Playwright 功能/布局断言覆盖；离线 `Studio-2/3/4.html` 基准未改且 `studio.py` 通过；其他未涉及 E2E 脚本（语音、知识问答等）未在本票重跑。
- **浏览器/屏幕**：Playwright 使用本机 Edge 1440×900 reduce motion；未在所有屏幕尺寸/缩放重复正式订单中心，代码复用既有响应式样式。
- **性能/容量**：候选列表最多 80 项、候选作用域最多 400 项；未对大量票据/候选做性能压测；待办与事件长期保留策略沿用既有表，未归档。

## 7. 待用户确认项（新增协议/实现补充）

1. **已核验结构化改签费/差额退票费规则绑定与结算口径**：`change_rules.py` 绑定《改签》版本 `2026-12-20` 问答 9 片段哈希，实现官方阶梯；`refund_rules.py` 绑定退票问答 5 片段哈希，新票低于原票时按问答 5/问答 6 对差额核收退票费；结算定义为 `new_price - old_price + (改签手续费 + 差额退票费)`；如用户要求独立规则表，请确认。
2. **只读 REST 扩展**：新增 `GET /api/orders/{order_id}/change-candidates?ticket_id=` 与 `POST /api/orders/{order_id}/change-estimate`（只读，不写待办/票据/库存/事件），仍无直接交易写接口。
3. **协议字段扩展**：`EstimateFeeInput` 新增 `replacement_seat_type`/`replacements`；`EstimateFeeData` 新增 `total_price_difference_fen`/`total_settlement_fen`/`settlement_direction`/`change_segments`/`change_impact`/`total_change_fee_fen`/`total_difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`；`FeeItem` 新增 `new_*`/`change_fee_fen`/`difference_refund_fee_fen`/`price_difference_fen`/`settlement_fen`；`ChangeQuote`/`ChangeQuoteTicket` 新增费用构成与可选差额退票费规则字段；`QuoteData` 新增 `change_items`/`change_impact`/`change_fee_fen`/`difference_refund_fee_fen`/`difference_fee_rule_version`/`difference_fee_rule_source`；待办摘要 `difference_fen` 对改签承载带符号结算并新增四项改签手续费构成/规则键；`order_events.CHANGE_SUCCEEDED.ticket_ids` 同时包含旧票与新票 ID、`amount_fen=abs(settlement)`。
4. **确定性意图/消息格式与前端入口**：显式逐票改签消息格式“申请改签 订单号 … 车票 <票> 替代 <候选> 席别 <席别> …”；自然表达要求唯一车次号匹配；新增“确认改签/确认模拟改签”确认短语；正式订单中心改签区为每张已选票分别加载候选并独立下拉选择（换乘段可分别选择合法衔接车次）、只读试算展示手续费构成与规则来源、经标准会话路径准备/精确确认/取消；订单详情支持旧票 `CHANGED` + 新票 `ISSUED` 与替换关系严格解析。
5. **改签范围约束**：当前仅支持同出发/到达站替代车次、每票改签一次、不支持已改签新票再次改签；请确认是否满足课程验收范围。

## 8. 集成审查修复记录（`codex/w12-review-fixes`，基于集成分支 HEAD `e53f111`）

本节记录 W12 #30 合入后集成代码审查修复工作的范围、口径与真实验证结果；原文第 1～7 节保留为首次交付记录，其中已过时的“未实现 QA6”表述由本节与第 2/6/7 节同步更新覆盖。

### 8.1 修复内容

1. **订单聚合全部排除 `CHANGED` 旧票**：`orders.py::_summary` 的 `title`、`route_cities`、`departure_date`、`end_date`、`passenger_names`、`ticket_count`、`total_amount_fen`、`status` 全部基于非 `CHANGED` 活跃票（无活跃票时才回退全部票据防御）。新增 REST/领域测试验证改签后旧票日期不同时，订单摘要 `departure_date`/`end_date` 与 `GET /api/orders?departure_date=` 过滤按新票计算，旧票日期不匹配。
2. **实现官方改签差额退票费条款（QA6）**：新票票价低于原票时，保留已核验改签费规则 `12306-window-endorse@2026-12-20#qa-9`（QA9），并对差额按《售票窗口退票》问答 5/问答 6 已核验规则 `12306-window-refund@2026-12-20#qa-5` 核收退票费（同时校验退票规则启用/已核验/生效/失效状态与问答 5 片段 SHA-256）。差额基数=原票价−新票价；改签办理时原票已过发站开车时刻按官方“开车后办理改签产生票价差额需退还，按开车前不足 24 小时标准”即 20%；未开车按退票规则档位（开车前 ≥8 天免费、≥48h 5%、≥24h 不足 48h 10%、不足 24h 20%），收费档 5 角尾数取整、最低 2 元、封顶不超过差额基数（避免应退为负），免费档 0。`fee_fen = change_fee_fen + difference_refund_fee_fen`，`settlement_fen = price_difference_fen + fee_fen`（正=应补、负=应退、0=无需补退）。需要差额退票费但退票规则不可用/未核验/失效/内容篡改时该票返回 `fee_fen=null`、差额为空、`reason_code="REFUND_RULE_UNAVAILABLE"`，不报确定金额；`prepare_change` 拒绝准备（`QuoteConditionError` 同码），确认前复核变化置 `INVALIDATED`（同码）；过期/取消/条件变化既有语义保持通过。
3. **手续费构成与规则来源协议扩展（向后兼容，待用户知悉）**：
   - `FeeItem`、`ChangeQuoteTicket` 新增 `change_fee_fen`、`difference_refund_fee_fen`（非负整数）并校验 `fee_fen == change_fee_fen + difference_refund_fee_fen`；
   - `EstimateFeeData` 新增 `total_change_fee_fen`、`total_difference_refund_fee_fen`、`difference_fee_rule_version`、`difference_fee_rule_source`（未收取差额退票费时为 `null`，收取时为已核验退票规则版本/来源）；`change_segments`/`change_impact` 保持既有字段，摘要文案补充改签手续费+差额退票费构成及规则版本/来源；
   - `ChangeQuote` 新增 `total_change_fee_fen`、`total_difference_refund_fee_fen` 及可选 `difference_fee_rule_version`/`difference_fee_rule_source`，校验逐票差额退票费 >0 时与已核验退票规则版本/来源一致、未收取时为 `null`；
   - `QuoteData` 新增 `change_fee_fen`、`difference_refund_fee_fen`、`difference_fee_rule_version`、`difference_fee_rule_source`；改签待确认摘要（`pending_quote.py` 与持久化报价）新增 `change_fee_fen`、`difference_refund_fee_fen`、`difference_fee_rule_version`、`difference_fee_rule_source`（退票/购票摘要键集保持不变）；确认结果 `message` 解释手续费构成与改签/差额退票费规则版本/来源；
   - 前端 `changeProtocol.ts`（新增 `changePendingProtocol.ts` 拆分待确认摘要解析，保持文件物理行数 ≤500）严格校验手续费构成、费用总额与规则字段；`changes.ts`/`changeModel.ts`/`ServerOrderChange.tsx` 展示改签手续费+差额退票费构成与规则来源；`refundProtocol.ts` 兼容允许新可选字段；`ticketing_mock.py` 同步中文答复口径。
4. **去重与模块边界**：
   - 新增 `fee_rounding.py` 统一 5 角尾数取整，`refund_rules.py`/`change_rules.py` 共用并删除重复实现；
   - 新增 `rule_document.py` 共享已核验知识片段校验（参数化来源/标题/版本/片段位置/章节前缀/SHA-256/主题名称），保持原有错误码与中文语义，W11 退票规则测试通过；
   - `station_snapshot` 公开于 `change_support.py` 并由 `change_conditions.py` 复用；
   - `confirmation_common.py` 提供 `targets_match(raw_targets, expected_ids)`，退票/改签确认共用；
   - `common.py` 提供 `supersede_pending_operations`，`refund_prepare.py`/`change_prepare.py` 共用旧 `PENDING→INVALIDATED(SUPERSEDED)` 逻辑并按旧待办类型生成购票/退票/改签中文消息；
   - `change_schemas.py` 提供 `ensure_replacements_match`，`PrepareChangeInput`、`EstimateFeeInput` 与 `api/orders.py` 的 `ChangeEstimateRequest` 复用，422 语义不变；
   - 新增 `agent/ticket_target_selection.py` 共享票务目标选择辅助（`INVALID`、`current_fields`、`order_reference`、`explicit_tickets`、`resolve_selection` 等公开命名），`refund_intent.py`/`change_intent.py` 共同导入，消除跨模块私有下划线导入；
   - `settlement_direction` 保留 `change_rules.py` 单一实现，`change_schemas.py` 复用；
   - 前端 `changeProtocol.ts`/`changePendingProtocol.ts`/`changes.ts`/`changeModel.ts`/`ServerOrderChange.tsx` 顶部注释说明暂不与已验收退票流程共用解析/编排/交互层的独立演进原因，避免回归退票入口；确认流程脚手架与前端结构暂保持独立并记录原因。
5. **订单中心逐票选择替代车次**：`ServerOrderChange.tsx` 改为逐票只读加载 `listChangeCandidates(orderId, ticketId)`，每张已选票独立下拉框（`aria-label` 如 `选择替代车次 小王 第2段 区间1`），逐票保存 `${candidateId}|${seatType}`；`changeModel.ts` 新增纯逻辑 `buildChangeReplacements` 按每张票自己的选择构造 `replacements`，缺任一票/候选加载中/错误/空候选时禁用试算与提交并明确提示；加载中/空候选/错误/部分加载按票展示；换乘段两区间可分别选择合法衔接车次并由后端 `change-estimate`/`prepare_change` 逐票映射复核。更新 `frontend/tests/w12_change.py` 选择器与展示断言，新增 Vitest 双票/换乘区间独立选择纯逻辑测试。

### 8.2 真实验证命令与结果

环境：后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录；Playwright 在仓库根（修复工作树根）执行（Edge、1440×900、reduce motion）。默认不触网、不调用真实 DeepSeek/在线铁路 API。以下为本次修复分支实际运行结果：

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 260 source files` |
| `backend` | `python -m pytest -q`（定向 W12/W11 回归 19 个文件） | `63 passed in 68.40s (0:01:08)`（含新增 QA6/差额退票费规则、订单聚合日期、逐票选择纯逻辑与规则不可用/篡改用例） |
| `backend` | `python -m pytest -q`（全量） | `771 passed in 604.63s (0:10:04)`（退出码 0；含 #30 新增 4 项审查修复用例与既有 W01～W11 全部回归） |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test -- --run` | `Test Files 25 passed (25)`、`Tests 115 passed (115)`（新增逐票选择/费用构成/规则文案纯逻辑与协议解析用例） |
| `frontend` | `npm run build` | 通过（既有依赖 `"use client"` 忽略警告；`dist/index.html` 约 7,585.66 kB） |
| 仓库根 | `python frontend/tests/w12_change.py` | 通过（`OK: formal order-center change real backend per-ticket read-only candidates and estimate, fee breakdown with diff refund rule, exact alternative train binding, conversation prepare PENDING, exact-text confirmation guard, confirm processor old CHANGED + linked new ISSUED ticket, other tickets unchanged, inventory net delta, history/refresh consistent`） |
| 仓库根 | `python frontend/tests/w11_refund.py` | 通过（退票回归；读/试算/确认/库存恢复/历史刷新一致） |
| 仓库根 | `python frontend/tests/w10_orders.py` | 通过（订单中心/摘要/关联订单/快照回归） |
| 仓库根 | `python frontend/tests/w10_trips.py` | 通过（行程管理回归） |
| 仓库根 | `python frontend/tests/studio.py` | `studio OK`（离线 Studio-2/3/4 截图基准通过） |
| 仓库根 | `python frontend/tests/planner.py` | 通过（`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan`） |
| 仓库根 | `python frontend/tests/preview.py` | 通过（`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search`；首次与 `trips.py` 并行运行时首页截图与基准字节不一致，串行重跑通过，未更新基准） |
| 仓库根 | `python frontend/tests/trips.py` | `Trips OK`（首次并行运行截图基准字节不一致，串行重跑通过，未更新基准） |
| 仓库根 | 文件物理行数检查（修改/新增代码与文档，排除 `node_modules`/`dist`；拆分后） | 全部 ≤500；`backend/tests/test_w12_change_confirm.py` 459、`test_w12_change_rules_domain.py` 376、新增 `test_w12_review_change_fixes.py` 268；`backend/app/ticketing/change_schemas.py` 490、`frontend/src/services/changeProtocol.ts` 448、`frontend/src/studio/ServerOrderChange.tsx` 381；新增 `fee_rounding.py` 35、`rule_document.py` 89、`ticket_target_selection.py` 291、`changePendingProtocol.ts` 144 |

### 8.3 失败与修复记录（本次审查修复）

- **差额退票费引入后的既有断言更新**：新票低于原票时按 QA5/QA6 核收差额退票费，原规则/确认测试中负价差期望值（如 `-2000`→`-1800`、`-800`→`-400`、`-900`→`-700`）与事件金额按新口径更新，并新增规则档位/取整/最低 2 元/封顶/开车后 20%/退票规则不可用与内容篡改的独立测试；未放宽断言。
- **待确认摘要键集兼容**：初版在退票/购票摘要也加入改签手续费构成四字段，触发 W11 待确认摘要键集精确断言失败；改为仅对 `quote_type="CHANGE"` 追加四字段（退票/购票键集不变），前端改签摘要解析拆出 `changePendingProtocol.ts` 并保持严格校验与文件 ≤500 行。
- **脚本批量替换导致中文字面量损坏**：修复过程中部分批量替换因控制台编码使个别中文提示变为 `?` 或匹配失败（如 `change_schemas.py`、`refund_schemas.py`、`ticketing_mock.py`、部分前端测试与摘要文案）；均改用 UTF-8 精确编辑逐项恢复，并由 ruff/mypy/测试与字符检查确认无损坏中文。
- **测试文件行数超限**：新增用例使 `test_w12_change_confirm.py` 与 `test_w12_change_rules_domain.py` 超过 500 行；将审查新增的规则/差额退票费/确认篡改用例拆分至 `backend/tests/test_w12_review_change_fixes.py`，原文件保持 <500 行且全部通过。
- **E2E 首次失败**：`preview.py`、`trips.py` 与其它 Playwright 并行运行时截图字节与基准差 1～8 字节；串行重跑均通过，未修改任何离线源码或基准文件；记录为并行资源竞争导致的偶发视觉基准波动（未放宽断言）。
- **并行编辑竞态**：一次把 `edit` 与 `ruff --fix` 并行执行导致新建测试文件刚引用的导入被移除、随后补回；最终 ruff/mypy/pytest 全绿。
- **全量 pytest 首次后台运行超时**：首次在并行运行 E2E 时启动的全量 pytest 在 600 秒超时被终止（进度约 93%）；改为串行重新运行后完整通过（`771 passed in 604.63s`），未放宽任何测试。

### 8.4 本次未测项与风险

- 真实外部服务仍未调用（与第 6 节一致）：DeepSeek/在线极速 API 未触网；E2E 使用本地受控 mock OpenAI、本地模拟车次与固定知识快照；在线旧票改签仍仅领域单测验证不触碰库存。
- 多票/换乘段逐票下拉选择未新增完整 Playwright 多票/换乘 E2E，已有覆盖为：Vitest `buildChangeReplacements` 双票/双区间独立选择、后端换乘衔接/时间顺序/逐票替代测试、以及 `w12_change.py` 单票正式订单中心逐票下拉 E2E；完整换乘双选 UI 交互仍属未测项，建议后续补充。
- 差额退票费仅通过领域规则与 `set_candidate_price` 构造的正/负/零价差及规则不可用/篡改测试验证，未在真实浏览器 E2E 中构造新票低于原票场景；前端展示已对 `差额退票费`/差额规则文本做断言。
- 并发/多进程、多屏幕尺寸与性能压测沿用原第 6 节未测项；未新增视觉基准，未触碰 `studio.css`、`Orders.tsx`、`Studio-2/3/4.html`。
