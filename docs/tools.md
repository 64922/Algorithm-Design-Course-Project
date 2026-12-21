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
