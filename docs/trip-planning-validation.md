# 多人、多段行程与约束校验验证记录（W04 / Issue #15）

本票实现多人、多段行程领域模型、五名模拟成人幂等初始化与多段/换乘约束校验核心，供后续查询与规划（#14/#16）共用。未实现 W05 的 Pareto 多目标推荐/评分、R0～R3 实验、前端画布、在线数据源切换、订单与票务提交。

- 分支：`codex/w04-t14`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w04-t14`
- 起点：集成分支 `codex/railmind-integration` 的 `bdefb1c76756c14c949809f6d762f2dc9712069d`
- 依赖核对：GitHub #15 的 blocked_by 仅 #13（已关闭），无开放阻塞；未修改/关闭任何 issue，未合并或推送。
- 迁移：`0005_trips_passengers`（衔接 `0004_knowledge_base`）

## 1. 接口、数据模型与模块

### 1.1 数据库与迁移（`backend/migrations/versions/0005_trips_passengers.py`）

按 `docs/database.md` 契约创建五张表，未新增多余表或列，无契约扩展待确认项：

| 表 | 字段与约束 |
| --- | --- |
| `passengers` | `id`、`display_name`、`position`（唯一 `uq_passengers_position`，`CHECK position >= 0`）；仅存模拟显示名，不含证件/联系方式字段 |
| `trips` | `id`、`title`、`trip_type`、`status`、`budget_amount_fen`、`budget_scope`、`constraints`(JSON)、`preferences`(JSON)、`revision`、`created_at`、`updated_at`；`CHECK` 校验状态（`DRAFT`/`SAVED`）、类型（`ONE_WAY`/`ROUND_TRIP`/`MULTI_CITY`）、预算作用域合法、预算非负且金额/作用域成对、`revision >= 1` |
| `trip_segments` | `id`、`trip_id`(FK `CASCADE`)、`position`、`origin`(JSON)、`destination`(JSON)、`constraints`(JSON)；唯一 `(trip_id, position)`；`CHECK position BETWEEN 1 AND 4` |
| `trip_legs` | `id`、`segment_id`(FK `CASCADE`)、`position`、`service_snapshot`(JSON)、`seat_type`、`price_fen`、`source`；唯一 `(segment_id, position)`；`CHECK position BETWEEN 1 AND 2`、`price_fen IS NULL OR price_fen >= 0` |
| `trip_passengers` | 联合主键 `(trip_id, passenger_id)`；`trip_id` FK `trips.id` `CASCADE`，`passenger_id` FK `passengers.id` `RESTRICT`（删除计划只清理关联，不删除乘车人） |

实现补充说明已记录在 `docs/database.md`：`revision` 按契约位于 `trips`，段/区间随计划版本并发校验；硬预算存于 `budget_amount_fen`/`budget_scope`，偏好预算存于 `preferences` JSON；`origin`/`destination` 以 JSON 保留城市或指定车站结构（稳定站点 ID、站码、名称、城市）；`constraints` 以受校验 JSON 保存出发日期、时间窗、车型/席别、仅直达与最短主动停留要求。SQLite 表级 JSON 结构约束位于应用边界（Pydantic `extra="forbid"` 写入前与读取时校验）。

### 1.2 乘车人初始化与 REST（`backend/app/trips/seed.py`、`backend/app/api/passengers.py`）

- 五名模拟成人固定为 `本人、小王、小李、小张、小陈`，位置 1～5，使用确定性 UUID。`seed_passengers(session)` 只插入缺失位置，重复运行不覆盖已修改 `display_name`。
- 离线 CLI：`python -m app.trips.seed`（从 `backend` 运行）；`scripts/setup.ps1` 在迁移与模拟铁路种子后调用；FastAPI `lifespan` 也尝试幂等确保存在，数据库缺失/未迁移时只记脱敏告警（仅错误类型）不阻断启动。
- `GET /api/passengers`：返回 `{"items": [{"id", "display_name", "position"}]}`，按 `position` 升序；不暴露任何证件字段。
- `PATCH /api/passengers/{id}`：仅接受 `display_name`（Pydantic `extra="forbid"`，拒绝未知字段/证件字段），去除首尾空白后非空且不超过 64 字符，否则 422 `VALIDATION_ERROR`；未知 ID 返回 404 `NOT_FOUND`；错误体沿用 `{"error": {code, message, retryable, request_id}}`，不包含内部路径或异常栈。

### 1.3 领域模型与规划模块

- `backend/app/trips/{enums,errors,models,primitives,schemas,service,seed}.py`：
  - 严格 Pydantic 领域模型（`extra="forbid"`）：`SegmentLocation`（城市或指定车站）、`BudgetSpec`（4 种作用域 + `HARD`/`PREFERRED`，单段可指定 `segment_position`）、`SegmentConstraints`、`ServiceSnapshot`/`PlanLeg`、`PlanSegment`、`TripDraft`、`TripPlan`。
  - 校验：1～5 名不重复乘车人；1～4 个位置从 1 连续有序的行程段；每段最多 2 个区间且位置从 1 连续有序；往返计划必须两段且起讫点相反；相邻段城市衔接、前段到达 ≤ 后段出发、`min_stay_minutes` 主动停留最短要求；段内同站换乘按站码匹配且到达 ≤ 出发；首区间出发日期与段日期一致；带时区时间强制 UTC 规范化并保留跨午夜次日到达。
  - 持久化用例：`create_trip`、`save_trip(expected_revision=...)`、`get_trip`；保存使用数据库条件更新原子校验版本（`UPDATE trips ... WHERE id = :id AND revision = :expected_revision`，检查 `rowcount`，区分不存在与版本冲突并在同事务替换段/区间/乘车人关联后重新读取）；旧段/区间/关联被替换，`revision` 递增，过期版本抛出带当前版本的 `TripRevisionConflict` 且不部分写入；读取时重新校验 JSON 与结构化字段。
- `backend/app/planning/`：
  - `transfer.py`：默认换乘窗口 30～180 分钟（含两端）；`StationTransferPolicy` 支持注入已核实站规，取与默认窗口交集（更严格优先），未核实站规忽略；不合法/无交集站规配置报错。`check_transfer_pair` 先按 `station_code` 同站匹配（同城异站判 `TRANSFER_STATION_MISMATCH`），再按完整带时区日期时间校验顺序与等待分钟。
  - `LocalTransferRelation`：基于本地模拟车次计划起讫边确定性推导中转站，按站码排序最多 3 个候选；如北京→上海为 `HKN、WHN`，长沙→深圳为 `GZQ、IZQ`，西安→重庆为 `ICW`，支持自定义边/站点覆盖测试。
  - `budgeting.py` / `constraints.py`：按每人每区间以整数分累加；输出每人费用与单段/合计费用；四种预算作用域：`TRIP_TOTAL`、`TRIP_PER_PERSON`、`SEGMENT_TOTAL`、`SEGMENT_PER_PERSON`（段作用域指定 `segment_position` 时只查该段，否则逐段检查）；硬预算严格超限才排除、恰好等于上限保留、无硬预算跳过；偏好预算永不由其排除但在 `budget_assessments` 中说明是否超出；未知价格不用于排除但标记待核实。余票按 `service_snapshot.availability` 契约判定：`AVAILABLE` 且 `remaining >= 人数` 才可行；`INSUFFICIENT`/`NOT_OFFERED` 判 `INSUFFICIENT_AVAILABILITY` 冲突；`UNKNOWN` 即使 `remaining` 有值也判 `AVAILABILITY_UNKNOWN` 待核实；状态与 `remaining` 矛盾时保守处理（`AVAILABLE` 但余票缺失待核实、余票不足判冲突）。
  - `conversion.py` / `collection.py` / `composition.py` / `service.py`：只消费标准化 `Train`/`SeatOffer`，不泄漏 ORM；`RailwayQueryService.find_trains_between` 为内部辅助方法（非新增工具协议），具体查询实现拆分到 `railway/planning_queries.query_trains_between`。先查直达，直达无可行组合或 `compare_transfers=True` 时才对允许换乘的段扩展；plan 级或段级 `direct_only` 绝不扩展。单次 `plan_trip` 执行内通过 `LookupCache` 复用相同查询参数的结果（含失败结果，避免重复查库；不跨请求缓存）。组合采用按行程段顺序深度 DFS：在部分前缀提前排除可确定的跨段跨日顺序/最短停留违例（不误剪未知余票/价格）；对仍有剩余段的硬预算分支按“已知最低费用后缀和”做剪枝，`已选费用 + 剩余最低费用` 严格超过硬上限才剪、等于上限保留，无硬预算/未知价格/偏好预算不得用于排除；完整叶节点仍逐一 `evaluate_option` 复核（保留单段/叶节点冲突解释输出）。输出 `feasible`、`conflicts`（可读中文原因与代码）、`unverified`、`coverage_gaps`、`search_scope`（仅直达/直达+中转、每段直达车次数与选项数、扩展原因、检查的中转站及计数、来源 `LOCAL_SIMULATED`、查询时间、`optimality_claim=NOT_GLOBAL_OPTIMUM`、覆盖说明）与免责声明。查询异常记脱敏日志（仅操作名与错误类型）并作为 `DATA_UNAVAILABLE` 待核实缺口输出，不判为无票；`plan_trip` 已抽取直达查询/段扩展/缺口辅助方法降低嵌套。
  - `trips/location_matching.py`：单一共享 `station_matches_location`，由 `trips/schemas.py` 与 `planning/constraints.py` 共同调用（移除双份 `_station_matches_location`）；`planning/budgeting.py` 直接使用 `planning.issues.make_issue`，移除重复 `_issue` 包装。
  - `demo.py`：离线固定样例 CLI。

## 2. 固定样例与真实输出

实际执行（`backend` 目录，railmind 独立环境 `C:\Users\33755\anaconda3\envs\railmind\python.exe`）：

```powershell
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.planning.demo
```

默认在临时目录创建独立 SQLite，迁移至 `0005_trips_passengers`，写入五名模拟乘车人与 2026-12-20～2026-12-27 本地模拟铁路种子；固定时钟 `2026-12-20T02:00:00Z`（北京时间 10:00）；不读取 `.env`、不触网、不使用任何外部凭据。退出码 0，stdout 为可复现 JSON（约 78 KB，Alembic INFO 日志在 stderr）。

实际输出摘要（2026-12-20 运行）：

| 项目 | 实际结果 |
| --- | --- |
| 种子 | 新增乘车人 5；站点 32、车次 232、库存 648（2026-12-20～2026-12-27） |
| 来源 / 查询时间 | `LOCAL_SIMULATED` / `2026-12-20T02:00:00Z` |
| `budget_and_feasible`（2 人武汉→上海二等座，硬预算 `TRIP_TOTAL=50000` 分） | 可行 1：`D3096`（48000 分）；冲突 3：`G2368`、`G1022`、`D3012`，原因 `HARD_BUDGET_EXCEEDED`；范围 `DIRECT_ONLY`，未扩展中转站 |
| `availability`（3 人同段二等座，无预算） | 冲突 1：`G2368`（余票 2<3）原因 `INSUFFICIENT_AVAILABILITY`；可行 3：`D3012`、`G1022`、`D3096`；范围 `DIRECT_ONLY` |
| `unknown_price_and_remaining`（1 人同段商务座） | 可行 1：`G2368`；待核实 1：`G1022`（价格与余票均未知），原因 `PRICE_UNKNOWN`、`AVAILABILITY_UNKNOWN`；未冒充可行 |
| `station_location_mismatch`（指定汉口出发，候选车次为武汉站 `G1022`） | `CONFLICT`，原因 `LOCATION_MISMATCH` |
| `same_city_different_station`（`D901` 到汉口 06:00，`G1022` 从武汉站 09:00 发车，等待 180 分钟） | `CONFLICT`，原因 `TRANSFER_STATION_MISMATCH`（提示必须同一车站、同城异站不算同站换乘），换乘等待耗时不作为有效换乘统计 |
| `transfer_compare`（1 人北京→上海二等座，要求比较换乘） | 范围 `DIRECT_PLUS_TRANSFER`，扩展段 `[1]`，检查中转站 `HKN、WHN`（≤3）；可行 2：直达 `G531`、`G101`；待核实 1：`D901+G2368`（等待 98 分钟，`AVAILABILITY_UNKNOWN`）；冲突 3 项，原因 `INVALID_TIME_ORDER`、`TRANSFER_WAIT_TOO_LONG` |
| `direct_only_uncovered`（1 人北京→上海，20:00 后出发，仅直达） | 范围 `DIRECT_ONLY`、`direct_only=true`、未扩展、中转站列表空；可行 0；冲突 2 项原因 `TIME_WINDOW_VIOLATION`；缺口 `DIRECT_ONLY_UNAVAILABLE`（仅查直达，未扩展换乘） |
| 全局范围声明 | 每个 JSON 结果均带 `search_scope.optimality_claim="NOT_GLOBAL_OPTIMUM"` 与“不宣称全网最优、未覆盖路线不做不可行断言”说明 |

自动化测试 `backend/tests/test_planning_demo.py` 在阻断 socket 连接下复现同一链路，并校验 CLI 输出不含凭据、环境文件、内部路径或异常栈关键词。

### 2.1 代码审查修复（W04 / #15）

- **保存计划并发原子性**：`save_trip` 改用数据库条件更新原子校验版本，并在同一事务中替换段/区间/乘车人关联后重读；不存在与版本冲突分别抛 `TripNotFound`/`TripRevisionConflict(current_revision)`，过期版本不产生部分写入。新增 `backend/tests/test_trips_save_atomic.py`：陈旧版本保存后子表与原计划保持一致、无部分替换；SQLite 临时库双线程同 `expected_revision` 并发保存恰有一个成功、另一个得到当前版本 2 的冲突，最终计划与胜出草稿一致且关联行数正确。
- **余票状态契约**：`planning/constraints.py` 不再仅看 `remaining`/`price_fen`；`availability` 非 `AVAILABLE` 或与余票矛盾时保守判定，价格未知仍待核实。新增 `backend/tests/test_planning_availability_contract.py` 覆盖显式 `INSUFFICIENT`/`NOT_OFFERED`（即使余票数值充足也冲突）、`UNKNOWN` 且 `remaining` 有值仍待核实、`AVAILABLE` 但余票缺失/不足、余票与价格同时未知。
- **查询复用与组合剪枝**：`planning/collection.py::LookupCache` 在单次 `plan_trip` 内复用相同参数查询结果（含失败结果），跨请求不复用；`planning/composition.py` 按段 DFS，在部分前缀排除确定的跨段时间顺序/最短停留违例，并按硬预算作用域用已知最低费用后缀和剪枝（`>` 才剪、未知价格/偏好预算不排除、叶节点完整 `evaluate_option` 复核）。新增 `backend/tests/test_planning_composition_pruning.py` 覆盖：跨段顺序/最短停留前缀剪枝且未知余票不误剪、总预算后缀剪枝与恰好等于上限保留、未知价格不用于剪枝、偏好预算不排除、段作用域预算剪枝、单次执行内直接/失败/中转查询缓存与跨请求不复用。既有单段/预算/余票/演示固定样例结果保持。
- **去重与拆分**：共享 `station_matches_location` 与 `make_issue` 去重；`railway/service.py::find_trains_between` 实现拆分到 `railway/planning_queries.py`（仍为内部辅助，不新增工具协议）。既有测试按主题拆分为多个 ≤500 行文件（`test_planning_constraints.py` / `_budget.py` / `_transfer.py`、`test_planning_service.py` / `_integration.py` + `planning_service_support.py`、`test_trips_domain.py` / `test_trips_service.py` + `trips_test_support.py`），所有既有用例保留未删减。

## 3. 自动化测试覆盖

新增测试文件：

- `backend/tests/test_trips_passengers.py`：五名乘车人幂等初始化、重命名后重复初始化/应用重启不覆盖、无真实证件列、CLI、`GET/PATCH /api/passengers` 排序/校验/404/422/错误体/脱敏、未迁移数据库 lifespan 不崩溃、迁移后自动初始化。
- `backend/tests/test_trips_schema.py`：迁移 0005 表/列/唯一/外键/CHECK/索引、`Base.metadata`、升级-降级-再升级、重复迁移保留数据、计划删除级联段/区间/乘车人关联并保留乘车人、乘车人被引用时 `RESTRICT`、启动检查覆盖新表。
- `backend/tests/test_trips_domain.py` + `test_trips_service.py`（共享 `trips_test_support.py`）：人数 0/6、4 段上限/5 段、重复乘客、非法段/区间顺序、3 区间、单程/往返/多城市、跨午夜、站点/同站换乘/日期/时间窗/主动停留/最短停留、预算模式与段位置、创建/读取/保存、revision 冲突、持久化 JSON 损坏校验、未知乘车人；`test_trips_save_atomic.py` 覆盖陈旧版本原子性与并发保存冲突。
- `backend/tests/test_planning_transfer.py`：29/30/180/181 分钟含端点、更严站规 44/45/120/121、未核实站规忽略、无交集站规报错、同站码匹配与同城异站拒绝、跨午夜全日期时间、本地中转关系确定性与最多 3 个候选。
- `backend/tests/test_planning_constraints.py` + `test_planning_constraints_budget.py` + `test_planning_constraints_transfer.py`：可行项费用/耗时/来源/查询时间/稳定 ID、余票不足/0 张/非 `AVAILABLE` 状态、未知价格/余票待核实不冒充可行、四种预算作用域、硬上限相等保留与严格超限排除、每人/合计金额、偏好预算只提示不排除、车型/席别/站点/日期/时间窗冲突、换乘等待/站规/同城异站/顺序、等待计入耗时、段间主动停留不计入耗时、缺失区间冲突；`test_planning_availability_contract.py` 单独覆盖 availability 状态契约。
- `backend/tests/test_planning_service.py` + `test_planning_service_integration.py`（共享 `planning_service_support.py`）：直达满足不扩展、要求比较时扩展且最多 3 个中转站、直达失败触发展开、仅直达/段级仅直达绝不扩展、仅直达覆盖不到缺口、预算与余票冲突及待核实、查询失败与中转站查询失败脱敏且不判无票、站规与中转关系注入、本地模拟数据库集成（预算/余票/未知/换乘同站/跨午夜/仅直达）；`test_planning_composition_pruning.py` 覆盖 DFS 前缀剪枝、预算后缀剪枝边界与查询缓存复用。
- `backend/tests/test_planning_demo.py`：固定时钟离线演示与 CLI 可复现输出、断网断言、无凭据/路径泄露、固定样例失败原因和已查范围断言。
- 更新既有测试：`test_database.py` 模型表集合加入五张契约表；`test_railway_schema.py`、`test_knowledge_database.py` 迁移 head 更新为 `0005_trips_passengers`；`test_scripts.py` 增加乘客初始化与重复 setup 保留修改昵称断言（未弱化既有断言）。

## 4. 实际执行命令与真实结果

执行环境：railmind 独立环境 Python 3.11.18，工作目录 `backend`。

1. `python -m ruff check app tests` → `All checks passed!`
2. `python -m mypy app` → `Success: no issues found in 104 source files`
3. `python -m pytest -q` → 审查修复后全量复验：`337 passed in 276.99s (0:04:36)`（含既有 W01～W03/语音/语义用例与新增用例，默认离线、临时 SQLite、固定时钟）
4. `python -m app.planning.demo` → 退出码 0，固定时钟与种子、七个固定样例结果见第 2 节。

本次审查修复未改前端页面/视觉基准（仅全局修复一并调整 `frontend/src/main.tsx` 接入已存在的 `sourceAfterSend()` 纯函数并在前端检查中通过）；默认检查不消耗任何外部 API 额度。W04 最终集成分支 `ce3166f` 已完整运行 `scripts/check.ps1`（退出码 0，全部已执行检查通过，含后端 `337 passed` 与全部 Playwright/视觉回归）。

## 5. 未测项、边界与待用户知悉事项

未实现/未测：

- W05 #16 的 Pareto 多目标评分、推荐排序、无解放宽建议与 P0～P2 剪枝对照实验（本票提供逐段 DFS 前缀/硬预算后缀剪枝、查询复用、代价计算与可解释输出作为基础，不实现评分/推荐 API/前端画布）。
- #14 在线铁路数据源、降级切换与真实网络查询；本票只使用 `LOCAL_SIMULATED` 本地模拟数据与固定时钟。
- #26 完整的计划保存管理/续编页面与 `GET/PATCH/POST/DELETE /trips` REST；本票提供领域创建/保存/读取用例、revision 冲突与模型级联，不提供删除 API。订单/票据与删除计划保留订单（后续票务票）。
- 未对真实证件、联系方式或外部票务系统做任何采集/提交。

实现决定（如与后续预期不同需用户确认）：

- 段/区间不新增 `revision` 列，统一由 `trips.revision` 做计划级并发校验（符合 `docs/database.md`“revision 只用于并发校验”与不新增列约束）。
- `SEGMENT_TOTAL`/`SEGMENT_PER_PERSON` 未指定 `segment_position` 时按“每段都不得超过该上限”执行；指定时只校验对应段。
- 硬预算使用 `trips.budget_amount_fen`/`budget_scope` 列，偏好预算写入 `trips.preferences` JSON；`direct_only` 可置于计划级 `constraints` 或段级约束，任一为真时绝不扩展换乘。
- 中转候选中转站来自本地模拟车次计划起讫边的确定性关系（按站码排序最多 3 个），不代表真实铁路换乘关系；默认 30～180 分钟为项目规划策略，不保证实际可换乘。
