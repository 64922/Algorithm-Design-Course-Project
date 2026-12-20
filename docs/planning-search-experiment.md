# 行程组合搜索与约束剪枝验证记录（W05 / Issue #16）

本票实现可复现的 P0 完整枚举、P1 逐段贪心、P2 带约束剪枝 DFS，并让生产规划复用 P2。未实现 W06 / #17 的 Pareto 多目标推荐、五维权重评分、无解放宽建议、`recommend_trips` 接口、推荐 API 与前端画布。

- 分支：`codex/w05-t15`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w05-t15`
- 起点：集成分支 `codex/railmind-integration` 的 `1c8d921`
- 依赖核对：GitHub #16 的 blocked_by 仅 #15（已关闭），无开放阻塞；未修改或关闭任何 issue，未推送、未合并 main。

## 1. 实现口径与接口

### 1.1 锁定段规则（不扩展 schema）

沿用现有 `PlanSegment.legs`：某段 `legs` 非空即视为锁定段。P0/P1/P2 在构建有效候选时，对锁定段只保留 `[segment.legs]` 原项，忽略 `options_by_segment` 中该段的候选（即使候选树缺失或包含更便宜的替代项）；叶节点仍由 `evaluate_option` 完整复核所有硬约束。未新增表、列、迁移或协议字段，锁定段位置通过 `SearchOutcome.locked_positions` 供实验核对。

### 1.2 共享约束口径与模块

| 模块 | 职责 |
| --- | --- |
| `backend/app/planning/checks.py` | 从 `evaluate_option` 抽取单段硬约束检查与相邻段顺序/最短停留检查；`evaluate_option` 与 P1/P2 前缀剪枝共用同一套校验函数、问题代码与待核实分类。确定冲突与待核实项分开返回，未知价格/未知余票不进入确定冲突。 |
| `backend/app/planning/search.py` | 内部 `SearchMode`（P0/P1/P2）、`search_options`、`SearchMetrics`、`SearchOutcome`、`default_rank_key`、`rank_feasible`、`select_best`、`option_signature`；P1/P2 共用候选硬冲突辅助 `_candidate_has_hard_conflict`（不改行为与统计）。 |
| `backend/app/planning/constraints.py` | 保持 `evaluate_option`、`option_id_for` 与预算评估行为；改为调用共享 `checks.py`，不改变既有输出语义。 |
| `backend/app/planning/composition.py` | 生产组合入口 `compose_option_evaluations` 统一调用 `search_options(..., mode=SearchMode.P2)`；`PlanningService` 与 `PlanningRequest` 不新增模式/算法参数，不向用户暴露 P0/P1/P2 选择器。 |

### 1.3 P0/P1/P2 与节点口径

- **P0 完整枚举**：按行程段顺序逐层枚举同一有效候选树（含锁定规则），不做前缀时间/停留/硬约束/预算剪枝；每个完整叶节点调用 `evaluate_option`，可行集合作为正确性基准。`visited_nodes = 根节点 + 枚举到的所有候选前缀与叶节点`；`pruned_branches = 0`。
- **P1 逐段贪心**：按段顺序，每段只选择当前可行候选中局部最优的一项，不回溯。局部筛选使用共享的单段确定硬冲突检查与相邻段时间顺序/最短停留检查（未知余票/价格仅待核实，不排除）；局部排序键为 `(价格是否未知（已知优先）, 该段每人票价, 该段耗时（含段内换乘等待）, 稳定标识)`，未知价格排在后面但不会被排除。最后仍用 `evaluate_option` 核验完整叶节点。`visited_nodes = 根节点 + 每层选中的单个节点`；`examined_candidates` 记录每层扫描的候选数。P1 无可行解只表示贪心失败，不能证明 P0 无解。
- **P2 剪枝 DFS**：
  1. 每层选择一段的一项；锁定段已在上文限制为原项。
  2. 选择时先检查与上一段的跨日时间顺序与最短停留（所有层，包括最后一段），违反则在进入该子节点前剪枝。
  3. 对仍有后续段的内部前缀，调用共享单段检查排除确定硬冲突（位置/日期/时间窗/车型/席别/余票/段内换乘站与窗口等）；未知或待核实项不排除。
  4. 按硬预算作用域用剩余可选段最低费用后缀和检查，严格超过上限才剪枝。
  5. 完整叶节点再次调用 `evaluate_option` 核验全部硬约束与预算；因此单段或最后一段的冲突/待核实仍保留在评价输出中，不破坏 W04 既有冲突解释。W05 审查复核后保留这一口径：最后一段的前缀硬约束剪枝会改变生产 `PlanningService` 既有的逐叶冲突输出（W04 测试/demo），因此只在内部前缀剪枝、最后一段仍在叶节点复核；固定 W04 输出不变。
  6. `visited_nodes = 根节点 + 实际进入的候选前缀/叶节点`；被剪枝的候选计入 `examined_candidates` 与 `pruned_branches`，不计入 `visited_nodes`。节点减少比例分母为同一候选树 P0 的 `visited_nodes`。
- 候选树为空的计划仍记录根节点 1、无叶节点，不报错。

### 1.4 预算下界

- 仅硬预算参与剪枝；`preferred_budget` 等软偏好不参与排除，未知价格、未知余票、平均价不参与排除，不按单段评分截断。
- `TRIP_TOTAL` / `TRIP_PER_PERSON`：按剩余各段有效候选最低每人费用求和构建后缀和；合计作用域乘以乘车人数，每人作用域直接使用每人费用。已选费用 + 后缀和 **严格大于** 上限才剪枝，恰好等于上限保留。
- `SEGMENT_TOTAL` / `SEGMENT_PER_PERSON`：对预算指定的段（未指定则逐段）检查已选该段费用是否严格超限，或该段剩余候选最低费用是否严格超限；未指定 `segment_position` 时逐段均须满足。
- 后缀和/段最低费用中只要该段存在未知价格候选即不使用该下界（保守跳过剪枝）；未知价格不会因为“按平均价或 0 估算”被排除。
- 后缀和基于锁定规则过滤后的有效候选计算；预算剪枝只在内部前缀执行，完整叶节点仍由 `evaluate_option` 输出冲突或待核实。

### 1.5 最小评分/排序口径（#16 范围，不是 #17 完整推荐）

- #16 为验证“相同评分下最优结果一致”与记录一致率/方案多样性，提供最小、可解释、统一的确定性口径：`default_rank_key(evaluation) = (total_price_fen, total_travel_minutes)` 升序（票价优先、总耗时其次）；并列时按稳定标识 `option_signature`（按段/区间顺序的区间位置、席别、车次、候选 UUID），再按 `option_id` 决胜。支持向 `rank_feasible`/`select_best` 注入自定义 `rank_key`。
- P0/P1/P2 的最终最优结果均通过同一 `select_best` 从各自可行评价中选出；P1 仅其局部贪心选择使用局部排序键。
- 方案多样性在 #16 记录为：可行方案去重稳定 ID 数量 `solution_diversity`，以及共享最优评分键的并列最优数量 `optimal_tie_count`（常量指标场景全部并列且无归一化除零）。
- **范围声明**：完整五维加权效用（价格/耗时/时间匹配/换乘便利/车型席别）、Pareto 非支配集、按偏好权重综合/经济/时间/舒适排序、最多三套去重推荐与推荐理由、无解时最小放宽建议、`recommend_trips` 及前端展示均属于 #17，将在 #17 替换/扩展本最小口径；本票未实现这些能力，也未改动已验收前端。

## 2. 固定实验与可复现性

离线入口：`experiments/planning/`

| 文件 | 内容 |
| --- | --- |
| `fixtures.py` | 固定模拟车站/车次/票价/可用性/确定性 UUID 与计划构建器，不触网、不调用外部服务或模型生成。 |
| `scenarios.py` | 12 个固定边界场景（见第 4 节），顺序固定。 |
| `experiment.py` | 对每个场景运行 P0/P1/P2，计算访问节点、可行数、节点减少比例、耗时、一致率、硬违规数、方案多样性并汇总。耗时只包围 `search_options` 调用，固定重复 `50` 次取均值，不含候选树构造、网络与模型生成时间。 |
| `cli.py` | 输出 UTF-8、排序键、固定缩进的 JSON；`--no-timing` 跳过计时循环，结构字段字节级可复现；可选 `--output` 写文件。 |
| `tests/test_search_experiment.py` | 验证 P2/P0 可行集与最优一致、硬违规为零、边界覆盖、贪心失败反例、重复运行结构一致、离线与 CLI 输出。 |

复现命令（仓库根目录，railmind 独立环境）：

```powershell
& C:\Users\33755\anaconda3\envs\railmind\python.exe experiments/planning/cli.py --no-timing
& C:\Users\33755\anaconda3\envs\railmind\python.exe experiments/planning/cli.py --repeats 50
```

`--no-timing` 下所有 `elapsed_ms` 为 `null`，结构 JSON 两次运行完全一致；默认计时模式下除 `elapsed_ms` 外结构一致。自动测试验证了两种模式的差异只来自耗时字段。

## 3. 自动化测试接入

- 新增 `backend/tests/test_planning_search_modes.py`：P0/P1/P2 小规模可行集与最优一致、节点统计、贪心失败反例、锁定段原项保留、内部前缀硬冲突剪枝与叶节点冲突保留、并列确定性/注入评分。
- 新增 `backend/tests/test_planning_search_constraints.py`：四种预算作用域与严格超限边界、每人/合计金额、段作用域局部超支、未知价格/未知余票不被排除、偏好预算不剪枝、平均价不参与剪枝、29/30/180/181 分钟换乘窗口与同城异站、跨午夜衔接与最短停留 180 分钟边界、生产 `compose_option_evaluations` 复用 P2 且无模式选择器。
- 新增 `experiments/planning/tests/test_search_experiment.py`：固定实验边界覆盖、P2/P0 一致、P1 反例、结构复现、离线 CLI。
- `scripts/check.ps1` 仅做最小接线：experiments Ruff 增加 `experiments/planning`，并新增 `pytest 规划搜索离线实验` 检查项（失败时进入未执行清单）。
- 既有 W04 规划用例（预算、换乘、余票、查询失败、演示、服务集成、组合剪枝）未修改断言、未删除功能。

## 4. 实际实验输出（2026-12-20 运行）

执行：`python experiments/planning/cli.py --repeats 50`（固定数据与配置；耗时为当前机器 50 次均值，随负载变化，其余指标固定）。

### 4.1 汇总对照

| 算法 | 总访问节点 | 加权节点减少比例（以 P0 总节点为分母） | 场景平均节点减少比例 | 可行集合一致率 | 最优结果一致率 | 硬约束违规数 | 可行方案总数 | 平均方案多样性 | 平均并列最优数 | 平均耗时 ms（仅搜索） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 81 | 0.000000 | 0.000000 | 1.000000 | 1.000000 | 0 | 25 | 2.083333 | 1.083333 | 0.4799 |
| P1 | 35 | 0.567901 | 0.490526 | 0.500000 | 0.916667 | 0 | 9 | 0.750000 | 0.750000 | 0.1935 |
| P2 | 58 | 0.283951 | 0.261690 | 1.000000 | 1.000000 | 0 | 25 | 2.083333 | 1.083333 | 0.4122 |

说明：P2 加权减少 23/81 = 0.283951；P1 访问节点少是其只走单条贪心路径，不代表剪枝率更高；P1 可行集合一致率为 6/12，最优结果一致率 11/12（唯一不一致场景为保留的贪心失败反例）。`validation` 字段：`p2_feasible_set_matches_p0=true`、`p2_best_matches_p0=true`、`p2_hard_violations_zero=true`、`greedy_failure_counterexample_present=true`。

### 4.2 分场景对照

| 场景 | 覆盖边界 | P0 访问节点 | P1 访问节点 | P2 访问节点 | P2 节点减少比例 | P0/P1/P2 可行数 | P2 最优车次 | P2 多样性/并列最优 | P2 耗时 ms |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- | --- | ---: |
| `transfer_boundary_29_30_180_181` | 29/30/180/181 分钟、同城异站 | 16 | 3 | 7 | 0.562500 | 4 / 1 / 4 | `G3101,G3202,G3301` | 4 / 1 | 0.6309 |
| `overnight_connection` | 跨午夜衔接、最短停留 30 分钟恰好满足 | 9 | 3 | 8 | 0.111111 | 5 / 1 / 5 | `G1002,G2003` | 5 / 1 | 0.6491 |
| `three_passengers_two_tickets` | 三人仅剩两票 | 5 | 3 | 3 | 0.400000 | 1 / 1 / 1 | `G3002,G4001` | 1 / 1 | 0.3771 |
| `unknown_price_and_availability` | 未知价格/余票 | 5 | 3 | 3 | 0.400000 | 0 / 0 / 0 | 无 | 0 / 0 | 0.2261 |
| `budget_exactly_exhausted` | 预算恰好用尽、严格超限 | 7 | 3 | 4 | 0.428571 | 1 / 1 / 1 | `G1001,G2001` | 1 / 1 | 0.3158 |
| `segment_budget_local_overrun` | 段作用域预算局部超支 | 7 | 3 | 4 | 0.428571 | 1 / 1 / 1 | `G1002,G2001` | 1 / 1 | 0.3006 |
| `locked_segment_keeps_original` | 锁定段、局部修改 | 4 | 3 | 4 | 0.000000 | 1 / 1 / 1 | `G1001,G2001` | 1 / 1 | 0.3769 |
| `locked_return_change_over_budget` | 锁定后局部修改超预算 | 3 | 3 | 1 | 0.666667 | 0 / 0 / 0 | 无 | 0 / 0 | 0.0480 |
| `constant_metrics_ties` | 常量指标、极值重合、无除零 | 7 | 3 | 7 | 0.000000 | 4 / 1 / 4 | `G9001,G9101` | 4 / 4 | 0.5204 |
| `same_option_price_and_time` | 多个目标选中同一方案 | 4 | 2 | 4 | 0.000000 | 3 / 1 / 3 | `G9201` | 3 / 1 | 0.3042 |
| `greedy_failure_counterexample` | 贪心失败反例 | 7 | 3 | 6 | 0.142857 | 1 / 0 / 1 | `G1102,G2101` | 1 / 1 | 0.5026 |
| `preferred_budget_never_prunes` | 软偏好不排除 | 7 | 3 | 7 | 0.000000 | 4 / 1 / 4 | `G1001,G2001` | 4 / 1 | 0.6944 |

补充核对：

- `transfer_boundary_29_30_180_181`：P0 可行 4 个（等待 30/180 分钟端点 × 2 个返程）；29/181 分钟与同城异站（南京南到达/南京站出发的不同站码）在 P0 记录冲突、在 P2 内部前缀剪枝 3 个分支；P2 可行集合与 P0 一致。
- `unknown_price_and_availability`：P0 评估 2 个叶节点（已知价超预算冲突 1、未知价/未知余票待核实 1）；P2 剪掉已知价超预算分支，保留未知价为 `UNVERIFIED`（`unverified_count=1`），可行集合两边均为空；未用未知价格、平均价或偏好预算作排除。
- `locked_return_change_over_budget`：P0 评估 1 个叶节点并记录 `HARD_BUDGET_EXCEEDED` 冲突；P2 在第 1 段锁定原项后由预算下界前缀剪枝（访问 1 节点、剪枝 1），两边可行集合均为空；`locked_segment_keeps_original` 中锁定段忽略候选树更便宜的 `G1000`，三模式均保留原项 `G1001`。
- `greedy_failure_counterexample`：贪心先选局部更便宜的 `G1101`（10000 分），后续仅 `G2102`（40000 分）满足时间兼容，叶节点总价 50000 分严格超过 35000 分预算，P1 可行数 0；P0/P2 找到 `G1102+G2101`（25000 分）唯一可行且最优，硬违规 0；证明 P1 失败不能判为无解。
- `constant_metrics_ties`：全部 4 个方案票价与总耗时相同，P0/P2 可行 4、多样性 4、并列最优 4，最优结果按稳定标识确定为 `G9001,G9101`，无除零错误；P1 也选中同一最优。
- `same_option_price_and_time`：`G9201` 同时最低价与最短耗时，P0/P1/P2 均选中。

## 5. 实际检查命令与结果

环境：railmind 独立 Conda 环境 `C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11），工作目录分别为 `backend` 或仓库根。

1. 本票相关规划测试（backend 目录）：
   `python -m pytest tests/test_planning_search_modes.py tests/test_planning_search_constraints.py tests/test_planning_composition_pruning.py tests/test_planning_constraints.py tests/test_planning_constraints_budget.py tests/test_planning_constraints_transfer.py tests/test_planning_transfer.py tests/test_planning_availability_contract.py tests/test_planning_service.py tests/test_planning_service_integration.py tests/test_planning_demo.py -q`
   → `58 passed in 8.11s`（含补充的平均价不剪枝断言；`test_planning_search_constraints.py` 单独复跑 `6 passed in 0.40s`）。
2. 实验测试（仓库根）：`python -m pytest experiments/planning/tests -q` → `2 passed in 2.28s`。
3. 实验静态检查：`python -m ruff check --config backend/pyproject.toml experiments/planning` → `All checks passed!`；既有非本票实验测试复跑 `python -m pytest experiments/railway/tests experiments/nlp/tests -q` → `124 passed in 46.29s`。
4. backend 完整检查（`backend` 目录，提交前运行）：
   - `python -m ruff check app tests` → `All checks passed!`
   - `python -m mypy app` → `Success: no issues found in 106 source files`
   - `python -m pytest -q` → 见第 7 节最终复验记录（含首次因临时工作树缺少 `frontend/node_modules` 与 `frontend/dist` 导致既有 `test_dev_proxy`、`test_scripts` 失败的环境原因与复跑结果）。
5. 实验 CLI 复现：`python experiments/planning/cli.py --no-timing` 两次输出结构一致（自动测试断言）；`python experiments/planning/cli.py --repeats 50` 产生第 4 节实际指标，退出码 0，不触网、不调用外部服务/模型生成。

本次未改前端源码，未运行前端构建/视觉回归（不属于本票改动范围）。

## 6. 边界覆盖与未测项

### 6.1 已覆盖边界

- 时间边界：换乘等待 29/30/180/181 分钟（30/180 端点可行，29/181 排除）；跨午夜到达与次日衔接；最短停留 30 分钟恰好满足与 180 分钟边界（179 分钟不足）；跨日时间顺序。
- 同城异站：段内换乘到达 `NKH`、出发 `NJH` 记录 `TRANSFER_STATION_MISMATCH`，不当作同站换乘。
- 余票：3 人仅剩 2 张，P0 记录 `INSUFFICIENT_AVAILABILITY`，P2 前缀剪枝；未知余票保留待核实。
- 价格与预算：票价未知、余票未知保留待核实；未知价格不被预算下界/平均价排除；预算恰好用尽保留；严格超限才剪枝；四种预算作用域（合计/每人、全程/单段、单段指定位置）与局部超支；偏好预算不参与排除。
- 其他：锁定段仅保留原项、锁定后局部修改超预算、多个目标选中同一方案（最低价同时最短耗时）、常量指标与极值重合无除零、并列确定性、贪心失败反例、P1 失败不代表无解。

### 6.2 未实现/未测项

- #17：五维效用归一化与权重评分、Pareto 非支配集、推荐理由合并、最多三套去重推荐、无解最小放宽建议、`recommend_trips` 接口及前端展示均未实现；本票最小排序口径仅供 P0/P1/P2 对照与后续扩展。
- 未做真实在线铁路 API、外部网络查询、DeepSeek 调用或生成时间测量；生产 `PlanningService` 的既有本地模拟/伪造查询集成测试保持通过，但本票实验数据是固定内存候选树，不依赖数据库或铁路服务。
- 未新增数据库表/列/迁移，未实现本地修改 API、保存/续编或订单票务；未改前端、未跑 Playwright 视觉回归。
- 耗时为当前机器固定 50 次均值，机器相关且不构成统计显著性结论；未覆盖大规模随机候选树或更多城市路线。

## 7. 最终复验记录

首次在全新临时工作树运行完整 `python -m pytest -q` 得到：`2 failed, 346 passed in 253.86s (0:04:13)`。两项失败均为临时工作树未携带被 `.gitignore` 排除的前端构建产物，而非本票代码缺陷：

1. `tests/test_dev_proxy.py::test_vite_dev_server_proxies_api_to_backend_on_default_ports`：`frontend/node_modules` 不存在，既有测试要求已安装前端依赖启动 Vite 开发代理。
2. `tests/test_scripts.py::test_setup_first_and_repeated_startup_preserve_data_and_start_check_passes`：`frontend/dist/index.html` 不存在，`scripts/start.ps1 -CheckOnly` 按既有规则报告未找到生产构建。

参照集成分支工作树已有的前端依赖与构建产物，在临时工作树中为被忽略的 `frontend/node_modules` 与 `frontend/dist` 创建本地目录联接（不纳入 git、不改源码）后复跑完整 backend 测试，结果见下方最终记录。

- 复跑：`python -m pytest -q` → `348 passed in 264.79s (0:04:24)`（全部通过；仅临时工作树忽略目录联接不进入 git）。
- 本票相关规划测试复跑：`58 passed in 8.11s`。
- 实验测试：`2 passed in 2.28s`。
- `python -m ruff check app tests`：`All checks passed!`；`python -m mypy app`：`Success: no issues found in 106 source files`；`python -m ruff check --config backend/pyproject.toml experiments/planning`：`All checks passed!`。

本次未改前端源码，未运行前端构建与视觉回归。

W05 代码审查修复后（2026-12-21）复验：P1/P2 候选筛选抽取共享辅助 `_candidate_has_hard_conflict`，保留最后一段叶节点复核口径，行为与节点统计不变；`python -m pytest -q tests/test_planning_search_modes.py tests/test_planning_search_constraints.py tests/test_planning_composition_pruning.py tests/test_planning_constraints.py tests/test_planning_constraints_budget.py tests/test_planning_constraints_transfer.py tests/test_planning_transfer.py tests/test_planning_availability_contract.py tests/test_planning_service.py tests/test_planning_service_integration.py tests/test_planning_demo.py` → `58 passed in 7.88s`；`python -m pytest experiments/planning/tests -q` → `2 passed in 2.24s`；`python -m ruff check --config backend/pyproject.toml experiments/planning` → `All checks passed!`；`python experiments/planning/cli.py --no-timing --output <临时文件>` 退出码 0。完整审查修复记录见 `docs/w05-review-fixes.md`。
