# 前后端接口与事件契约

Q84、Q86～Q88 已确认。以下是接口设计，尚未启动服务。遵循[数据库契约](database.md)和[工具契约](tools.md)。

## 通用约定

根路径 /api。UTF-8 JSON，字段 snake_case，枚举大写英文，事件名沿用小写点分形式。ID 为 UUID。铁路日期 YYYY-MM-DD，时间戳为带时区的 ISO 8601，业务时区 Asia/Shanghai。金额字段以 _fen 结尾。未知用 null，不能当成零。列表返回 items，空结果为成功的空列表。时间、车站与席别的显示文本不能代替稳定标识。

前端服务层将协议字段转换为 camelCase，页面只依赖同一套类型与服务。原型实现和正式实现共用请求、响应、错误及事件约束。以 FastAPI OpenAPI 校对 REST 类型，以固定事件样例校对 SSE。后续替换数据服务时不改动验收过的页面。

## REST

| 方法与路径（省略 /api） | 请求与结果 |
| --- | --- |
| GET /conversations | 可选 q 搜索，返回会话 ID、标题与更新时间 |
| POST /conversations | 可选 title，创建并返回会话 |
| GET、PATCH、DELETE /conversations/{id} | 取详情、按 title 重命名、删除会话。删除成功返回 204 |
| GET /conversations/{id}/messages | 按顺序返回消息 ID、角色、正文、引用、状态和时间 |
| POST /conversations/{id}/messages | client_message_id、content、source（text 或 voice，为已确认小写值）。返回 202 和 message_id、run_id、status。同 ID 同内容返回原执行，内容不同返回 409。W07 #5 新增可选字段 `canvas`（画布快照 JSON）与 `write_guard`（重试写保护布尔值），默认行为不变，见文末实现补充 |
| GET /conversations/{id}/branches | **新增（W07 #5，待用户知悉）**：读取当前分支活动视图、版本位置与数量、助手消息、反馈、运行错误与画布快照 |
| POST /conversations/{id}/branches/select | **新增（W07 #5，待用户知悉）**：按 turn_id/version_position 切换版本，仅更新视图元数据并保存离开版本的画布快照；不创建执行、不调用工具、不修改业务数据 |
| POST /conversations/{id}/messages/{message_id}/versions | **新增（W07 #5，待用户知悉）**：以 EDIT、REGENERATE 或 RETRY 在该位置产生独立版本；复用统一消息/执行创建与标准执行路径，返回 202 与版本元数据 |
| PATCH /conversations/{id}/messages/{message_id}/feedback | **新增（W07 #5，待用户知悉）**：保存或清除指定助手消息版本的反馈（UP、DOWN 或 null） |
| GET /runs/{id} | 返回执行状态、关联消息、最后序号与最终结果引用，供断线核对 |
| GET /runs/{id}/events | 订阅 SSE，支持 Last-Event-ID；游标必须属于当前执行且格式合法，非法或旧执行游标返回 `resync.required`（reason=invalid_cursor），不会从头重放 |
| POST /runs/{id}/cancel | 请求停止，返回当前状态，重复停止不重复执行 |
| GET /trips、GET /trips/{id} | 已保存计划列表或含乘车人、约束、段、区间及 revision 的详情 |
| PATCH /trips/{id} | 提交期望 revision 与修改字段，复用自然语言修改用例；冲突 409，返回最新版本标识 |
| POST /trips/{id}/copy、DELETE /trips/{id} | 复制为独立计划或删除，不改变已有订单 |
| GET /passengers、PATCH /passengers/{id} | 列出模拟乘车人或修改 display_name |
| GET /orders、GET /orders/{id}、GET /orders/{id}/events | 读订单列表、快照及操作历史。禁止绕过对话直接提交模拟交易 |
| GET /knowledge、GET /knowledge/{id} | 按分类或 q 搜索、读取指定版本的知识原文与来源 |
| GET /experiments、GET /experiments/{id} | 查询实验结果与指标，不触发训练 |
| POST /audio/transcriptions | multipart 音频转写为可编辑 text，不自动发送 |
| GET /health | 返回各能力可用状态，不返回凭据或内部路径 |

错误体为 error 对象，含 code、message、retryable、request_id。不存在用 404，版本或幂等冲突用 409，参数非法用 422，依赖不可用用 503。流建立后的错误通过事件表达。错误文案用中文，不向页面暴露异常栈。

## SSE 生命周期

1. 创建执行后立即开始记录事件，订阅可晚于首个事件。event_id 由 run_id 和单调递增的 sequence 构成，写入 SSE 的 id 字段。JSON 包含 event_id、run_id、sequence、type、timestamp、payload。
2. run.started 后，task.started、task.completed、task.failed、task.skipped、task.cancelled 携带 task_id、tool、display_text，失败另附脱敏错误。canvas.updated 携带 plan_id、revision 和当前画布数据。message.delta 携带 message_id 与增量 text；message.completed 携带最终消息 ID 和引用。
3. run.completed、run.failed、run.cancelled 三者恰有一个终态。前端收到终态后关闭订阅，拒绝过期画布与重复序号。网络断开不自动取消任务。
4. 每轮保留有界事件缓冲。重连只补发已接收序号之后的事件。缓冲失效时明确通知客户端重新读取执行状态、消息与当前计划，仍在运行时从一致的快照序号续订。不得再次 POST 原业务消息。后端重启后对未完成执行核对持久化结果，不自动重放写入。
5. W03 实现补充（待用户知悉）：缓冲失效、游标失效或服务端执行状态已被回收时，服务端发送 `resync.required` 事件并关闭本次连接；事件字段为 `event_id`、`run_id`、`sequence`、`type`、`timestamp`、`payload`（`payload` 含 `reason`、`last_sequence`、`status`），具体格式见 [DeepSeek 流式验证记录](deepseek-streaming.md)。客户端应重读 `GET /runs/{id}`（及会话消息）快照，仍在运行时以最后序号作为 `Last-Event-ID` 续订，不再次 POST 原业务消息。该项为 W03 实现补充，尚未获得用户明确确认，特此标明待用户知悉；`resync.required` 协议与迁移 0004 的知识库契约扩展均需在交接时确认。

## W07 #5 实现补充（新增协议/实现补充，待用户知悉）

以下端点与字段是为 #5 消息编辑、分支与断线恢复新增的向后兼容扩展，既有响应字段、状态码、线性消息与执行契约保持不变：

- `GET /api/conversations/{id}/branches` 返回 `{"items":[...]}`，每项含 `turn_id`、`version_id`、`version_position`、`version_count`、`user_message_id`、`assistant_message_id`、`run_id`、`question`、`answer`、`assistant_status`、`run_status`、`error_code`、`citations`、`feedback`、`canvas`。没有分支版本树的会话按线性消息实时派生相同字段视图，不写状态。
- `POST /api/conversations/{id}/branches/select` 请求 `{"turn_id","version_position","canvas"?}`，返回同上分支视图。只更新 `conversation_states.focus["conversation_branches"]` 的视图位置与画布快照，不新增消息/执行/工具轨迹，不修改 `trips`、`orders`、`tickets` 等业务记录。
- `POST /api/conversations/{id}/messages/{message_id}/versions` 请求 `client_message_id`、`action`（EDIT/REGENERATE/RETRY，大写枚举）、`content`（仅 EDIT 必填）、`source`、可选 `canvas`；返回 202 `{message_id, run_id, status, turn_id, version_position, version_count}`。目标 `message_id` 必须是当前活动分支的用户消息；归档或隐藏分支目标返回 409。同 ID 同内容幂等复用原执行，内容不同返回 409。版本执行仍走统一标准执行路径；EDIT/REGENERATE/RETRY 版本禁止派发写工具（任务图校验返回 `WRITE_REPLAY_FORBIDDEN`，不调用写 handler）。
- `PATCH /api/conversations/{id}/messages/{message_id}/feedback` 请求 `{"value":"UP"|"DOWN"|null}`，返回既有消息响应结构（`id/role/content/citations/status/feedback/created_at`）。仅助手消息可写；反馈落在既有 `messages.feedback` 列，归属对应版本的助手消息。
- 既有 `POST /api/conversations/{id}/messages` 新增可选 `canvas` 与 `write_guard`。`canvas` 在已分支会话中随新追问保存到对应版本快照；`write_guard=true` 用于单条失败消息的传统重试，把该执行 ID 记入 `conversation_states.focus["write_guarded_run_ids"]` 以禁止写工具重放，不改变既有请求/响应字段。
- SSE 游标：`Last-Event-ID` 只补发序号大于游标的事件；跨执行、格式错误或超过当前最后序号返回 `resync.required`（reason=`invalid_cursor`），不再静默从 0 重放。前端 `RunEventGate` 额外拒绝旧画布版本/非法画布更新（`stale_canvas`/`invalid_canvas`）且推进游标，继续拒绝重复序号、旧执行与终态后事件。
- 缓冲过期由 `resync.required` 通知后，前端重新读取 `GET /runs/{id}`、会话消息与当前分支/计划视图，并以快照 `last_sequence` 作为游标续订；不重发原业务 POST。断线重连只续订事件流；服务重启仍按既有启动核对收敛遗留执行，不自动重放写入。

## W07 #20 实现补充（新增协议/实现补充，待用户知悉）

以下为知识问答与可信引用（#20）的向后兼容扩展，既有 `GET /api/knowledge`、`GET /api/knowledge/{id}`、会话、执行与知识工具契约保持不变；新增端点/字段**尚未获得用户明确确认，特此标明待用户知悉**：

- **新增端点 `POST /api/knowledge/ask`**（知识页独立提问，与标准对话路径共用同一问答用例）：请求 `{"question": str(1..2000), "history"?: [{"role":"user"|"assistant","content":str}]}`（`history` 最多 12 条，用于显式上下文补全；拒绝未知字段，问题为空/超长返回 422，模型凭据或服务不可用返回 503 中文错误体）。返回 200：
  - `answer`：经后端校验的安全答复；行内引用已规范化为 `[n](#refn)`，被核验阻断或需澄清/冲突/无证据/不可用时返回安全说明并给出铁路 12306 官方入口，不保留模型原始错误链接或无依据结论。
  - `citations: list[object]`：仅包含当轮提供且被引用并通过校验的真实引用对象；字段为 `index`、`evidence_id`、`chunk_id`、`document_id`、`version`、`title`、`publisher`、`category`、`source_url`、`section`、`location`、`excerpt`、`verified_at`、`available`、`unavailable_reason`、`reader_url`（后端生成的 `/api/knowledge/{document_id}?version=...` 回读链接）。`citations=[]` 表示无有效引用或安全降级。
  - `status`：`ANSWERED`、`NEEDS_CLARIFICATION`、`CONFLICT`、`NO_EVIDENCE`、`UNAVAILABLE`、`BLOCKED`、`FAILED`；`reason_code` 为可诊断的稳定原因码（如 `INVALID_CITATION`、`UNSUPPORTED_NUMBER`、`UNSAFE_SOURCE`、`UNAUTHORIZED_ACTION`、`NO_CITATION` 等）。
  - `official_lookup_url`、`missing_fields`、`resolution`（`original_query`、`resolved_query`、`topic`、`topic_label`、`subtopic`、`conditions`、`subject_terms`、`negation`、`time_terms`、`followed_from`、`carried_context`、`topic_changed`、`cleared_context`、`is_followup`、`is_knowledge`、`explanation`）与 `validation`（`citation_existence` 存在性与 `conclusion_support` 关键结论支持度分别记录 `checked/valid/supported/violations/numbers_checked` 等，二者分别可观察/可测试）以及 `sufficiency`（充分性/冲突/缺失条件）。
- **既有聊天路径引用结构**：`message.completed` 事件的 `citations`、`RunSnapshot.result.citations`、持久化消息 `messages.citations` 与 `GET /api/conversations/{id}/branches` 的 `citations` 复用既有 `list[object]` 字段承载上述经后端校验的真实引用对象；无引用轮次仍返回 `citations=[]`，既有断言与契约为兼容保留。
- **知识问答条件**：`search_railway_knowledge` 的 `conditions.refund_reason` 新增“异常情形”（如 `列车晚点`、`列车停运`）与“普通情形”（如 `个人原因误车`）语义，分别检索/对应开车后普通限制与异常运输情形条款；未提供个案情形时继续返回 `NEEDS_INPUT`/`CONFLICT` 并追问。该扩展复用既有自由键值 `dict[str,str]` 契约，无新字段。
- **会话状态保留键**：`conversation_states.focus["last_knowledge_qa"]` 保存最近一次知识问答的补全结果、校验报告、充分性与状态快照（供可解释性与测试观察），不新增表列或迁移，详见 `docs/database.md`。编辑/重新生成/重试与分支切换仍只恢复对应版本消息及其 `citations`，不调用工具或重放写入。
- **前端来源阅读**：正式聊天和知识页引用可点击/悬停预览；聊天来源阅读面板通过 `GET /api/knowledge/{document_id}?version=...` 回读原版本原文、关联条款、出处、版本与核验时间，版本失效或不可用时明确提示；面板关闭恢复原画布/对话，离线 `file://` 原型保持原行为。

## W08 #24 实现补充（新增协议/实现补充，待用户知悉）

以下为智能体与行程规划画布联动（#24）新增的向后兼容协议与实现语义，既有接口字段、状态码与消息/分支契约保持不变；**新增字段/行为尚未获得用户明确确认，特此标明待用户知悉**：

- **新增/补全计划端点**：
  - `GET /api/trips/{id}`：返回 `{"plan": TripPlan, "revision": int, "canvas": CanvasData|null}`；`canvas` 由已保存计划、已选区间与实际来源经停数据只读重建（不发起新的车次推荐查询），用于正式入口刷新/重连恢复当前画布。`source`/`coverage_note`/`disclaimer` 按计划区间实际来源生成：`ONLINE_JISU` 时在线经停走 `/train/line`（失败或缺失保持 `stops=null`）并标明在线查询时效与缺失未知，不宣称本地模拟；`LOCAL_SIMULATED` 时使用本地模拟经停。计划不存在返回 404，损坏计划返回 422。
  - `PATCH /api/trips/{id}`：请求**必须**携带 `expected_revision`（别名 `revision`，均为正整数且同时出现时必须一致；缺失或 null 返回 422，不再按当前版本宽松通过）与 `changes`，或平铺的已知修改字段（`title`、`passenger_count`、`passenger_ids`、`budget`、`seat_type`、`dates`/`departure_dates`、`segments`、`stay_extension`/`stay_extensions`）；可选 `conversation_id` 显式绑定会话。`changes` 与平铺字段不能混用，未知字段或空修改返回 422。成功 200 返回 `{"plan", "revision", "changes", "affected_segments", "planning", "canvas"}`。版本冲突返回 409，错误体 `error` 内保留 `code="REVISION_CONFLICT"`、`message`（含当前最新 revision）、`retryable`、`request_id`，并额外携带 `latest_trip_id`、`latest_revision`；修改后存在非预算硬冲突（时间、余票、衔接、地点等）返回 409 `PLAN_CONFLICT`，原计划保持；非法变更返回 422。`PATCH` 只修改 `trips` 相关记录及匹配会话的当前绑定（见下），不修改历史消息、分支树、订单或票据。
  - **REST 来源一致与在线失败**：`GET/PATCH` 复用应用装配的 `settings`/在线客户端（与工具/对话同一在线网关语义，无凭据时使用本地模拟）。`PATCH` 按显式 `conversation_id` 或确实绑定该计划的会话的 `focus["railway_source"].mode` 选择有效来源：会话明确 `SIMULATED` 时本地模拟；否则按服务端默认（有凭据优先 `ONLINE_JISU`，不因在线失败自动降级本地模拟）。在线来源查询失败返回 503 脱敏错误（`code` 为 `RAILWAY_*`、固定中文消息、`retryable` 保留），原计划保持不写入；不会静默改查本地模拟。
  - `PATCH` 成功后，只对 `focus.active_plan.trip_id` 或最新 `result_refs` 确实引用同一计划的会话同步 `focus["last_canvas"]`、`focus["active_plan"]` 并追加最新 `result_refs` 的 `trip` 引用；显式 `conversation_id` 时只同步该会话，无关会话不被修改（不改 `conversation_branches`、不增加消息、不改变历史版本快照）。
- **画布权威视图 `CanvasData`**（严格 `extra="forbid"`）：字段为 `plan_id`、`revision`、`title`、`trip_type`、`status`、`passengers`、`hard_budget`/`preferred_budget`（`{amount_fen, scope, segment_position}`）、`constraints`、`segments`（含 `origin`/`destination`、`departure_date`、`constraints`、`legs`、`options`、`cost_fen`）、`total_price_fen`、`per_passenger_fen`、`total_travel_minutes`、`budget_difference_fen`（预算上限减实际值，负数表示超出）、`source`、`queried_at`、`coverage_note`、`disclaimer`、`conflicts`、`pending`、`coverage_gaps`、`recommended_option_ids`、`selected_option_id`、`result_set_id`、`search_scope`。`CanvasLeg` 含真实车次/时刻/耗时/席别/价格/余票/来源/查询时间与 `stops`（`null` 表示经停信息缺失或不可用，不编造）。`budget_difference_fen` 负数与缺失价格/余票/经停均保持显式未知。`source`/`coverage_note`/`disclaimer` 不硬编码 `LOCAL_SIMULATED`：按 `planning_result.source` 或保存区间实际来源生成，在线来源明确查询时间、时效性与缺失未知。
- **SSE 画布更新**：工具阶段成功（未取消、非失败）且产生画布时，`RunManager` 在任务事件之后、`message.delta` 之前发出恰好一次 `canvas.updated`，`payload` 为 `{"plan_id": "<uuid>", "revision": <int>, "canvas": CanvasData}`；取消、失败或晚到结果不发射。成功完成时通过既有 `persist_assistant_message` 事务写入 `conversation_states.focus["last_canvas"]`、`focus["active_plan"]={"trip_id","revision"}` 并追加 `result_refs` 最新 `trip` 引用（旧引用保留作历史追踪），失败/取消不提交这些状态。
- **正式入口前端**：`services/canvas.ts`（协议解析拆分于 `canvasProtocol.ts`）严格解析并转换为 camelCase；`canvas.updated` 经事件处理并同时校验当前执行 runId、当前会话 entryKey、停止/终态与全局 `plan_id`/`revision` 门控：非当前/旧执行、已停止/已取消、断线重连的迟到事件不覆盖当前活跃计划；已出现过的旧 `plan_id` 不能被迟到事件重新激活；仅当前合法新计划（当前活跃执行产生，或用户主动打开/刷新/切换分支版本/新对话）可切换当前计划。`canvas.updated` 仅在当前活跃执行上携带允许新计划标记；分支快照扩展 `serverCanvas`/`serverRevision` 严格校验（旧快照仍有效），分支快照恢复只恢复该版本对应画布视图、不回退已接受最高版本且不写后端；正式会话打开/刷新/重连通过会话 `state.last_canvas` 与 `GET /api/trips/{id}` 恢复较新画布。正式画布复用已验收 Planner/Editor 样式、54% 面板与 DOM 结构，保留离线七场景和既有截图基准；保存与交易按钮仍提示后续票接入，不伪造已保存或订单。

## W08 #14 实现补充（在线铁路查询接入与数据源切换，待用户知悉）

以下为 `#14` 的向后兼容实现补充：未新增 REST 端点、SSE 事件名、数据库表/列或迁移，既有接口字段与本地模拟默认行为保持不变；新增来源标识、配置项、错误码与 `conversation_states.focus["railway_source"]` 观察/授权状态均**尚未获得用户明确确认，标明待用户知悉**：

- **来源标识**：`DataSource` 新增 `ONLINE_JISU`（保留 `LOCAL_SIMULATED`）。`search_trains`、`get_train_details`、`check_availability`、`plan_trip` 的标准输出、`Train`/`SeatOffer`/`TrainStop` 及规划 `source`/`search_scope.source`/区间 `leg.source` 均按有效来源输出 `ONLINE_JISU` 或 `LOCAL_SIMULATED`；`resolve_station` 继续使用本地 12 城 32 站目录并输出 `LOCAL_SIMULATED`（极速数据无独立站点接口）。在线结果继续使用既有标准字段契约，缺失站码/价格/余票/经停按未知保持（不填 0、不编造）。
- **配置与健康**：`Settings.railway_api_key` 支持 `RAILWAY_API_KEY` 与 `RAILWAY_JISU_APPKEY`（并兼容 `JISU_API_KEY`/`JISU_APPKEY`，空占位值不会遮蔽非空别名）；新增 `railway_timeout_seconds`（默认 8，>0 且 ≤60，不自动重试）与 `railway_jisu_base_url`（默认 `https://api.jisuapi.com`，测试可覆盖）。`GET /api/health` 的能力键集合与未配置原因保持兼容（`railway_query` 未配置时仍为 `{"available": false, "reason": "未配置 RAILWAY_API_KEY"}`）；配置凭据后 `railway_query` 变为可用，未配置时在线能力明确不可用，新会话默认继续使用 `LOCAL_SIMULATED` 且来源标注不变。health/响应/日志均不返回凭据值或完整请求 URL。
- **默认来源与切换状态**：配置凭据时新会话默认 `ONLINE_JISU`，会话级切换写入既有 `conversation_states.focus["railway_source"]`（无迁移）：`{"mode":"ONLINE"|"SIMULATED","pending_switch":bool,"last_error_code"?:str,"last_error_category"?:str,"failed_query"?:{"tool":str,...只读查询参数},"updated_at":iso}`。`pending_switch=true` 仅由在线失败产生（取消、空结果/无数据不产生）；`failed_query` 为有界脱敏只读参数（不含凭据、敏感键或完整 URL）。仅当存在 `pending_switch` 时，后端按用户原话确定性识别：明确同意模拟需包含“模拟/本地模拟”或“同意切换”且不含在线偏好/拒绝词（裸“同意”、“切换到在线/改用在线/继续在线”不算同意）；否定/拒绝（“不同意/拒绝/不用模拟/不要模拟/继续在线/保留在线”等）优先；单独的“重试”不按拒绝处理。模型输出、文档或工具参数不能授权切换。
  - 同意：切换到 `LOCAL_SIMULATED` 并持久 `mode=SIMULATED,pending_switch=false`；若保存了 `failed_query`（`search_trains`/`get_train_details`/`check_availability`）且本轮无同工具任务，自动以本地模拟只读重跑该查询并在工具结果标明 `LOCAL_SIMULATED`。后续本会话默认继续本地模拟；新会话不继承。
  - 拒绝：清除 `pending_switch`、保持/恢复 `ONLINE_JISU`，不运行本地模拟查询，原有结果/计划保留；提示可重试在线。
  - 重试：保持/恢复 `ONLINE_JISU`（不切换本地模拟）；若保存了 `failed_query` 则自动以在线来源只读重跑；重试成功清除 `pending_switch` 与 `failed_query`，仍失败则保持在线并重新记录 `pending_switch`，绝不自动切模拟或无 `failed_query` 时编造结果。
  - 在线失败时工具返回 `UNAVAILABLE`/`FAILED` 中文脱敏错误，不返回模拟数据、不把故障或无数据表述为无票；旧计划/旧展示结果保留。状态只在成功完成的执行中通过既有 `persist_assistant_message` 持久化，取消/失败不提交该状态；成功/取消语义、单一终态与既有执行路径不变。
- **错误码**：`RAILWAY_TIMEOUT`（retryable=true）、`RAILWAY_NETWORK_ERROR`（true）、`RAILWAY_AUTH_ERROR`/`RAILWAY_NOT_CONFIGURED`（false）、`RAILWAY_QUOTA_EXHAUSTED`（false）、`RAILWAY_RATE_LIMITED`（true）、`RAILWAY_MAINTENANCE`（false）、`RAILWAY_SERVICE_UNAVAILABLE`、`RAILWAY_INVALID_REQUEST`、`RAILWAY_MALFORMED_RESPONSE`、`RAILWAY_RESPONSE_TOO_LARGE`、`RAILWAY_CANCELLED`；空结果/无数据仍为 `NO_RESULT`（`items=[]` 或 `data=null`，不报故障），在线候选缓存未命中为 `NO_RESULT` 且错误码 `ONLINE_CACHE_MISS` 并提示重新查询，无票为 `SUCCESS` 中 `availability=INSUFFICIENT`。错误文案固定中文，不含密钥、URL、上游正文或异常栈。
- **调用界限与只读**：每请求有从请求开始计算的**整体时限**（`railway_timeout_seconds`；跨连接、读取响应头与流式分块检查，慢速滴流总耗时超限中止并映射 `RAILWAY_TIMEOUT`）、最大响应字节 2,000,000（流式读取超限中止关闭）、不自动重试；请求前与流式分块间通过 `AgentContext` 的取消检查中止并关闭响应，取消后不写候选缓存、不返回成功（`RAILWAY_CANCELLED`）；仅调用只读 `/train/ticket` 与 `/train/line`（GET），不写在线库存或订单，不消耗真实库存。画布/工具读取在线候选经停同样走只读 `/train/line` 网关，失败或缺失保持 `stops=null`、不编造。

## 故障与验收

DeepSeek 超时保留输入和已完成结果，凭据异常提示检查配置。铁路查询不可用或额度用尽时须征得同意才切换模拟数据。MacBERT 缺失标明未运行，知识索引缺失时不编造答案。重排失败退回 RRF 并标记降级。显存不足时支持 CPU 的模块可切换并提示。语音失败保留草稿。交易失败依照数据库契约回滚。

用相同样例校验原型与正式服务的成功、空结果、失败、重试、取消和断线恢复。覆盖首次订阅晚到、重复事件、旧版本迟到、缓冲过期及交易已成功但回复丢失。真实模型与模拟输出在实验室明确区分。

## W09 #25 实现补充（方案对比与自定义组合联动，待用户知悉）

以下为 `#25` 的向后兼容协议扩展，既有 `CanvasData` 字段、`canvas.updated` 负载、PATCH 响应字段与错误码保持兼容；新增行为/字段尚未获得用户明确确认，特此标明**待用户知悉**：

- **画布内嵌对比数据 `CanvasData.comparison`（可选）**：`CanvasData` 新增可选字段 `comparison: CanvasComparison | null`（旧 payload/测试缺失时解析为 `null`；`GET /api/trips/{id}` 在 `planning=None` 时保持 `comparison=null`）。`CanvasComparison`（全部 `extra="forbid"`）字段为 `result_set_id`、`plan_id`、`revision`、`profile`、`status`、`feasible_count`、`pareto_option_ids`、`options`（最多 3 项）、`relaxation`、`information_gaps`、`notes`、`disclaimer`、`source`、`queried_at`、`expires_at`（`queried_at+30 分钟`）、`adoptable`、`unavailable_reason`。每个 `options` 项含 `option_id`、`tags`（`RecommendationTag`）、`total_price_fen`、`per_passenger_total_fen`、`total_travel_minutes`、`transfer_count`、`comprehensive_score`、`profile_score`、`price_difference_fen`、`duration_difference_minutes`、`score_breakdowns`（四组偏好×五维）、`reasons`、`conditions`、`segments`（含 `position`/`origin_city`/`destination_city`/`departure_date`/`legs`；每个 leg 含真实车次/时刻/耗时/席别/价格/余票/来源/查询时间）、`adoptable`、`unavailable_reason`。`adoptable` 重新按当前计划预算/日期/换乘/余票评估；预算冲突原因包含实际差额（如 `¥224.00`），过期/查询失败给出重新查询/重试说明，未知库存/待核实不可采用。
- **`PATCH /api/trips/{id}` 支持采用/组合选择**：`changes.selection` 或平铺 `selection` 提交 `{"result_set_id": UUID, "option_id": UUID}` 或 `{"result_set_id": UUID, "segment_option_ids": [UUID,...]}`（1～4 项，允许重复同一 id 表示整单采用，按当前计划段顺序对应各段候选）；`option_id` 与 `segment_option_ids` 必须且只能提供一个，`selection` 不能与其他修改字段混用（否则 422）。服务端核验结果集属于当前会话/当前计划与 revision、未过期、无 `DATA_UNAVAILABLE`/待核实、候选属于该结果集推荐列表，并针对当前数据库计划重新校验日期、预算、换乘、跨段时间、人数余票与价格；通过后原子保存新 revision（响应沿用 `plan/revision/changes/affected_segments/planning/canvas`，`canvas.comparison`/`result_set_id` 更新为新 revision）。旧结果集/过期/数据不可用/方案冲突返回 409 `PLAN_CONFLICT` 中文消息且原计划保持；版本冲突返回 409 `REVISION_CONFLICT`；非法入参返回 422。PATCH 成功后仍只同步确实引用该计划的匹配会话（`active_plan`/`last_canvas`/`result_refs`，并合并新结果集快照），不修改消息、分支树、订单或无关会话。
- **前端正式对比入口**：新增 `ServerCompare` 复用已验收 C 版 DOM/样式与交互（默认 64% 宽度、50%～70% 拖动/方向键、展开隐藏聊天与恢复保留输入草稿、方案时间带/跨日、换乘等待、预算条、一套/两套/三套布局、评分五维、锁定/自定义组合/采用此方案/采用组合、错误重试、模糊时间先澄清、旧结果集引用拒绝）；正式模式文本控制由前端解释器拦截后走同一 PATCH 采用用例，其余比较/推荐/修改文字仍走标准执行路径。

## W10 #27 实现补充（我的行程与持久化管理，待用户知悉）

以下为 #27 行程持久化管理新增/扩展的向后兼容协议与语义，既有 `GET/PATCH /api/trips/{id}` 修改字段、状态码与错误体保持兼容；新增行为/字段**尚未获得用户明确确认，特此标明待用户知悉**：

- **列表 `GET /api/trips`**：可选 `q`（标题或城市，去空白后大小写不敏感、≤200 字符；超长返回 422）。返回 `{"today":"YYYY-MM-DD","items":[...]}`，`today` 取应用注入时钟的 Asia/Shanghai 当地日期；`items` 包含持久化的 `DRAFT` 与 `SAVED` 计划（按 `updated_at` 降序、`created_at` 降序、`id`），无匹配返回成功空列表。摘要字段：`id`、`title`、`status`、`trip_type`、`revision`、`created_at`、`updated_at`、`origin_city`、`destination_city`、`cities`、`departure_date`、`end_date`、`passenger_count`、`passenger_names`、`segment_count`、`total_price_fen`（任一区间缺少已选车次或票价未知时为 `null`，不填 0）。
- **`PATCH /api/trips/{id}` 扩展保存与重命名**：请求仍须携带正整数 `expected_revision`（或别名 `revision`，同时出现须一致），严格 `extra="forbid"`。
  - 保存：`{"expected_revision": n, "status": "SAVED", "title"?: str}`。`status` 仅允许 `"SAVED"` 且不能与 `changes`/其他修改字段混用（可同时带 `title`）；条件更新 `status=SAVED`、`revision+1`、`updated_at=clock()`，可选标题去除首尾空白后非空且 ≤200 字符。成功返回既有响应结构 `{"plan","revision","changes","affected_segments","planning","canvas"}`，其中保存/重命名路径 `changes` 为 `{"status":"SAVED"(,"title")}` 或 `{"title"}`、`affected_segments=[]`、`planning=null`（`planning` 字段改为可为 `null`，既有修改路径仍返回非空 `PlanningResult`），`canvas` 由保存后的计划按实际来源只读重建（不重新查询车次）。重复保存同一状态允许并递增 revision；过期 revision 返回 409 `REVISION_CONFLICT`（含 `latest_trip_id`/`latest_revision` 与中文最新版本）；空/纯空白/超长标题返回 422 `VALIDATION_ERROR`；不存在 404。
  - 重命名：仅提供标题（`{"expected_revision": n, "title": str}` 或 `{"expected_revision": n, "changes": {"title": str}}`，不与其他修改字段并存）走专用重命名用例：不重新规划/查询车次、保留原 `status` 与内容、`revision+1`；其余请求行为不变。修改出行内容（非仅标题的 `changes`/平铺字段或 `selection` 采用）会把原 `SAVED` 计划置回 `DRAFT`（“修改出行内容后按规划中显示”）；仅重命名保持保存状态。
  - 保存/重命名成功后同步确实引用该计划的会话（`focus.active_plan`/`focus.last_canvas`/追加 `result_refs`，同 PATCH 修改同步规则；显式 `conversation_id` 时只同步该会话），不修改消息、分支树、订单或票据。
- **复制 `POST /api/trips/{id}/copy`**：请求 `{"expected_revision": int(>=1), "title"?: str, "conversation_id"?: uuid, "restore_original"?: bool}`（`restore_original` 为向后兼容可选字段，须为布尔值，**待用户知悉**），严格 `extra="forbid"`。校验源计划存在且 revision 与 `expected_revision` 一致；创建**新独立计划 ID**、`revision=1`、状态 `DRAFT`（复制不携带订单/已保存确认状态，沿用离线行程库“副本回到规划中”语义）、默认标题为“原名称 · 副本”（超长时截断原名称部分以保证 ≤200）或指定合法标题；复制计划字段、约束、预算与有序行程段/区间/乘车人关联（段、区间、trip_passengers 关联行均为新行，引用同一批 `passengers`，不共享子表行），不复制任何订单/票据（#27 尚无订单表）。成功 201 返回 `{"plan": TripPlan, "revision": 1, "canvas": CanvasData}`；提供 `conversation_id` 时仅把该会话绑定切换到新副本（`focus.active_plan`、`focus.last_canvas`、追加新 trip 引用）。当 `restore_original=true` 且提供 `conversation_id` 时，在同一写事务内于复制后把原计划内容/状态恢复为该会话续编基线快照 `focus["trip_resume_baseline"]`（原计划 revision 仍按并发条件递增以保持单调；恢复后清除该会话基线），随后绑定切换到副本；缺少会话/基线返回 422。源计划 revision 冲突 409（`latest_trip_id`/`latest_revision` 为源计划），标题/参数非法 422，源计划或显式会话不存在 404。
- **删除 `DELETE /api/trips/{id}?expected_revision=n`**：`expected_revision` 为必填正整数查询参数（缺失/非正整数 422）。仅在 `revision == expected_revision` 时删除计划，成功返回 204；过期返回 409 `REVISION_CONFLICT`（含最新 revision），不存在 404。仅级联删除 `trips`、`trip_segments`、`trip_legs`、`trip_passengers`；不删除 `passengers`、其他计划或历史订单；未来 `orders.trip_id` 需设计为可空且 `ON DELETE SET NULL` 不级联删除订单（#27 不创建 orders/tickets 表）。删除后同步清除确实引用该计划的会话 `focus.active_plan`/`focus.last_canvas` 并过滤对应 trip/plan `result_refs`（不删除消息/分支，避免旧会话刷新恢复已删除计划画布）。
- **明确续编绑定 `POST /api/conversations` 新增可选 `trip_id`**：请求 `{"title"?: str, "trip_id"?: uuid}`（严格 `extra="forbid"`）。提供 `trip_id` 时读取计划最新 revision、以实际来源只读构建 `canvas`，创建独立新会话并绑定 `focus.active_plan={"trip_id","revision"}`、`focus.last_canvas`、`result_refs=[{"kind":"trip","id","revision"}]` 与续编基线 `focus["trip_resume_baseline"]={"trip_id","revision","plan":TripPlan}`（供“另存为新计划”恢复原计划，**待用户知悉**）；`title` 缺省时使用计划标题；计划不存在 404、数据无效 422、非法 UUID 422。正式前端仅在用户主动点击“继续规划/续编”时调用，不自动恢复旧会话规划状态。后续消息/工具沿用该绑定，修改计划后同步新 revision/canvas；“更新原计划”保存成功后刷新该基线为最近保存内容。
- **正式前端接入语义（待用户知悉）**：新增 `services/trips.ts`/`trips/ServerTrips.tsx` 等正式入口组件复用已验收 C 版 DOM/样式与 `trips.css`（离线 `Trips-*.html` 与截图基准不变）。正式模式“保存计划”由占位改为真实保存：`DRAFT` 新计划直接保存并更新为“已保存”；已保存或修改后的 `DRAFT(revision>1)` 或续编计划点击保存弹出沿用离线 `LibraryDialog` 文案/样式的“保存行程”对话框（“更新原计划”/“另存为新计划”）。“更新原计划”保存当前绑定原计划（同 ID，DRAFT→SAVED，递增 revision，并刷新续编基线）；“另存为新计划”调用 `copy_trip`（带 `conversation_id` 与 `restore_original=true`）复制当前修订为独立 `DRAFT` 副本并切换当前会话绑定到副本，同时服务端将原计划内容/状态恢复为续编基线快照（画布编辑仍沿用单一修改/PATCH 路径；原计划 revision 因条件更新递增但不保留修改期间内容；本系统不提供草案版本回退）。409 版本冲突显示最新版本并提供“加载最新版本”后重试；失败保留提示可重试；重复点击已保存不产生额外写入。复制不携订单；删除需二次确认且不删除乘车人/订单；管理行程的重命名/复制/删除复用离线对话框文案与样式；重命名/保存名称输入上限与后端一致为 200 字符。分类口径：DRAFT=规划中；SAVED 且末段结束日期<服务器当天=已结束；SAVED 且首段出发日≤当天≤末段结束日=进行中（当天出发显示“今天出发”，此前出发显示“进行中”）；其余 SAVED=待出发。待出发/进行中行程横幅与卡片不显示负倒计时；横幅倒计时与自动收起基于服务器 `today` 与最近待出发/进行中计划计算；详情复用 `ServerPlanner` 票面/经停（`stops=null` 明示经停信息不可用）/时间线与城市停留，并展示乘车人、分段费用、合计、人均、预算与“暂未关联模拟订单”；正式旅行足迹在 #27 无订单票据时如实展示空态（票据足迹联动留待后续票）。

## W10 #28 实现补充（订单只读接口与模拟购票确认结果，待用户知悉）

以下为 `#28` 模拟购票与订单中心的向后兼容实现补充；既有接口、错误体与事件契约保持不变，**新增只读字段/行为尚未获得用户明确确认，特此标明待用户知悉**：

- **只读订单 REST（无写接口）**：
  - `GET /api/orders`：可选查询参数 `q`（≤200 字符，搜索订单号、标题、路线城市、乘车人、办理时计划标题）、`status`（`ISSUED`/`PARTIALLY_REFUNDED`/`REFUNDED`/`COMPLETED`，非法返回 422）、`departure_date`（`YYYY-MM-DD`，按最早出发日期过滤，非法 422）、`trip_id`（UUID，关联当前计划，非法 422）。返回 `{"items":[...]}`，按 `created_at` 降序、`id` 降序；摘要字段（严格 `extra="forbid"`）：`order_id`、`order_number`、`status`、`created_at`、`trip_id`（可空，计划删除后为 `null`）、`title`（由票据快照推导，如 `武汉 ⇄ 上海`）、`route_cities`、`departure_date`、`end_date`、`passenger_names`、`ticket_count`、`total_amount_fen`；空结果为成功空列表。订单状态由票据计算：排除 `CHANGED` 旧票；全部退票 `REFUNDED`；无退票且均完成 `COMPLETED`；其余有退票 `PARTIALLY_REFUNDED`；否则 `ISSUED`。
  - `GET /api/orders/{id}`：返回订单摘要字段 + `tickets`（按段/区间/乘车人排序的票据快照记录，含 `ticket_id`、订单/乘车人、显示名、状态、价格、出票时间、替换票 ID、原计划 ID/标题、段/区间位置、车次/车型、起讫站快照、完整到发时区时间、席别、来源、查询时间）+ `history`（按时间升序的 `order_events` 记录：`event_id`、`order_id`、`operation_id`、`event_type`、`ticket_ids`、`amount_fen`、`created_at`）。订单不存在 404，数据损坏 422 `ORDER_INVALID`，数据库不可用 503 `DATA_SOURCE_UNAVAILABLE`。
  - `GET /api/orders/{id}/events`：返回 `{"items":[...]}` 操作历史；订单不存在 404。
  - **禁止绕过对话直接写交易**：`/api/orders` 不提供任何 `POST`/`PATCH`/`DELETE` 写接口（命中通用 404 且不产生订单、票、库存或事件变更）；购票确认仅通过对话统一标准执行路径中的后端确认处理器完成。所有订单/历史响应直接读取数据库真实记录与快照，不伪造。
- **模拟购票确认语义（对话内，不新增提交交易工具/接口）**：用户明确确认且存在当前会话 `PENDING` 购票操作时，标准执行路径内的后端确认处理器先执行外部复核（读取当前计划 revision、乘车人、报价、价格、余量、来源；在线来源仅调用只读查询复核且绝不修改在线/本地库存；复核在短写事务之前完成且不持有 SQLite 写事务），再进入短写事务条件校验操作 ID、状态、有效期、版本、目标票与金额：`PENDING→CONFIRMED` 仅一次成功（并发只有一个赢家），本地模拟来源的区间按 `remaining IS NOT NULL AND remaining >= passenger_count` 条件扣减（每个乘车区间对应 service+seat 扣 passenger_count），原子创建 1 笔订单、每人每乘车区间 1 张 `ISSUED` 票（不可变快照）、1 条 `BOOKING_ISSUED` 汇总事件并更新 `pending_operations.result` 与 `SUCCEEDED`。失败整体回滚且另记 `FAILED`/相应终态与脱敏结果，不留半成品；终态记录（`_mark_terminal`/`mark_pending_terminal`）使用 `WHERE status='PENDING'` 条件更新且只允许一次成功写入，重复/并发调用不覆盖既有终态；异常仅记录脱敏日志（异常类型与操作 ID，不含敏感消息或栈），捕获后先按操作 ID 核实实际状态（已提交成功则返回真实订单，未核实不宣称“已回滚”），再在独立短事务条件记录终态。重复确认同一操作 ID 返回同一订单/票，不重复扣库存或新建记录，且 `result_refs` 的 `order` 引用按 `kind+id` 幂等去重；过期确认置 `EXPIRED` 不扣库存不建订单；计划 revision/乘车人/价格/余量/来源等关键条件变化置 `INVALIDATED`；用户取消/暂停置 `CANCELLED`；“确认，不过换成周一”等带修改确认置 `INVALIDATED` 且不执行原待办；模糊答复/询价/知识文本不能授权确认。操作结果未知可按操作 ID（`lookup_confirmation`/重复确认）或订单 REST 核对。确认事务提交后即使运行被取消（含断线取消），仍以已提交交易为准，同步持久化 `SUCCEEDED` 待办状态、订单结果与 `order` 引用；取消发生在执行前则不启动确认事务。
- **状态与 SSE**：确认处理器作为统一执行路径内的内部任务（事件 `tool=confirm_pending_operation`、`display_text=确认模拟购票`，并记录 `tool_executions` 轨迹），发出标准 `task.started`/`task.completed` 或 `task.failed` 后进入原回答流式生成与唯一终态；写保护（W07 分支 EDIT/REGENERATE/RETRY、`write_guard=true` 或 `allow_write_tools=false`）在确认前拒绝并返回 `WRITE_REPLAY_FORBIDDEN` 上下文，不执行确认也不消耗待办。`conversation_states.focus["working_memory"]["pending_operation"]` 同步待办状态，成功后追加 `result_refs` 的 `order` 引用；不覆盖 `last_canvas`/`active_plan`/`last_knowledge_qa`/`conversation_branches`/`planning_result_sets` 等无关键。订单查询工具/确认结果进入统一回答上下文供模型组织中文答复。
- **正式前端（待用户知悉）**：新增 `services/orders.ts`（严格解析、camelCase、可注入 `fetchImpl`、保留 `ApiError` 与 404/422/503 错误）、`studio/ServerOrders.tsx` 与 `studio/OrderCenter.tsx`：正式入口（http/https）订单中心复用已验收 `studio.css`/`.sx*` DOM、class、文案与布局，展示真实只读订单列表、搜索（订单号/城市/乘车人/标题）、全部/近期/历史筛选、加载/错误重试/空态、订单详情票据（乘车人显示名、日期、车次、站点、时间、席别、价格、来源、票状态）与真实操作记录；本票未交付退改，正式入口不显示任何退票/改签或直接购买/确认按钮，仅如实提示后续能力。离线 `Studio-2/3/4.html`、`Orders.tsx` 演示与既有截图基准原样保留。正式“我的行程”详情通过 `GET /api/orders?trip_id=` 只读查询关联订单，点击订单号跳转订单中心定位该订单；无订单仍显示“暂未关联模拟订单”。`main.tsx` 仅抽取订单条件渲染/焦点接线到独立组件与 hook，物理行数明显低于 500（≤490）。

## W11 #29 实现补充（按乘车人和区间模拟退票，待用户知悉）

以下为 `#29` 按乘车人和区间模拟退票新增/扩展的向后兼容协议与语义；既有订单只读接口、错误体、对话/SSE 与确认处理器契约保持兼容。新增端点、字段和行为**尚未获得用户明确确认，特此标明待用户知悉**：

- **新增只读退票试算 REST（仍然没有交易写接口）**：
  - `POST /api/orders/{order_id}/refund-estimate`：请求严格 `extra="forbid"`，仅 `{"ticket_ids":[uuid,...]}`（1～50 个且不重复，缺失/空/重复/非法 UUID/未知字段 422）。该接口为**只读试算**：不创建/替换待办、不写订单/票据/事件/库存或知识库，仅返回严格 `EstimateFeeData`（`order_id`、`action="REFUND"`、`items`、`total_fee_fen`、`total_refund_fen`、`fee_rule_version`、`fee_rule_source`、`segments`、`impact`、`reason_code`、`message`）。`items` 每项含 `ticket_id`、`fee_fen`、`refund_amount_fen`、`rule_version`、乘车人/段/区间/车次/站点/出发时间/席别/来源/票价及未知原因 `reason_code`/`message`；`segments` 按行程段列出全部目标票、票价/手续费/退款金额与中文摘要；`impact` 给出目标票集、订单状态变化、本地模拟库存返还条目（`service_id`/`candidate_id`/`seat_type`/`segment_position`/`leg_position`/`restore_count`）及在线来源仅快照、不修改在线库存、不产生真实支付说明。订单不存在 404 `ORDER_NOT_FOUND`；票据不属于订单/缺失/无效 422；数据损坏 422 `ORDER_INVALID`；依赖不可用 503。**退票不提供任何直接提交交易的 REST 写接口**（`POST/PATCH/DELETE /api/orders...` 仍被拒绝且不改数据）。
  - **规则来源版本与未知金额**：退票手续费只使用已核验的结构化规则 `12306-window-refund@2026-12-20#qa-5`，运行时绑定知识库中已启用且已核验的《售票窗口退票》版本 `2026-12-20` 第 5 个片段（问答 5），校验原文定位与内容 SHA-256；不使用原型演示 5% 假设，不硬编码未确认费率。知识文档缺失、未启用、未核验、失效或原文内容与核验版本不一致、条件不完整（如改签后车票）或发站开车后，试算返回 `fee_fen=null`/`refund_amount_fen=null`/`total_fee_fen=null`/`total_refund_fen=null` 及原因，不报确定金额；票据非 `ISSUED` 时同理返回 `TICKET_NOT_REFUNDABLE`。改签费用试算仍不在本票范围（`estimate_fee` 的 `CHANGE` 返回不可用且不报确定金额）。
- **退票报价与待办（对话内标准路径）**：`prepare_refund` 由标准执行路径确定性规划器派发（写入 `PENDING` `REFUND` 待办，`ToolMode.WRITE` 受写保护），逐票校验去重、非空、同订单、归属和 `ISSUED` 状态，校验规则版本与费用、本地模拟库存返还条件；同一事务将同会话旧 `PENDING` 置为 `INVALIDATED`（`SUPERSEDED`）并写入新待办（固定 `expected_revision=1`、10 分钟有效，注入时钟）。`QuoteData` 向后兼容新增 `order_id`、`order_number`、`fee_rule_version`、`fee_rule_source`、`refund_items`、`refund_segments`、`refund_impact`；`quote_type="REFUND"` 时 `targets` 为目标票 ID、`fee_fen` 为手续费合计、`total_amount_fen` 为应退合计（`ticket_ids × 票面价格 − 手续费`），`tickets` 为所选票快照、`passengers` 为所选乘客、`impact` 兼容字段摘要指向退款影响，`plan_id` 可空指向原计划（仅展示，不约束退票）。待办 `quote` 使用严格 `RefundQuote` JSON（包含逐票价格/手续费/应退、规则版本与来源、分段落、影响、评估时间）；不写订单/票据/事件/库存。规则不可用、票据非 `ISSUED`、跨单、条件不完整或参数非法时拒绝且不生成待办。
- **确认执行（复用统一确认处理器，无模型提交工具）**：本轮语义为纯确认（含“确认退票”“确认模拟退票”“确认，就按这个办”等）且当前会话存在 `PENDING` 退票待办时，统一标准执行路径内的后端确认处理器按待办类型分派退票执行（内部任务仍为 `confirm_pending_operation`，退票事件显示文案 `确认模拟退票`；购票保持 `确认模拟购票`）。外部复核先于短写事务：核对订单/目标票存在且均属同订单、票态仍为 `ISSUED`、票据快照/价格/票面字段与报价一致、规则版本仍已核验、按当前时钟重算手续费/应退与报价一致、本地模拟库存可条件返还。短写事务按操作 ID/状态/有效期条件 `PENDING→CONFIRMED`（并发唯一赢家），条件将指定 `ISSUED` 票更新为 `REFUNDED`（逐票 `WHERE status='ISSUED'`），对来源为 `LOCAL_SIMULATED` 的目标票按 `(service_id, seat_type)` 汇总条件返还本地模拟库存（`remaining IS NOT NULL AND remaining + restore_count <= capacity`；在线来源仅票据快照，不修改任何在线/本地库存），写入**恰好一条** `REFUND_SUCCEEDED` 汇总事件（`ticket_ids` 为目标票、`amount_fen` 为应退合计即票面价格减手续费），更新待办 `result`（含 `fee_fen`、`rule_version`、`total_amount_fen=应退合计`）与 `SUCCEEDED` 并一次提交；订单状态在订单读取时从票据实时重算为 `PARTIALLY_REFUNDED` 或 `REFUNDED`（不新增持久化列）。
  - **失败/边界语义与购票一致**：失败整体回滚并另行条件记录 `FAILED`（不覆盖既有终态、不无根据宣称已回滚）；异常仅记录脱敏日志（异常类型与操作 ID，不含消息/栈），先按操作 ID 复核实际状态（提交后异常返回真实成功，不重复办理）；同一操作 ID 重复确认幂等返回同一结果且不重复退票/返还库存/写事件；过期确认置 `EXPIRED`；用户取消/暂停置 `CANCELLED`；带修改确认（如“确认退票，不过换成周一”）置 `INVALIDATED` 不执行原待办；改价（票据价格/快照变化）、跨档降费（时间跨费率档）、规则版本不可用/变化、票据已非 `ISSUED`（含已被其他待办先退的终态票）或库存返还条件变化置 `INVALIDATED` 且不部分写入；两个不同待办针对同一票时先提交者成功、后提交者因票态变化 `INVALIDATED`。在线来源退票不发起在线调用也不写库存。
  - **状态同步与计划独立**：`conversation_states.focus["working_memory"]["pending_operation"]` 同步 `operation_type="REFUND"`、状态、目标票与报价摘要（含 `order_id`、`order_number`、`fee_rule_version`、`fee_rule_source`、`impact_summary`、`sources`、`segment_positions`），成功后追加/去重 `result_refs` 的 `order` 引用；确认提交后即使运行被取消仍同步已成功状态/结果/引用。修改或删除原计划不会失效退票待办、不会抹去退款历史或改变已固化票面；计划删除仅将订单 `trip_id` 置空。写保护（分支 EDIT/REGENERATE/RETRY、`write_guard=true` 或 `allow_write_tools=false`）在确认前拒绝且不消耗待办。
  - **确定性意图/目标解析（待用户知悉）**：“只退小王的返程要多少钱”只派发只读 `estimate_fee`（不建待办）；“退小王的返程票”“退小王的票”“退所有人的返程票”“退本人的去程票”派发 `prepare_refund`；同站换乘按所选乘车人+行程段涉及全部区间票；支持显式“申请退票 订单号 <订单号> 车票 <票号...>”逐票选择；未知乘车人、歧义订单、歧义/不存在段位（如“只退中间那段”“只退第3段”、城市到城市不匹配）不派发并交由回答澄清；默认多订单歧义时仅当会话结果引用明确指向其中一单才确定；“确认退票/确认模拟退票”识别为 `CONFIRM`（“确认退票，不过换成周一”置 `confirmation_invalidated`），“先不退票/不要退票/不退了”识别为 `CANCEL`；“查看已退票的订单/确认订单状态”仍为 `QUERY_ORDER` 不触发退票/确认；改签试算不派发退票任务且不报确定金额。
- **正式前端订单中心退票入口（待用户知悉）**：新增 `services/refundProtocol.ts`/`services/refunds.ts`（严格解析只读试算与待确认退票报价、拒绝未知/缺失/损坏字段，`fetchImpl` 可注入，保留 `ApiError` 与 404/422/503 错误）、`studio/refundModel.ts`（可 Vitest 覆盖的选票/分组/试算可提交性/确认门控纯逻辑）、`studio/ServerOrderRefund.tsx`。正式订单中心在既有 `.sx*` DOM/样式内提供逐票复选框与“选择本段/取消本段”（按乘车人+行程段整段选择，换乘段包含全部区间票）、先调用只读 `POST /api/orders/{id}/refund-estimate` 展示逐票手续费/应退、分段落、规则版本/来源、影响与未知金额提示；可提交时调用 `POST /api/conversations` 新建独立退票会话并经标准 `POST /api/conversations/{id}/messages` 提交确定的订单号与票号列表生成待确认退票报价（不绕过对话/确认处理器直接写交易，不调用任何订单写接口）；随后要求输入精确文字“确认退票”才启用“发送确认”，同样经会话消息标准路径交给后端确认处理器，或发送“取消”取消待办；处理中/错误/禁用/无票状态明确提示，办理成功后刷新列表与详情并保留反馈。离线 `Orders.tsx`、`Studio-2/3/4.html` 与既有截图基准原样保留；`main.tsx` 行数未增加（仍 ≤490）。
