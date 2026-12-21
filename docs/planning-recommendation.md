# 行程推荐、Pareto 排序与无解放宽验证记录（W06 / Issue #17）

本文件记录 `#17`（[T16] Pareto 多目标推荐与无解解释）的实现范围、口径、固定样例、离线实验一致率、真实检查结果与未测/待确认项。唯一父规格为 `#1`。仅实现本票；未实现 `#23` 对话状态追踪、`#21` R0～R3、`#20` 知识引用、`#25` 组合报价等其它票，未修改已验收前端源码、截图基准或新增前端页面。

- 分支：`codex/w06-t16`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w06-t16`
- 起点：集成分支 `codex/railmind-integration` 的 `7eb1162cff273fbb522492fd2819e803dcd93c14`
- 集成同步：报告前按约定将集成分支新提交合并进本分支（未 rebase）：先快进合并 `7bbb8cd`（`#21` 检索实验，未触及 planning）；提交 #17 后集成分支又推进到 `aebfb38`（含 `e44a50f` 与 `aebfb38`，`#23` 对话状态追踪及其 500 行模块拆分），已合并进本分支并复验。
- 未 push、未合入集成分支或 main、未修改/关闭任何 GitHub issue。
- 未新增数据库表、列或迁移；默认测试不触网、不调用 DeepSeek 或在线铁路接口。

## 1. 实现模块与边界

| 模块 | 职责 |
| --- | --- |
| `backend/app/planning/enums.py` | 四组偏好、五维评分、推荐标签/状态、适用条件种类、放宽种类与单位枚举 |
| `backend/app/planning/schemas.py` | 严格 Pydantic 契约（全部 `extra="forbid"`）：偏好、得分明细、推荐选项/结果、放宽建议；`PlanningResult.recommendation` 为带默认值的可选字段，既有 `feasible/conflicts/unverified/coverage_gaps/search_scope` 字段与顺序不变 |
| `backend/app/planning/scoring.py` | 四组权重表（综合 35/30/15/15/5、经济 60/15/10/10/5、时间 15/55/15/10/5、舒适 20/20/20/25/15）；在可行集上统一计算五维效用与四组得分明细；价格为分、耗时为分钟 |
| `backend/app/planning/score_evidence.py` | 时间匹配、换乘便利、车型席别软匹配、硬约束/预算适用条件与证据文本，全部可追溯至实际车次、席别、时间与金额 |
| `backend/app/planning/recommendation.py` | Pareto 非支配集、综合/偏好首选、最低价与最短耗时独立求取、标签/理由合并、备选补充、实际价差/耗时差、信息不足与无解状态判定 |
| `backend/app/planning/relaxations.py` | 无解时逐项、再双项放宽试算；复用现有 `search_options(P0)` 做完整诊断、`compose_option_evaluations`（P2）复核试算；不修改输入计划 |
| `backend/app/planning/service.py` | `PlanningService.plan_trip` 继续输出原 `PlanningResult` 语义，并填充 `recommendation`（含放宽建议）；既有查询/约束/搜索路径未改写 |
| `backend/app/agent/recommend_tool_schemas.py`、`tool_schemas.py` | `recommend_trips` 独立严格输入/输出契约：`extra="forbid"`、嵌套偏好严格校验、输出 `option_ids` 最多 3 项且去重；`tool_schemas` 保持兼容重导出 |
| `experiments/planning/recommendation_experiment.py`、`experiment.py` | 统一评分复核 P0/P2 一致率与固定推荐样例；原有 12 个搜索场景及其 P0/P1/P2 指标断言保持不变，新增顶层 `recommendation_experiment` 字段 |

## 2. 评分、支配与推荐口径

### 2.1 五维效用（每项越高越好，0～1）

1. **价格**：可行集上 `(最大值 - 当前值) / (最大值 - 最小值)`，当前值取总价（分）；最低价效用 1，最高价 0。
2. **耗时**：同样反向归一化；当前值取 `total_travel_minutes`，**含换乘等待**，不含主动停留。
3. **常量项**：当可行集最大值等于最小值时，所有方案统一取 **1.0**，不除零；`normalization_ranges` 明确标注 `constant=true`。
4. **时间匹配**：只统计本次已表达的时间条件。计划中已表达的 `departure_after`/`arrival_before`/相邻段 `min_stay_minutes` 逐项核对实际首末区间时间；未表达任何时间条件时不扣分（1.0）。另可在 `RecommendationPreferences` 中提供本次软偏好出发时间窗（`Asia/Shanghai`、左闭右开），匹配则为 1、否则为 0；未提供时不扣分。
5. **换乘便利**：`1 / (1 + 换乘次数)`，直达 1.0、一次换乘 0.5；换乘次数来自实际完整方案。
6. **车型与席别软匹配**：仅按本次 `RecommendationPreferences.preferred_train_types`/`preferred_seat_types` 软偏好计算实际区间匹配比例；未表达软偏好时统一 1.0（不扣分）。计划中的硬性车型/席别是硬过滤条件，不冒充软偏好；已表达软偏好时证据列出实际车次、车型与席别。原型“无软偏好且席别一致时同分”的行为保留为默认中性 1.0。

综合分 = `100 × Σ(权重% / 100 × 效用)` = `Σ(权重% × 效用)`，每组权重均为同一份五维效用上的固定权重，满分 100。每个推荐选项 `score_breakdowns` 同时给出四组偏好（顺序 `COMPREHENSIVE, ECONOMY, TIME, COMFORT`）的五维明细、权重、加权贡献、公式、说明、证据与归一化范围。

### 2.2 Pareto、标签合并与最多三套

- **支配判定**：另一可行方案在全部五个效用维度上均不差且至少一项更优，则当前方案被支配。常量/未表达偏好维度对所有方案同分，不会造成虚假支配。Pareto 非支配集不含被支配项。
- **首选**：从非支配集按当前偏好得分降序选择（默认综合偏好按综合分降序）；并列依次按综合分高者、稳定 `option_signature`（段/区间顺序、席别、车次、候选 UUID）、`option_id` 升序决胜。
- **最低价/最短耗时**：独立从**全部可行项**求实际最低 `total_price_fen` 与最短 `total_travel_minutes`（不拿权重得分冒充极值）。并列时优先综合分高者，再按稳定 `option_signature` 与 `option_id` 排序。
- **标签合并与展示**：按“首选 → 实际最低价 → 实际最短耗时”去重合并，同一方案可同时带多个标签并合并理由（如 `COMPREHENSIVE + CHEAPEST + FASTEST`）；非支配集中剩余方案按当前偏好得分顺序补充为 `ALTERNATIVE`，最多展示 3 套；只有一个可行/非支配方案时保留单套，不凑数。
- **差值与条件**：每套返回相对首选的 `price_difference_fen`（分）与 `duration_difference_minutes`（分钟），以及分维度理由、适用条件（时间窗、最短停留、硬/偏好预算、硬车型席别、软偏好等）和实际证据。价格差在理由中以元显示（两位小数），差值字段保留分/分钟原单位。
- **范围声明**：每个结果 `optimality_claim="NOT_GLOBAL_OPTIMUM"`，`disclaimer`/`notes` 明确基于当前已查候选范围与 `LOCAL_SIMULATED` 本地模拟数据，**不宣称全网最优**，未覆盖路线不做不可行断言。

### 2.3 无解与放宽建议

- **状态区分**：
  - 有可行方案：`RECOMMENDED`；待核实/未验证方案不进入推荐，`information_gaps` 保留“待核实”说明。
  - 无可行且存在未知价格/未知余票（`UNVERIFIED`）、查询失败、覆盖不足/`coverage_gaps`、缺少可用候选或可核验范围：`INSUFFICIENT_INFORMATION`，`recommended=[]`、`relaxation=null`，`information_gaps` 说明待核实/信息不足，不把未知判成无解、不伪造确定结论。
  - 数据充分且全部候选均有确定冲突：`NO_SOLUTION`，附带 `relaxation`。
- **试算顺序**：先逐项试算每个可放宽条件，任一单项可得到可行方案时只展示单项建议；单项均不足时再试两项组合（优先改动项数少者）。
- **允许放宽**：只放宽用户已表达的硬性预算金额与时间条件——`hard_budget`（四种作用域均按对应口径计算实际值：全程合计/全程每人/单段合计/单段每人）、`departure_after` 提前、`arrival_before` 推迟、`min_stay_minutes` 减少。不更换城市、不减少人数、不突破换乘 30～180 分钟安全等待、不忽略余票/车型/席别/站点/时间顺序、不改订单。
- **单位与不修改**：金额增量以分存储并用元显示，分钟调整以分钟存储；`minimum_budget_increment_fen` 与 `minimum_time_adjustment_minutes` 分别给出，`unit_summaries` 分单位列示，**不相加**。所有试算只作用于 `model_copy` 副本，原计划与输入条件保持不变；结果注明仅作建议，需用户明确同意后才可改条件。
- **复用路径**：无解时在候选树上调用既有 `search_options(mode=P0)` 获得完整诊断评估（避免 P2 前缀剪枝遗漏被剪候选），每个试算方案再调用既有 `compose_option_evaluations`（生产 P2）复核是否真正出现可行方案；未另写第二套搜索路径。若调用方未提供候选树，仅依据已提供冲突评估推断并明确标注“未重新搜索复核”。
- **固定样例差异记录**：
  1. 已验收原型 `frontend/src/compare/rank.ts` 只有综合/经济/时间三组权重；后端按 `docs/planning.md` 与 `#1` 实现四组（新增舒适 20/20/20/25/15）。
  2. 原型部分场景默认套用“偏好 08:00–09:00 出发”；后端仅在计划已表达时间条件或调用方显式提供本次软偏好时间窗时匹配，缺失偏好不扣分。
  3. 原型“席别一致且无车型软偏好时同分”；后端默认未表达软偏好时该项统一 1.0，显式提供软偏好时按实际车次/席别计算匹配比例。
  4. 原型预算 900 元样例：双人往返固定票价 336/281/369 元，最低合计 1124 元，差 224 元；后端以分精确复现为预算 90000 分、最低合计 112400 分、最小增量 22400 分（224.00 元）。
  5. 原型时间冲突样例为“最晚出发 06:30，最早出发 07:08，晚 38 分钟”；后端计划结构无 `departure_before`，固定样例改用既有 `arrival_before 06:30` 与候选实际到达 `07:08` 复现同一 38 分钟时间窗差值（`EXTEND_ARRIVAL_BEFORE`，38 分钟）。`departure_after` 提前方向与最短停留减少也已单独测试。

### 2.4 `recommend_trips` 工具边界（待用户确认）

- 按 `docs/tools.md` 与 `docs/orchestration.md`，`recommend_trips` 需要基于 `result_set_id` 读取同一展示集合的候选并返回最多三项去重推荐。当前 `result_set_id` 仅由 `plan_trip` 以 `uuid5(plan.id, plan.revision)` 派生，没有确认的持久化/授权协议：会话状态 `result_refs` 尚无 `result_set` 类型绑定，`AgentContext` 无结果集归属白名单，直接新增进程内缓存会带来跨会话归属、重启失效与多实例一致性等未确认决策；数据库表/迁移也未授权新增。
- 本票因此**没有启用注册表中的 `recommend_trips`**（保持 22 项白名单、既有可用 8 项/不可用 14 项状态与全部既有工具测试兼容，不伪造成功）：保留独立严格输入/输出契约 `RecommendTripsInput/RecommendTripsData/RecommendTripsOutput`（全部 `extra="forbid"`、嵌套偏好严格校验、`option_ids` 最多 3 项且去重，可选携带完整 `RecommendationResult`），推荐与放宽能力由 `app.planning.recommendation.recommend_trip_plan` 与 `PlanningService.plan_trip(...).recommendation` 直接服务后续工具/编排。
- 未启用 `modify_trip`、`compare_trips`、订单或 `prepare_*` 等其它未交付工具。
- 待用户确认：`result_set_id` 的持久化/服务端绑定与授权方案（例如会话状态引用还是新存储）、以及是否把软偏好字段纳入持久计划；确认后再在独立票中接线 `recommend_trips`。

## 3. 固定样例与验收对应

| 验收点 | 固定样例/证据 | 自动化测试 |
| --- | --- | --- |
| 四组权重与五维效用；价格/耗时反向归一化；常量无除零；未表达偏好不扣分 | 手算样例：价格 100/200/300 元、耗时 180/120/60 分钟，综合 70/67.5/65、经济 85/62.5/40、时间 45/65/85、舒适 80/80/80；常量样例全部 100 分 | `test_planning_recommendation.py::test_profile_weights_match_confirmed_table_and_sum_to_100`、`test_reverse_normalization_four_profiles_and_recommendation_details`、`test_constant_metrics_have_no_division_by_zero_and_stable_ties` |
| Pareto 非支配集、最低价/最短耗时独立求取、并列稳定、重合合并、最多三套、单方案 | 支配样例剔除被支配项；同一方案同时命中三类标签只留一套且理由合并；三套上限样例 | 同上 `test_dominated_option_is_excluded_from_pareto_and_alternatives`、`test_single_option_merges_tags_and_keeps_one_row`、`test_planning_recommendation_edges.py::test_cheapest_tie_breaks_by_comprehensive_score_and_profile_time_selects_best_front` |
| 得分明细、实际价差/耗时差、适用条件、软偏好可追溯、不宣称全网最优 | 明细含五维效用/权重/贡献/公式/证据；G1003 相对首选 +200 元、-120 分钟；软时间窗/席别偏好逐区间证据；`NOT_GLOBAL_OPTIMUM` + 不宣称全网最优 | `test_reverse_normalization_four_profiles_and_recommendation_details`、`test_expressed_soft_preferences_are_traceable_and_missing_preferences_do_not_deduct`、`test_hard_time_conditions_are_matched_and_reported_in_conditions` |
| 无解先逐项再双项，分别展示金额差/分钟差，不自动修改条件 | 预算 900 元差 224 元（22400 分）；时间差 38 分钟（`arrival_before`）；双项同时需要时给出两项组合，金额/分钟分行不相加；单项可行时不展示双项；`departure_after` 提前、最短停留减少、人均预算作用域；不可放宽冲突无建议；原计划 dump 不变 | `test_planning_recommendation_relaxations.py`（预算 900、时间 38、双项优先、单项优先、服务集成、查询失败/未知、单段预算）、`test_planning_recommendation_edges.py`（时间/停留/人均预算/不可放宽/覆盖不足/无候选树推断） |
| 信息不足/未知/失败不误判 | 未知价格/余票、查询失败、覆盖不足均 `INSUFFICIENT_INFORMATION`，`information_gaps` 含待核实/信息不足，`relaxation=null` | `test_unknown_price_and_availability_are_insufficient_information_not_no_solution`、`test_service_query_failure_and_unknown_are_waiting_verification_not_no_solution`、`test_service_coverage_gap_is_insufficient_information_not_no_solution` |
| `recommend_trips` 严格契约与边界 | 输入/输出 `extra="forbid"`、嵌套偏好严格校验、最多 3 项去重、注册表保持不可用且无 handler | `test_planning_recommendation_tool_contract.py`；既有 `test_tool_registry_graph.py` / `test_tool_bindings.py` / `test_tool_planner.py` 保持通过 |
| 统一评分复核 P0/P2 最优一致率 | 12 个既有搜索场景 + 7 个推荐固定场景，共 19 个案例；首选、推荐集合/标签、状态、综合/偏好得分、Pareto 与各偏好最佳一致率均为 1.0 | `experiments/planning/tests/test_recommendation_experiment.py`、`test_search_experiment.py` |

### 3.1 离线实验真实输出（`run_experiment(measure_timing=False)`，2026-12-21 本工作树）

- 原有 12 个搜索场景 P0/P1/P2 指标保持：P0 访问节点 81、最优一致率 1.0、可行集合一致率 1.0；P1 访问节点 35、最优一致率 0.916667、可行集合一致率 0.5；P2 访问节点 58、最优一致率 1.0、可行集合一致率 1.0；`summary.validation` 原四项仍全为 true。
- 新增 `recommendation_experiment.agreement`：
  - `case_count=19`（`scenario_count=12` + `fixed_count=7`）
  - `primary_agreement_rate=1.0`、`recommended_set_agreement_rate=1.0`、`status_agreement_rate=1.0`、`score_agreement_rate=1.0`、`mismatch_scenarios=[]`
  - `validation`：`p2_primary_matches_p0=true`、`p2_recommended_set_matches_p0=true`、`p2_status_matches_p0=true`、`p2_scores_match_p0=true`
  - `network_calls=0`、`model_generation_calls=0`。
- 7 个固定推荐场景实测结果：
  - `budget_900_diff_224`：`NO_SOLUTION`，最小预算增量 `22400` 分（224.00 元），单项建议 1 项。
  - `time_window_diff_38`：`NO_SOLUTION`，最小时间调整 `38` 分钟，单项建议 1 项。
  - `dual_relaxation_priority`：`NO_SOLUTION`，单项均不足，双项建议 `changed_condition_count=2`，预算 +22400 分与到达时间窗 +38 分钟，`unit_summaries` 两条分列。
  - `single_option_tag_merge`：`RECOMMENDED`，1 套，标签 `["COMPREHENSIVE","CHEAPEST","FASTEST"]`，综合分 100.0。
  - `constant_metrics_ties`：`RECOMMENDED`，2 套（同分 100.0，无除零），首套三标签合并，次套 `ALTERNATIVE`。
  - `unknown_price_waiting_verification`：`INSUFFICIENT_INFORMATION`，推荐为空，`relaxation=null`。
  - `pareto_tradeoff`：`RECOMMENDED`，3 套，综合分依次 70.0 / 65.0 / 67.5，标签为 `[COMPREHENSIVE,CHEAPEST]`、`[FASTEST]`、`[ALTERNATIVE]`。
- `python experiments/planning/cli.py --no-timing` 退出码 0，输出可解析 JSON；两次运行结构一致由自动化测试断言。

## 4. 实际检查命令与结果

环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；默认不触网、不调用 DeepSeek/在线铁路接口。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!`（合并 `aebfb38` 后复验） |
| `backend` | `python -m mypy app` | `Success: no issues found in 148 source files`（合并 `aebfb38` 后复验；合并前 140 source files 通过） |
| `backend` | `python -m pytest -q` | 合并前 `437 passed in 314.40s (0:05:14)`；合并 `aebfb38`（#23）后复验 `461 passed in 332.80s (0:05:32)`（含既有 W01～W05、#23 与 #17 新增测试；临时工作树已存在被忽略的 `frontend/node_modules`、`frontend/dist` junction，未进入提交） |
| `backend` | `python -m pytest tests/test_planning_recommendation.py tests/test_planning_recommendation_relaxations.py tests/test_planning_recommendation_tool_contract.py tests/test_planning_recommendation_edges.py -q` | `25 passed in 1.31s` |
| 仓库根 | `python -m ruff check --config backend/pyproject.toml experiments/planning` | `All checks passed!`（合并 `aebfb38` 后复验） |
| 仓库根 | `python -m pytest experiments/planning/tests -q` | `4 passed in 3.48s`（合并 `aebfb38` 后复验；含既有搜索实验与新增推荐实验） |
| 仓库根 | `python experiments/planning/cli.py --no-timing` | 退出码 `0`，结构字段可复现 |

本次未修改 `frontend/` 源码、基准或构建配置，按范围未运行前端构建/Playwright 视觉回归；`scripts/check.ps1` 未改动，其覆盖的 backend Ruff/mypy/pytest 与规划实验离线检查已分别运行。

## 5. 未测项与待用户确认

- **真实在线/付费能力**：未调用真实 DeepSeek、外部铁路 API 或真实 BGE 权重；固定模拟数据来自仓库本地构造。
- **前端接入与视觉回归**：未修改已验收前端，未新增推荐/放宽 UI；后续接入时需按已验收原型与本文口径核对金额/分钟/得分展示及视觉回归。
- **`recommend_trips` 工具启用**：只交付严格契约与可调用推荐服务，注册表保持不可用；结果集服务端绑定/授权/持久化方案待用户确认，未新增表或迁移。
- **软偏好持久化**：`RecommendationPreferences`（偏好组、软时间窗、软车型/席别）当前为本次推荐调用的显式输入契约，不写入既有 `TripPlan`/数据库；是否纳入计划持久字段待确认。
- **规模与性能**：离线实验为固定小规模候选场景；更大候选树的无解放宽双项试算成本未做压力测试，未引入缓存或跨请求复用。
- **并行/多用户**：单机本地单用户范围，未做并发推荐调用或多实例一致性测试。
- **P1 与推荐**：P1 仅作为搜索对照反例保留；统一评分一致率按验收只复核 P0 与 P2。

## 6. W06 代码审查修复补记（#17）

完整逐项文件、测试与真实命令结果见 [w06-review-fixes.md](w06-review-fixes.md)。

- **偏好进入服务路径**：`PlanningRequest.preferences`（可选，默认综合）与 `PlanningService.plan_request/plan_trip(..., preferences=...)` 透传 `RecommendationPreferences` 至 `recommend_trip_plan`；四组权重与软偏好经服务层可达。`PlanTripInput` 与外部工具契约不扩展，`recommend_trips` 仍未启用（结果集服务端绑定/归属协议待用户确认）。
- **无解判定与信息缺口**：`service` 仅向推荐传入 `GapSeverity.UNVERIFIED` 的真实信息不足文案，`DIRECT_ONLY_UNAVAILABLE` 等数据充分冲突保持 `NO_SOLUTION` 并给放宽建议；有候选树的空评估（如 P2 硬预算剪枝）判 `NO_SOLUTION`，无候选树空评估或 `UNVERIFIED`/信息不足 gap 判 `INSUFFICIENT_INFORMATION`；`NO_SOLUTION` 不再补“信息不足”文案。38 分钟样例继续沿用 `arrival_before` 口径。
- **单一来源与拆分**：`checks.py` 公开时间/最短停留判断供 `score_evidence` 与 `relaxation_candidates` 复用；`budgeting.budget_actual_fen` 统一预算实际值；`recommendation.py` 拆分 `recommendation_core.py` 并合并 cheapest/fastest 差值文案，`relaxations.py` 拆分 `relaxation_candidates.py`，全部改动文件 ≤500 行。
- 新增测试：`tests/test_w06_planning_service.py`；更新 `tests/test_planning_search_constraints.py` 字段集合断言以纳入 `preferences`；最终全量后端 `482 passed`、规划/检索实验 `27 passed`。
