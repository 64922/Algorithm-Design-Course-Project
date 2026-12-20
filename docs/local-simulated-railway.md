# 本地模拟铁路查询（W02 / Issue #13）

本票实现本机离线可复现的模拟铁路目录、车次实例、席别库存与四项只读查询工具，供后续编排器（#22）、换乘校验（#15）与在线/模拟切换（#14）接入。全部数据为**本地模拟**，不调用任何在线铁路 API、不消耗铁路 API 或 DeepSeek 额度、不读取在线凭据发请求，也不代表实时余票或开行承诺。

- 分支：`codex/w02-t12`（起点 `9f29265`，集成分支 `codex/railmind-integration`）
- 迁移：`0003_simulated_railway`（衔接 `0002_conversation_state_runs`）
- 代码：`backend/app/railway/{models,enums,schemas,seed,service,demo}.py`、`backend/migrations/versions/0003_simulated_railway.py`
- 测试：`backend/tests/test_railway_{schema,resolve,search,details,availability,demo,cli}.py`

## 1. 数据模型与迁移

按 `docs/database.md` 的 SQLite 契约用 SQLAlchemy 2 + Alembic 建模：UUID 主键、UTC 可排序时间、金额整数分、未知为 `NULL`、外键每个连接启用。

| 表 | 字段与约束 | 索引/唯一性 |
| --- | --- | --- |
| `stations` | `id`、`station_code`、`name`、`city` | `uq_stations_station_code`、`ix_stations_city` |
| `simulated_services` | `id`、`train_number`、`origin_station_id`、`destination_station_id`、`departure_at`、`arrival_at`、`stops`（可空 JSON） | `uq_simulated_services_train_origin_destination_departure`、`ix_simulated_services_origin_departure`、`ix_simulated_services_departure_at`；外键指向 `stations.id`（`RESTRICT`） |
| `simulated_inventory` | `id`、`service_id`、`seat_type`、`capacity`、`remaining`、`price_fen` | `uq_simulated_inventory_service_seat`；`ck_simulated_inventory_capacity_positive`（`capacity > 0`）、`ck_simulated_inventory_remaining_range`（`remaining IS NULL OR (remaining >= 0 AND remaining <= capacity)`）、`ck_simulated_inventory_price_nonnegative`（`price_fen IS NULL OR price_fen >= 0`）；外键指向 `simulated_services.id`（`CASCADE`） |

### 契约扩展与字段语义

- **对既有数据库契约的最小扩展及状态（待用户知悉）**：现有二十张表契约没有经停专表与车次查询索引，本票在既有 `stations` / `simulated_services` / `simulated_inventory` 契约之上做了两项最小扩展：`simulated_services` 增加可空 JSON 列 `stops` 保存经停，以及增加 `ix_simulated_services_origin_departure`、`ix_simulated_services_departure_at` 支撑按出发/到达城市与业务日查询。理由：不改表数量与既有列/唯一约束/外键，仅以可空列承载官方经停样本并避免全表扫描；风险：`stops` 的结构约束位于应用边界（Pydantic），SQLite 无 JSON schema CHECK，原生 SQL 写入非法结构只能在读取时报 `FAILED`；若后续需要经停检索或强约束，可能需拆经停专表或补迁移。该扩展仅记录为实施结果，**尚未获得用户对 `docs/database.md` 契约扩展的明确确认，特此标明待用户知悉**；如用户不同意，应按后续决策回退/重建该列与相关查询。
- **经停存储**：每个 `stops` 元素经 Pydantic `StoredStop`（`extra="forbid"`）在写入前和读取时校验：`station_name`、可选 `station_code`、`day_offset >= 0`、可选 `HH:MM` 格式 `arrival_time`/`departure_time`，且至少一个时刻非空。`NULL` 表示经停未知；服务绝不按起终点或线路推导补齐。合法经停按 `day_offset` 与业务日换算为带时区的完整到发时刻返回。
- **车型**：不新增列，由车次号首字母确定性推导 `TrainType`（`G/D/C/Z/T/K`，其他为 `OTHER`），附显示名（高铁/动车/城际/直达特快/特快/快速/其他）。
- **席别枚举**：存储与输出使用稳定英文标识 `SeatType`：`BUSINESS_CLASS`（商务座）、`FIRST_CLASS`（一等座）、`SECOND_CLASS`（二等座）、`SOFT_SLEEPER`（软卧）、`HARD_SLEEPER`（硬卧）、`HARD_SEAT`（硬座）、`NO_SEAT`（无座），不只依赖显示文本。
- **余票可用性枚举**：`AvailabilityStatus`：`AVAILABLE`（已知余量 ≥ 请求人数）、`INSUFFICIENT`（已知余量 < 请求人数，含 0 张；三人两票必为不足）、`UNKNOWN`（余量为 `NULL`，不能证明满足任何人）、`NOT_OFFERED`（该车次不提供此席别；当前通过席别列表缺失或 `check_availability` 返回 `NO_RESULT` 表达）。`get_train_details` 不带人数输入，按 `required_passengers=1` 给出基线可用性，并在每个席别明示 `required_passengers`。
- **价格**：`price_fen` 为整数分；未知保持 `null`，不填 0。
- **来源**：所有查询结果固定返回稳定标识 `source = "LOCAL_SIMULATED"`（`DataSource.LOCAL_SIMULATED`）；`queried_at` 来自注入时钟并统一为带时区 UTC 时间。
- **候选 ID**：车次实例 `simulated_services.id` 为确定性 UUIDv5（固定命名空间 `railmind:local-simulated-railway:v1`，由车次号、发站码、到站码与 UTC 出发时间派生）；站点与库存 ID 同样确定性派生，跨查询与重复初始化保持一致。

## 2. 模拟目录与种子数据

### 2.1 十二城与站码来源

覆盖北京、上海、武汉、广州、深圳、南京、杭州、长沙、郑州、西安、成都、重庆 12 城共 32 个车站（每城至少 2 站，站码与站名均唯一）。`HKN` 汉口、`AOH` 上海虹桥、`VNP` 北京南、`HGH` 杭州东、`GZQ` 广州、`BJQ` 深圳东、`ICW` 成都东、`CUW` 重庆北复用 W01（#12）已认证样本的真实站码；其余为本地模拟目录的确定性三字码，**不代表在线实测结论**。

| 城市 | 车站（站码） |
| --- | --- |
| 北京 | 北京（BJP）、北京南（VNP）、北京西（BXP） |
| 上海 | 上海（SHH）、上海虹桥（AOH）、上海南（SNH） |
| 武汉 | 武汉（WHN）、汉口（HKN）、武汉东（WDN） |
| 广州 | 广州（GZQ）、广州南（IZQ）、广州东（GGQ） |
| 深圳 | 深圳（SZQ）、深圳北（IOQ）、深圳东（BJQ） |
| 南京 | 南京（NJH）、南京南（NKH） |
| 杭州 | 杭州（HZH）、杭州东（HGH）、杭州西（HXH） |
| 长沙 | 长沙（CSQ）、长沙南（CWQ） |
| 郑州 | 郑州（ZZF）、郑州东（ZAF） |
| 西安 | 西安（XAY）、西安北（EAY） |
| 成都 | 成都（CDW）、成都东（ICW）、成都南（CNW） |
| 重庆 | 重庆（CQW）、重庆北（CUW）、重庆西（CXW） |

### 2.2 车次与受控边界

固定 29 个车次计划按业务日每日实例化，覆盖普通车次与跨午夜车次，包含受控边界：

- 演示车次 `G2368`（汉口 `HKN` 07:38 → 上海虹桥 `AOH` 13:02，324 分钟）：12 个有序经停（时刻来自 W01 样本，本地模拟），二等座余票 2 张（2 人可满足、3 人不足），无座余票未知（`NULL`）。
- `G1022`（武汉 → 上海虹桥）：商务座价格与余票均为 `NULL`、一等座余票 0 张、经停 `stops = NULL`（用于验证不杜撰经停）。
- 跨午夜：`D3096`（武汉东 22:30 → 次日 06:30 上海南，480 分钟，含 `day_offset=1` 经停）、`D3011`、`D701`、`Z10`、`D901`、`Z201`、`D5401`、`K601`、`D3057`。
- 席别/车型覆盖 `G/D/C/Z/K` 与全部 7 类 `SeatType`；包含未知价格、未知余票、余票 0 张、余票 2 张等组合。
- 站码复用部分见 2.1；`G2368/G531/G814/D3058` 使用 W01 样本经停（`D3058` 截取到重庆北区间，`D3096/G6201` 为本地模拟经停）。

### 2.3 幂等初始化与时间窗

- 默认时间窗：`2026-12-20`～`2027-06-30`（含两端，Asia/Shanghai 业务日），共实例化 **5597** 个车次实例与 **15633** 条席别库存、**32** 个站点。
- 实现为 `seed_simulated_railway(session, start_date=..., end_date=...)` 与 CLI `python -m app.railway.seed [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]`。
- 幂等规则：按站点 `station_code`、车次自然唯一键（车次、发站 ID、到站 ID、UTC 出发时刻）与库存 `(service_id, seat_type)` 预取已有行，**只插入缺失行**；不更新、不删除已有站点名称/城市、库存容量/余量/价格或其它用户修改。重复初始化后确定性 ID 不变、计数不增。
- `scripts/setup.ps1` 已在迁移后调用 `python -m app.railway.seed`，再执行启动检查；重复运行 `setup.ps1` 保留会话、站点改名与已修改库存。`scripts/check.ps1` 无需改动。

## 3. 工具接口（`backend/app/railway/schemas.py`、`service.py`）

所有工具输入/输出为独立 Pydantic 模型，`extra="forbid"` 拒绝未知字段。公共结果信封字段：`status`、`data`、`error`（脱敏的 `code/message/retryable`）、`missing_fields`、`degraded`。状态枚举：`SUCCESS`、`NO_RESULT`、`NEEDS_INPUT`、`UNAVAILABLE`、`CONFLICT`、`FAILED`。失败时 `data = null`，不伪造成功数据；`UNAVAILABLE`（数据库未迁移/不可用等）与 `NO_RESULT`（合法查询无匹配）严格分离；错误文案不包含异常栈、内部路径或凭据。

服务入口为 `RailwayQueryService(database_provider, clock=...)`：工具方法只接收输入模型，不接收会话/执行/授权上下文；数据库会话提供者与固定时钟 `clock` 由服务端构造时注入。`database_provider` 需提供 `.session()`（如 `app.database.session.Database`），测试注入临时 SQLite 与固定时钟。

### 3.1 `resolve_station`（`ResolveStationInput(name, city?)`）

解析规则（按优先级，返回 `LocationMatch` 候选，带 `kind=CITY/STATION`、`city`、`station`、`stations`、`canonical_query`、`label`）：

1. 无“站”后缀且无 `city` 过滤时，精确城市名（允许“市”后缀，如“武汉市”）解析为 `CITY`，列出该城全部车站（“武汉”可查同城多站）。
2. 带“站”后缀或提供 `city` 时优先匹配精确站名（如“汉口站” → 汉口；“武汉站” → 武汉站；“汉口”+`city=武汉`）。
3. 精确三字站码（忽略大小写，如 `HKN`）。
4. 以上均无时按名称/站码包含关系部分匹配；唯一候选返回成功（如 `city=上海` + “虹桥” → 上海虹桥；`city=上海` + “南” → 上海南）。
5. 多个候选一律 `NEEDS_INPUT`，`missing_fields=["name"]`，`data.candidates` 列出全部候选，**不选第一个**（如“南”“州”）。无匹配 `NO_RESULT`；未知 `city` 过滤返回 `NO_RESULT`。接口/数据库故障返回 `UNAVAILABLE`。

### 3.2 `search_trains`

输入：`origin`、`destination`、`departure_date`（严格 `YYYY-MM-DD`）、`passenger_count`（1～5 整数，拒绝布尔/非整数）、`train_types?`、`seat_types?`、`departure_after?`、`arrival_before?`。

- 出发/到达支持城市（含同城多站）或指定车站（只查该站）；歧义返回 `NEEDS_INPUT`（`missing_fields` 含 `origin`/`destination`，`data.location_candidates` 给出候选）；未知地点返回 `NO_RESULT`。
- 业务日按 Asia/Shanghai 的 `[当日 00:00, 次日 00:00)` 转为 UTC 过滤出发时间；跨午夜车次归属于**出发日**，`arrival_at` 保留次日完整带时区时刻，`duration_minutes` 按完整到发时间差计算。
- `departure_after` / `arrival_before` 必须是带时区、可比较时间；naive 时间被 Pydantic 校验拒绝并给出中文原因，不会被误当无票。筛选边界为包含等号（出发 `>= departure_after`，到达 `<= arrival_before`），跨时区先归一为 UTC 比较。
- `train_types` / `seat_types` 省略或空列表不筛选；指定时按车型过滤，并要求车次提供至少一个指定席别，同时 `seats` 仅保留指定席别。
- 返回 `SearchTrainsData`：`departure_date`、`passenger_count`、`items`、`location_candidates`、`source`、`queried_at`。每个 `Train` 含 `candidate_id`、车次、车型/显示名、出发/到达站名与站码（`StationInfo`）、完整带时区 `departure_at`/`arrival_at`、`duration_minutes`、`seats`（`seat_type`、显示名、`price_fen`、`availability`、`remaining`、`required_passengers`）、`source`、`queried_at`。
- 排序稳定：`(departure_at, train_number, str(candidate_id))`。无车次返回 `NO_RESULT` 空 `items`；未迁移/数据库故障返回 `UNAVAILABLE`。

### 3.3 `get_train_details(candidate_id)`

- 按稳定候选 ID 返回 `TrainDetailsData`：`train`、`stops`、`source`、`queried_at`。经停按存储顺序输出 `sequence`（从 1 递增）、`station_name`、可空 `station_code`、`day_offset` 与完整带时区 `arrival_at`/`departure_at`（缺失时刻为 `null`）。
- `stops` 为 `NULL` 时 `data.stops = null`，明确未知，不生成起终点假经停；损坏的经停 JSON 校验失败返回 `FAILED` 且不泄露内容。
- 候选不存在返回 `NO_RESULT`（`data = null`，不猜测）；数据库故障 `UNAVAILABLE`。

### 3.4 `check_availability(candidate_id, seat_type, passenger_count)`

- 每次调用直接从数据库读取当前库存与价格（刷新），返回 `candidate_id`、车次、席别标识/显示名、`passenger_count`、`price_fen`（未知 `null`）、`remaining`（未知 `null`）、`availability`、`source`、`queried_at`（注入时钟）。
- 已知余票按人数判定：余量恰好等于人数为 `AVAILABLE`；三人两票为 `INSUFFICIENT`；余票未知为 `UNKNOWN`，不判定满足多人；价格未知保持 `null`。
- 未知候选或该候选未提供该席别返回 `NO_RESULT`（`data = null`）；输入校验拒绝非法人数/席别/未知字段。

## 4. 离线演示（固定时钟）

命令（从 `backend` 目录）：

```powershell
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.railway.demo
# 或使用 railmind 环境中的 python：
python -m app.railway.demo
```

默认在临时目录创建独立 SQLite，执行迁移与默认时间窗种子（不读取 `.env`、不触网），使用固定时钟 `2026-12-20T02:00:00Z`（北京时间 10:00）完成：

`resolve_station("武汉")` / `resolve_station("上海")` → `search_trains(武汉→上海, 2026-12-25, 2 人)` → 选首个候选 ID 调 `get_train_details` → 用同一候选 ID + `SECOND_CLASS` 调 `check_availability`。stdout 输出 JSON（Alembic INFO 日志在 stderr）。`--seed-start`/`--seed-end` 可缩小种子日期范围，`--database-url` 可复用指定 SQLite。

实际运行（2026-12-20，railmind Python 3.11.18）输出摘要：

| 项目 | 实际结果 |
| --- | --- |
| 种子 | `2026-12-20`～`2027-06-30`；新增站点 32、车次 5597、库存 15633 |
| 来源 / 查询时间 | `LOCAL_SIMULATED` / `2026-12-20T02:00:00Z` |
| 解析武汉 | `SUCCESS`，`CITY` 武汉，站点 `汉口(HKN)`、`武汉东(WDN)`、`武汉(WHN)` |
| 解析上海 | `SUCCESS`，`CITY` 上海，站点 `上海虹桥(AOH)`、`上海(SHH)`、`上海南(SNH)` |
| 查车 2026-12-25 武汉→上海 2 人 | `SUCCESS`，4 趟：`G2368`、`D3012`、`G1022`、`D3096` |
| 选中候选 ID | `03c5438b-5978-5c19-a7eb-d32b1cbbc327` |
| 选中车次 | `G2368` 汉口 HKN 07:38 → 上海虹桥 AOH 13:02（UTC `2026-12-24T23:38:00Z` → `2026-12-25T05:02:00Z`），324 分钟 |
| 席别快照 | 商务座 114500 分余 5；一等座 59300 分余 11；二等座 37100 分余 2（均 `AVAILABLE`）；无座 37100 分余票 `null`（`UNKNOWN`） |
| 经停详情 | `SUCCESS`，12 站，首站汉口（到达 `null`、出发 07:38），末站上海虹桥（到达/出发 13:02），`source=LOCAL_SIMULATED`，`queried_at=2026-12-20T02:00:00Z` |
| 余票复核 | `SUCCESS`，同一候选 ID，`SECOND_CLASS` 二等座，2 人，`price_fen=37100`，`remaining=2`，`availability=AVAILABLE`，来源与查询时间同上 |

自动化测试 `backend/tests/test_railway_demo.py` 在阻断 socket 网络连接下用固定时钟复现同一链路，并校验 CLI 输出不含 `appkey`/`RAILWAY_JISU`/`DEEPSEEK_API_KEY`/`.env` 等凭据信息。

## 5. 初始化与 setup 集成

```powershell
Push-Location backend
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.database.migrate
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.railway.seed
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.railway.seed --start-date 2026-12-20 --end-date 2026-12-27
Pop-Location
```

- `scripts/setup.ps1` 在 `app.database.migrate` 后调用 `python -m app.railway.seed`；重复运行保持会话、站点名称修改、席别余量/价格修改与确定性候选 ID 不变。
- 种子 CLI 也支持从仓库根目录在激活环境后运行 `python -m app.railway.seed`（需 `backend` 在模块路径，与其它 `app.*` 模块一致）。

## 6. 自动化验证与未测项

离线测试（railmind 环境，固定临时 SQLite 与固定时钟，无网络调用）覆盖：迁移 0003 表/列/索引/唯一/CHECK/外键、重复迁移保留数据、启动检查纳入新表与索引、12 城同城多站与站码唯一、种子幂等与保留修改、候选 ID 稳定、默认时间窗两端与扩展幂等；`resolve_station` 城市/站名/“站”后缀/站码/部分匹配/歧义/未知/故障；`search_trains` 跨午夜、Asia/Shanghai 业务日、指定站与城市多站、车型/席别过滤、跨时区时间边界、人数 1～5 与非法值、三人两票不足、未知价格/余票、稳定排序、`NO_RESULT`/`NEEDS_INPUT`/`UNAVAILABLE`；`get_train_details` 有序经停、缺失经停为 `null`、损坏经停校验、未知候选；`check_availability` 刷新、时钟、候选/席别不存在、未知余票/价格；未知字段拒绝、脱敏错误、阻断 socket 无网络、离线演示链路与 CLI 幂等。

实际执行命令与结果（2026-12-20，worktree `wt-w02-t12`，railmind Python 3.11.18）：

1. `python -m ruff check app tests` → `All checks passed!`
2. `python -m mypy app` → `Success: no issues found in 28 source files`
3. `python -m pytest tests/test_railway_schema.py tests/test_railway_resolve.py tests/test_railway_search.py tests/test_railway_details.py tests/test_railway_availability.py tests/test_railway_demo.py tests/test_railway_cli.py tests/test_database.py tests/test_startup.py -q` → `65 passed in 35.92s`
4. `python -m pytest -q` → `107 passed, 3 failed in 138.72s`；3 个失败与改动前基线一致且均为本工作树缺少前端构建产物：`test_dev_proxy.py`（缺少 `frontend/node_modules`）、`test_scripts.py` 两处 `start.ps1 -CheckOnly`（缺少 `frontend/dist`）。`test_scripts.py` 中本次新增的 setup 种子数量与重复初始化保留库存修改断言在失败点之前全部通过。
5. `python -m app.railway.demo`（从 `backend` 运行）→ 退出码 0，输出摘要见第 4 节。
6. 使用临时 `RAILMIND_DATABASE_URL` 连续运行两次 `scripts/setup.ps1 -SkipInstall -SkipFrontend` → 两次退出码均为 0；首次新增站点 32、车次 5597、库存 15633，第二次新增 0、已有 32/5597/15633，且迁移、模型、索引检查均 OK。

本票未实现/未测项：

- 未接入编排器注册、SSE 或 REST 路由（#22 等后续票）；未实现在线查询与降级切换（#14）；未实现模拟购票扣减库存/票据（后续票务票）。本票只读库存，重复初始化不覆盖已修改库存。
- `stops` JSON 的结构校验在应用边界（写入前与读取时 Pydantic）完成，SQLite 表级没有 JSON schema CHECK；原生 SQL 直接写入非法 JSON 会在读取时返回 `FAILED`（已有测试覆盖）。
- `seat_type` 的稳定枚举由应用/种子校验，数据库未额外添加枚举 CHECK 以保持迁移最小；`check_availability` 对缺失席别按 `NO_RESULT` 处理。
- 上述第 6 节记录是 #13 实施当时在未安装前端依赖工作树的原始验证；W02 code-review 修复后的独立工作树已安装前端构建并完成全量复验：
  - `python -m app.railway.demo` 固定时钟链路复现候选 ID `03c5438b-5978-5c19-a7eb-d32b1cbbc327`（`test_railway_demo.py` 已加入该常量断言）；`selected_candidate_id`/经停/余票与第 4 节一致。
  - `python -m ruff check app tests`、`mypy app`、`pytest`（含 `frontend/dist` 与 Playwright 环境）全部通过（后端 119 passed），`experiments/nlp/tests` 66 passed、`experiments/railway/tests` 31 passed，`frontend/tests/conversations.py` 通过，`scripts/check.ps1` 最终全量退出码 0；期间既有 Playwright PNG/时序抖动及重跑核实记录见 [会话持久化验证记录](conversations-persistence.md)。
  - 铁路工具捕获 `SQLAlchemyError`/`Exception` 返回 `UNAVAILABLE`/`FAILED` 时均写脱敏日志（只含操作名与错误类型，不含密钥、敏感参数、内部路径或堆栈），由 `test_railway_logging.py` 覆盖。
