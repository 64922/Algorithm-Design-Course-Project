# 在线铁路查询接入与数据源切换验证记录（W08 / Issue #14）

本文件记录 `#14`（[T13] 在线查询接入与数据源切换）的实现范围、架构、逐条验收证据、脱敏回放、真实命令结果、未测项与待用户确认项。默认测试不访问外部网络、不调用真实极速数据/DeepSeek 服务、不消耗外部额度；所有在线响应均来自 `backend/tests/fixtures/railway/` 的脱敏文档样本或由 W01 live 脱敏摘要重建的回放样本，凭据仅使用测试假值并断言不进入日志/响应/错误。

- 分支：`codex/w08-t13`（起点 `27662b1`，集成分支 `codex/railmind-integration`）
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w08-t13`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）
- 未新增数据库表/列或迁移（head 继续 `0006_tool_executions`）；未修改前端；未新增第二套执行路径或规划算法；未修改/关闭 GitHub issue、未 push、未合并 main。
- 共享文件（`agent/tool_registry.py`、`agent/tool_stage.py`、`agent/manager.py`、`agent/tool_state_records.py`、`agent/tool_context.py`、`planning/service.py`、`core/config.py`）改动保持最小；新增逻辑集中在独立模块以支持与 #24 合并。

## 1. 实现范围与模块

| 文件 | 职责 |
| --- | --- |
| `backend/app/core/config.py` | `railway_api_key` 支持 `RAILWAY_API_KEY` 与 `RAILWAY_JISU_APPKEY`（并兼容 `JISU_API_KEY`/`JISU_APPKEY`，空占位不遮蔽非空别名）；新增 `railway_timeout_seconds`（默认 8，>0 且 ≤60）与 `railway_jisu_base_url`（默认官方，http/https 校验）；SecretStr 不泄露值 |
| `backend/app/railway/enums.py` | `DataSource` 新增 `ONLINE_JISU`，保留 `LOCAL_SIMULATED` |
| `backend/app/railway/online_errors.py` | 脱敏 `OnlineRailwayError`、错误分类（业务码/HTTP/超时/网络/畸形/响应超限/取消/空数据）、有界脱敏 `failed_query` 参数 |
| `backend/app/railway/online_client.py` | 极速数据官方 `/train/ticket`、`/train/line` 只读 GET 客户端：从请求开始计算的整体时限（跨连接/响应头/流式分块检查，慢速滴流总耗时超限中止并映射超时）、2,000,000 字节流式上限、请求前与流式读取中取消检查并关闭响应、不自动重试、响应解析与脱敏；抑制 `httpx`/`httpcore` URL 日志 |
| `backend/app/railway/online_mapping.py` | 脱敏响应到标准 `Train`/`SeatOffer`/`TrainStop`/`StationInfo` 的纯函数映射：站码/站名映射本地目录与未知站确定性 UUID/占位码、Asia/Shanghai→UTC、耗时与跨日回退、金额元→分、7 类席别、余票语义、经停顺序与 `day_offset` 推断、稳定候选 ID |
| `backend/app/railway/online_cache.py` | 进程内线程安全有界 LRU+TTL 缓存（默认 256 项/30 分钟，可注入时钟），保存候选查询上下文与标准化快照 |
| `backend/app/railway/online_gateway.py` | 组合客户端/映射/缓存：搜索并缓存候选、详情/经停调 `/train/line`（基线人数 1；`stops()` 对缓存候选读取在线经停，缺失/无数据返回 `null`，取消/失败不写缓存）、余票刷新用原查询参数重调 `/train/ticket` 按车次+站码匹配刷新 |
| `backend/app/railway/online_service.py` | 在线工具服务：复用本地站点解析与标准查询契约、按来源过滤车型/席别/时间窗、统一错误信封、规划窗口查询（上海业务日最多 3 天） |
| `backend/app/railway/local_service.py` | 从原 `service.py` 拆出的本地模拟查询实现，行为保持不变（避免单文件超 500 行） |
| `backend/app/railway/service.py` | `RailwayQueryService` 门面：`resolve_station` 始终本地目录；`search_trains`/`get_train_details`/`check_availability`/`find_trains_between` 按显式有效来源分发本地或在线，`stops_for` 支持在线来源走 `/train/line`（失败/缺失 `null`，本地锁定区间回退本地真实经停），新增可选 `online_client`/`settings` 注入与取消/故障观察回调 |
| `backend/app/planning/source_support.py` | 规划查询来源包装、来源一致的覆盖说明与免责声明（本地默认文案逐字保持） |
| `backend/app/planning/service.py` | `PlanningService.plan_trip` 按有效来源调用同一查询服务/在线网关，失败经 `CandidateCollector` 标记 `DATA_UNAVAILABLE` 待核实，不判无票；输出与推荐来源一致 |
| `backend/app/planning/recommendation.py`、`recommendation_core.py` | 推荐免责声明/说明支持来源参数；本地默认文案不变 |
| `backend/app/agent/railway_source_stage.py` | 确定性来源阶段：解析会话有效来源；仅在后端按用户原话精确识别同意模拟（须“本地模拟/模拟/同意切换”且不含在线偏好/拒绝词）、拒绝/否定（优先）与单独“重试”（不误判拒绝，保持在线按 `failed_query` 只读重试在线）；在线失败写入 `pending_switch` 记录与上下文引导；`failed_query` 校验与同意本地重跑/重试在线任务注入；共享 `context_source` 供工具 handler 复用 |
| `backend/app/agent/tool_registry.py` | `AgentContext` 新增可选 `railway_source`、`cancel_check`、`railway_failures`；注入在线客户端；工具 handler 按上下文来源调用；`plan_trip` 传递来源/取消/观察回调 |
| `backend/app/agent/tool_stage.py` | 单轮来源准备、恢复任务注入、在线失败状态收集、来源引导写入同源工具上下文；成功/取消语义不变 |
| `backend/app/agent/tool_context.py` | 工具结果 JSON 增加可选 `railway_source` 引导字段（仍为同一合法 JSON 段，兼容既有解析） |
| `backend/app/agent/tool_state_records.py`、`manager.py` | `focus_updates` 透传至既有 `persist_assistant_message`/`apply_tool_records_to_focus`，仅成功完成持久化 `focus["railway_source"]` |
| `backend/tests/fixtures/railway/*.json` | 脱敏回放样本：官方文档 ticket/line 样本、W01 live 脱敏摘要派生的 G2368 ticket/line 回放、错误码响应、合法空结果；无任何真实凭据 |
| `backend/tests/online_railway_support.py`、`test_online_railway_{mapping,client,service,source_switch,source_tools}.py` | 40 项新增离线测试：映射、客户端界限/取消/脱敏、余票/缓存/规划、工具/API 来源切换与授权降级、规划工具失败与库存不变量 |

### 1.1 配置、能力与默认策略

- `Settings.railway_api_key` 接受 `RAILWAY_JISU_APPKEY`（优先）/`JISU_API_KEY`/`JISU_APPKEY`/`RAILWAY_API_KEY`；`.env` 中空占位值不遮蔽其他非空别名。`railway_timeout_seconds` 默认 `8`（`0 < x <= 60`，拒绝 NaN/Inf）；`railway_jisu_base_url` 默认 `https://api.jisuapi.com` 并去除末尾斜杠。
- `GET /api/health` 能力键集合保持 5 项；未配置凭据时 `railway_query` 仍为 `{"available": false, "reason": "未配置 RAILWAY_API_KEY"}`（现有测试断言保持），配置凭据后为 `{"available": true, "reason": null}`；health 不包含凭据值或路径。
- 无凭据：`ToolRegistry.online_railway_configured=false`，新会话默认 `LOCAL_SIMULATED`，后续始终本地模拟；`resolve_station` 始终本地目录并输出 `LOCAL_SIMULATED`。在线能力明确不可用，不是故障降级。
- 有凭据：新会话默认 `ONLINE_JISU`；会话内 `focus["railway_source"].mode=SIMULATED` 后该会话后续轮次继续 `LOCAL_SIMULATED`；新会话不继承旧会话切换（重新默认在线）。

### 1.2 在线标准化规则（按 W01 验证结论）

- **站点**：在线结果站码命中本地目录则复用本地 `StationInfo`；站码缺失按站名精确映射本地目录；仍未知时使用确定性 UUIDv5 与占位代码（`JS` + 4 位十六进制，明确为占位，不是真实站码）或保留在线提供的未知站码，城市为 `未知`，不编造实际字段。
- **时间与跨日**：业务日期按 `Asia/Shanghai` 解释，出发/到达转换为 UTC；耗时优先 `costtime`（兼容 `5小时24分`、`06:40`、`21` 分钟），`costtime` 缺失时按到发时刻回退，到达时刻早于出发时刻视为次日。
- **金额**：元字符串/数字转整数分（四舍五入到分）；缺失、`-`、`--`、空串、`0`/`<=0` 保持 `null`，不填 0。
- **席别**：映射 7 类 `SeatType`（商务/一等/二等/软卧/硬卧/硬座/无座）；`num*` 为 `-`/`--`/`----` 视为无此席别跳过；缺失余票字段保持 `UNKNOWN`/`remaining=null`。
- **余票/多人**：数字 → `remaining=n`，`n >= 人数` 为 `AVAILABLE` 否则 `INSUFFICIENT`；`无` → `remaining=0`、`INSUFFICIENT`；`有`/`充足` 无具体张数 → `remaining=null`、`UNKNOWN`（按 #14 契约不当作可用，即使 1 人）；空/异常 → `UNKNOWN`。无票为 `SUCCESS` 中席别 `INSUFFICIENT`；空结果/上游 `203` 无信息为 `NO_RESULT`（`items=[]`/`data=null`）不报故障。
- **经停**：`/train/line` 有序站按 `sequenceno` 排序，`sequence` 归一为 1..n；`station_code` 仅使用接口字段、缺失保持 `null`（不按名称补造）；`day_offset` 按业务日与到发时刻顺序推断（时刻回退则 +1 天）；到发时刻换算 UTC，缺失（`-`/`--`/`----`/空/非法）保持 `null`；无数据/203/空列表时 `stops=null`。
- **候选 ID 与缓存**：`uuid5(URL, "railmind:online:jisu:<车次>:<发站码>:<到站码>:<yyyymmdd>:<HH:MM>")`，跨查询稳定；有界 LRU+TTL 缓存保存原查询起讫文本、日期、车次与原始站码/站名，`get_train_details` 调 `/train/line`（详情按 `required_passengers=1` 基线），`check_availability` 用原查询参数重调 `/train/ticket` 按车次+站码匹配刷新价格/余票/来源/查询时间；缓存未命中返回 `NO_RESULT`（错误码 `ONLINE_CACHE_MISS`，中文提示重新查询），不伪造。缓存仅单进程内存、不落库。

### 1.3 调用界限、取消与安全

- 每请求 `timeout=railway_timeout_seconds`（默认 8 秒），httpx 默认不重试；同时以单调时钟从请求开始计算**整体 deadline**，在连接前、响应头后、每个流式分块读取前后检查，慢速滴流累计耗时超限立即中止并关闭响应、映射 `RAILWAY_TIMEOUT`（不无限读取）；不使用自动重试。
- 流式读取累计响应字节，超过 2,000,000 字节立即中止并关闭响应，返回 `RAILWAY_RESPONSE_TOO_LARGE`；不读取无限响应。
- 取消：`AgentContext.cancel_check` 绑定本轮 `cancel_event.is_set`；请求发出前检查，流式读取每个数据块间检查，取消时抛出 `RAILWAY_CANCELLED` 并由上下文管理器关闭响应（不再读取剩余字节、不写候选缓存、不返回成功）；工具层返回 `FAILED`/`RAILWAY_CANCELLED` 安全结果，不落为成功；调度器取消后仍走既有 `task.cancelled`/`run.cancelled` 唯一终态，不提交来源状态。
- 只读：仅调用 `GET /train/ticket` 与 `GET /train/line`，不调用任何写库存/订单接口，不消耗真实库存；本地模拟库存表仅被读取。
- 密钥：仅从后端配置读取并作为请求查询参数发送；错误/日志只含固定中文消息、错误码/类别与异常类名（客户端内部捕获异常不拼接原始文本）；`httpx`/`httpcore` 日志级别设为 WARNING 防止 URL 中凭据进入日志；测试断言假凭据不出现在 SSE 事件、REST 响应、模型上下文、日志与状态 JSON 中。

### 1.4 故障后授权降级

- 在线失败（超时/凭据/额度/限流/维护/服务故障/网络/畸形/请求非法等；不含取消、`NO_RESULT`/空结果）时，本轮不返回模拟数据，工具返回 `UNAVAILABLE`/`FAILED` 脱敏错误；`plan_trip` 将失败查询记为 `coverage_gaps` 的 `DATA_UNAVAILABLE`（`UNVERIFIED`）待核实，不判无票。
- 工具上下文中的 `railway_source` 引导模型说明在线失败、保留旧结果并询问用户是否重试或切换本地模拟；不会自动切换。成功后持久化 `conversation_states.focus["railway_source"]`：
  `{"mode":"ONLINE","pending_switch":true,"last_error_code":...,"last_error_category":...,"failed_query":{"tool":"search_trains",...有界脱敏只读参数},"updated_at":iso}`；`plan_trip` 失败无单一查询参数时不含 `failed_query`。
- 下一轮仅在存在 `pending_switch` 时由后端按用户原话确定性识别（否定优先）：
  - **同意**（必须明确“本地模拟/模拟/同意切换”，如“同意，切换到本地模拟数据”“用模拟数据”；“切换到在线/改用在线/继续在线”与仅“同意”不算同意）：切换 `LOCAL_SIMULATED`，持久 `mode=SIMULATED,pending_switch=false`；若保存了 `failed_query`（`search_trains`/`get_train_details`/`check_availability`）且本轮 planner 未产生同工具任务，自动注入只读任务以本地模拟重跑并标明 `LOCAL_SIMULATED`。
  - **拒绝**（“不同意/拒绝/不用模拟/不要模拟/不用/不切换/继续在线/保留在线”等）：清除 `pending_switch`、保持 `ONLINE_JISU`，不运行模拟查询，保留旧结果，提示可重试在线。
  - **重试**（“重试/再试一次/重新查询”等，单独出现不按拒绝处理）：保持/恢复 `ONLINE_JISU`，不切换模拟；若保存了 `failed_query` 则自动注入同工具任务按在线来源只读重跑（成功清除 `pending_switch`/`failed_query`；失败保持在线并重新写入 `pending_switch`，绝不自动切模拟）。
  - 未表态或非明确同意/拒绝/重试：保持原状态与 `pending_switch`，不自动切换。
- 旧结果/旧计划保留（不覆盖既有 `session_memory`/`result_refs`/`last_semantic_parse`）；模型/文档/工具参数不能授权切换；新会话不继承切换；取消/失败不持久化该状态。

## 2. 逐条验收证据

| Issue #14 验收标准 | 实现与自动化证据 |
| --- | --- |
| 按 W01 验证结论接入极速官方作为在线铁路服务（`ONLINE_JISU`），共用既有标准化查询契约（`resolve_station` 保持本地目录） | `test_online_railway_mapping.py::test_ticket_live_derived_replay_maps_station_codes_time_utc_price_and_seats`、`test_documented_ticket_sample_maps_missing_prices_and_unsold_dash_semantics`、`test_online_search_missing_fields_stay_unknown_and_unknown_station_is_deterministic`、`test_cross_day_arrival_prefers_costtime_and_falls_back_to_time_order`、`test_get_details_uses_cached_candidate_calls_line_and_missing_codes_stay_null`、`test_details_line_no_data_keeps_stops_null_and_cross_day_stops_infer_offset`；`test_online_railway_service.py::test_check_availability_refreshes_from_original_ticket_query_and_clock`、`test_planning_online_uses_same_standardized_search_and_marks_online_source`；`test_online_railway_source_switch.py::test_online_success_via_messages_marks_online_source_and_no_secret_leak`（`resolve_station` 仍本地目录，`LOCAL_SIMULATED` 默认输出） |
| 站码、时区、经停、金额与来源时效同本地契约一致，缺失保持未知 | 上述映射/详情/余票/规划测试覆盖 HKN/AOH 等真实站码、缺失站码按站名映射、未知站确定性 UUID/占位码、上海时区到 UTC、`costtime` 与跨日回退、元→分与缺失 null、7 类席别、`有/无/-` 语义、缺失经停 null、经停无站码 null、`queried_at` 注入时钟、`source=ONLINE_JISU` |
| 区分超时、凭据、额度、无票、空结果 | `test_online_railway_client.py::test_jisu_business_errors_are_classified_without_leaking_secret`（101/102/103/104/105/106/107/108/201/202）、`test_timeout_and_network_errors_retryable_once_without_retry`、`test_http_status_and_malformed_json_are_classified`、`test_response_size_limit_aborts_stream_and_closes`、`test_no_data_and_empty_results_are_no_result_not_fault`、`test_online_not_configured_is_explicit_not_configured`；`test_online_railway_mapping.py` 中 `无`→`INSUFFICIENT`、`有`→`UNKNOWN`、`-` 跳过、文档示例无票；`test_online_railway_service.py::test_availability_refresh_propagates_failure_and_missing_train_is_no_result` |
| 故障后经用户明确同意才切换到模拟数据，拒绝保留原结果 | `test_online_railway_source_switch.py::test_detect_source_decision_respects_negation_and_explicit_consent`、`test_failure_sets_pending_switch_keeps_old_results_and_refusal_stays_online`（成功结果保留、失败写 `pending_switch/failed_query`、引导询问、拒绝无需模拟/在线调用、清除 `pending_switch`）、`test_agreement_switches_reruns_failed_query_locally_and_new_conversation_isolated`（同意后本地重跑 `failed_query` 标 `LOCAL_SIMULATED`、后续会话继续模拟、新会话默认在线隔离）、`test_planning_tool_online_failure_records_pending_switch_via_tool_stage`（规划在线失败标记待核实并记录 `pending_switch`）、`test_plan_trip_tool_handler_uses_context_source_and_records_online_failure` |
| 外部调用有界限、可取消，不消耗真实库存，不在日志或浏览器返回密钥 | `test_online_railway_client.py::test_timeout_and_network_errors_retryable_once_without_retry`（无重试仅 1 次请求）、`test_response_size_limit_aborts_stream_and_closes`（超限中止并关闭）、`test_cancel_before_request_makes_no_call_and_returns_safe_failed`、`test_cancel_mid_stream_stops_iteration_and_closes_response`；`test_online_railway_source_switch.py::test_tool_handler_respects_context_source_cancel_and_never_mutates_inventory`（AgentContext 取消检查、在线只读 GET、本地库存总和前后不变）、`test_online_success_via_messages_marks_online_source_and_no_secret_leak`（SSE/响应/模型上下文/状态/日志无假凭据/堆栈）；`test_online_railway_service.py::test_candidate_cache_is_bounded_lru_and_ttl_injectable`、`test_cache_ttl_expiry_forces_requery_message`（有界缓存/TTL） |
| 以脱敏响应回放测试正常和异常分支，真实服务另行记录；均不合格时明确标记在线能力不可用 | 全部新增测试使用 `backend/tests/fixtures/railway/` 样本与 `httpx.MockTransport`；`test_online_railway_mapping.py::test_ticket_live_derived_replay_...` 阻断 socket 连接；`test_online_railway_source_switch.py::test_health_reports_online_railway_from_jisu_appkey_without_leaking_key`（无凭据 `railway_query` 不可用 + reason，保持本地模拟）；真实服务未在默认回归调用（W01 已有 5 路线 live 验证记录，见 `docs/railway-data-source-validation.md` 第 4.4 节） |
| 以用户可观察结果/可复现实验验证，补充自动化用例；使用 railmind 独立环境运行检查；默认不消耗额度；提交验证记录、失败原因和未测项 | 本文件；新增测试通过 FastAPI TestClient/SSE/会话状态/受控模型上下文断言用户可观察结果；命令结果见第 3 节；真实执行未调用外部服务；未改前端故未跑前端构建/视觉回归 |

## 3. 脱敏回放样本与说明

- `backend/tests/fixtures/railway/jisu_ticket_documented_sample.json`、`jisu_line_documented_sample.json`：取自 `experiments/railway/fixtures/samples/` 官方文档示例（`DOCUMENTED_OFFICIAL_SAMPLE`，非实时、无凭据）。
- `jisu_ticket_live_derived_sample.json`、`jisu_line_live_derived_sample.json`：依据 `experiments/railway/fixtures/live_verified_jisu_2026-12-20.json` 的 W01 脱敏 live 摘要重建的 `result.list[]` 回放样本（标记 `DESENSITIZED_REPLAY_DERIVED_FROM_W01_SUMMARY`）：G2368 汉口 HKN→上海虹桥 AOH、07:38–13:02、`costtime="5小时24分"`、价格/余票文本（商务 1145 元/5、一等 593 元/11、二等 371 元/`有`、无座 371 元/`有`）、12 个有序经停（无站码，`arrivaltime="----"`）。不含任何凭据，不代表实时余票或开行承诺。
- `jisu_error_responses.json`：按官方文档错误码（101～108、201～203）构造的脱敏回放响应。
- `jisu_empty_samples.json`：`status=0` 但 `result.list=[]` / `result=[]` 的合法空结果。
- 测试中的假凭据常量 `unit-test-secret-appkey-9271` 仅用于断言密钥不出现在错误/日志/响应/状态中，不是任何真实凭据；仓库与 fixtures 不含真实 `.env` 或 appkey。

## 4. 真实检查命令与结果

以下命令均使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；后端命令工作目录 `backend`，实验回归工作目录仓库根目录。

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 190 source files`（合并 #24 与审查修复复验；原 #14 分支记录为 180） |
| `python -m pytest -q tests/test_online_railway_mapping.py tests/test_online_railway_client.py tests/test_online_railway_service.py tests/test_online_railway_source_switch.py tests/test_online_railway_source_tools.py tests/test_config.py tests/test_health.py tests/test_capabilities.py tests/test_lockfile.py` | `59 passed`（其中新增在线测试 40 项：mapping 6、client 19、service 7、source_switch 6、source_tools 2） |
| 既有回归定向：`pytest -q tests/test_config.py tests/test_health.py tests/test_capabilities.py tests/test_railway_resolve.py tests/test_railway_search.py tests/test_railway_details.py tests/test_railway_availability.py tests/test_railway_logging.py tests/test_planning_service.py tests/test_planning_recommendation.py tests/test_planning_recommendation_edges.py tests/test_tool_registry_graph.py tests/test_tool_planner.py tests/test_tool_bindings.py` | `96 passed` |
| `python -m pytest -q`（全量） | 见下方最终全量结果 |
| `ruff check --config backend/pyproject.toml experiments/railway` | `All checks passed!` |
| `pytest -q experiments/railway/tests` | `31 passed in 0.53s` |
| 真实物理行数检查（`(Get-Content $file).Count`，W08 范围 `backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 排除 `node_modules`/`dist`/`migrations`） | 全部 ≤500 行（最大 `frontend/src/main.tsx` 500；新增/拆分文件 `trip_plan_fields.py`、`modification_plan.py`、`canvas_protocol.py`、`manager_runtime.py`、`canvasProtocol.ts`、`canvasSnapshotView.ts`、`canvasTestFixtures.ts` 均 ≤500；仓库根扫描仅 `experiments/railway/tests` 两个 #12 既有测试文件为 597/560，未改动） |

### 全量结果

- 原先 #14 分支合并前记录：`python -m pytest -q`：`561 passed in 384.57s (0:06:24)`。
- 合并 #24 并完成 W08 审查修复后复验（详见 `docs/w08-review-fixes.md`）：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 190 source files`；W08 定向用例 `66 passed in 39.90s`；`python -m pytest -q` 最终 `587 passed in 392.02s (0:06:32)`（默认不触网、不调用真实 DeepSeek/在线铁路 API）。

## 5. 未测项

- **真实极速数据在线调用**：默认回归未调用真实服务、未使用本地 `.env` 真实凭据；真实服务只在 W01（#12）对 5 条路线做过 live 验证记录（见 `docs/railway-data-source-validation.md` 4.4 节：2026-12-20，10 次调用 ticket+line，`verified=true`，未购买付费套餐）。本次未重新执行 live 验证，未伪造本次结果。
- **真实 DeepSeek + 在线工具端到端对话**：使用 `ControlledModel`/受控语义服务与 `MockTransport`；真实模型对 `railway_source` 引导语与工具结果的遵循程度未实测。
- **跨日 `day` 字段真实语义**：W01 5 条路线样本未遇跨日车次；本次按契约实现“优先 `costtime`，回退到发时间跨日”并用回放/合成跨日记录验证，未用真实跨日车次验证上游 `day` 语义。
- **阿里云市场候选**：未接入（W01 未认证验证；本票按要求只接入 W01 已认证的极速数据官方 `ONLINE_JISU`）；其他候选无映射实现。
- **进程重启/多进程缓存**：候选缓存仅单进程内存，未测试重启持久化（本来不持久化）或多进程共享（单 Worker 本地应用）；重启/过期后按设计需重新查询。
- **前端来源标识与界面**：本票未修改前端源码；合并后的 `#24` 正式画布已由 `frontend/src/services/canvas.test.ts` 覆盖 `ONLINE_JISU` 解析与中文来源标签“在线查询”（`LOCAL_SIMULATED` 显示“本地模拟”），既有 `w08_plan_canvas.py` 仍使用本地模拟数据验证正式画布；未用真实在线凭据执行浏览器端到端。
- **`modify_trip`/#24 功能**：合并在 #24 实现；本票新增在线经停与 REST 来源一致/失败 503 回归测试（`test_w08_review_fixes.py`）。
- **真实进程取消中断在途 HTTP**：客户端与服务层取消关闭由单元测试（请求前/流式分块中关闭、取消后不写缓存）、整体时限慢流测试与工具层 AgentContext 取消检查覆盖；未启动真实网络流复演进程级取消。

## 6. 待用户确认项（新增契约/实现补充，待用户知悉）

以下为本票引入的向后兼容协议/实现补充，已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 标明“待用户知悉”，尚未获得用户明确确认：

1. `DataSource.ONLINE_JISU` 与现有铁路/规划输出（`source`、`Train.seat/leg`、`PlanningResult.source`、`SearchScope.source`、推荐免责声明）新增在线来源值；`resolve_station` 保持 `LOCAL_SIMULATED`。
2. `Settings` 新增/兼容配置：`RAILWAY_JISU_APPKEY`/`JISU_API_KEY`/`JISU_APPKEY` 与 `RAILWAY_API_KEY` 同源（空占位不遮蔽），新增 `railway_timeout_seconds`（默认 8，>0 且 ≤60）、`railway_jisu_base_url`（默认官方）；health `railway_query` 能力键/reason 文案保持现状。
3. 在线失败错误码集合（`RAILWAY_TIMEOUT`、`RAILWAY_NETWORK_ERROR`、`RAILWAY_AUTH_ERROR`、`RAILWAY_NOT_CONFIGURED`、`RAILWAY_QUOTA_EXHAUSTED`、`RAILWAY_RATE_LIMITED`、`RAILWAY_MAINTENANCE`、`RAILWAY_SERVICE_UNAVAILABLE`、`RAILWAY_INVALID_REQUEST`、`RAILWAY_MALFORMED_RESPONSE`、`RAILWAY_RESPONSE_TOO_LARGE`、`RAILWAY_CANCELLED`）及缓存未命中 `ONLINE_CACHE_MISS`（`NO_RESULT` + 提示重新查询）；`有/充足` 按契约保持 `UNKNOWN`/`remaining=null`（即使 1 人，与 W01 文档中 1 人 YES 的说明不同，按 #14 契约执行）；未知站使用确定性 UUID/`JSxxxx` 占位代码（城市 `未知`），非真实站码；在线整体时限跨连接/读取/分块执行，超时/取消关闭响应且取消不写缓存。
4. `conversation_states.focus["railway_source"]` 状态结构与 `pending_switch`/`failed_query`（含 `tool` 字段的扁平只读参数）语义、精确同意/拒绝/重试识别（裸“同意”/“切换到在线”不切换模拟，重试保持在线按 `failed_query` 只读在线重跑，失败不降级）、同意后自动本地重跑（`search_trains`/`get_train_details`/`check_availability`）、拒绝保留在线与原结果、新会话隔离；仅成功完成轮次持久化。REST `GET/PATCH /api/trips/{id}` 来源一致与在线经停/失败 503 语义见 `docs/api.md` 的 W08 补充（待用户知悉）。
5. 在线规划查询窗口按上海业务日最多 3 天（超出返回 `RAILWAY_INVALID_REQUEST` 并由规划标记待核实）；在线失败在 `plan_trip` 中以 `DATA_UNAVAILABLE` 待核实缺口表达而非工具失败；候选缓存单进程内存 256/30 分钟。
6. 未新增表/列/迁移；`focus["railway_source"]` 复用既有 JSON。

## 7. 与 #24 共享文件的合并注意点

- 共享文件改动点集中在：`tool_registry.py`（`AgentContext` 新字段、`ToolRegistry.__init__`/`create_default` 可选 `online_client`、plan_trip 传递来源/取消回调、3 个查询工具绑定）、`tool_stage.py`（来源准备/恢复任务/失败状态/上下文引导）、`tool_state_records.py`（`focus_updates`）、`manager.py`（`focus_updates` 透传）、`planning/service.py`（来源参数与 collector 局部化）、`tool_planner.py`（未修改，仅在 tool_stage 注入恢复任务）。
- 合并顺序按约定先 #24 后 #14：保留 #24 的 `modify_trip`/`plan_trip` 持久化与 `ToolStateRecords` 画布字段，同时保留本票的 `focus_updates`/`railway_source`/在线客户端参数与 `AgentContext` 字段；`plan_trip_handler` 与 `ToolStateRecords` 字段可能同处冲突，建议双方字段并存（`focus_updates` 与画布/计划字段互不覆盖，`apply_tool_records_to_focus` 先更新本票键再合并其他键）。
- 本票未改 `tool_planner.py`、`repository.py`、`models.py` 或迁移链；`repository.py` 无需改动即可通过 `ToolStateRecords.focus_updates` 持久化来源状态。
