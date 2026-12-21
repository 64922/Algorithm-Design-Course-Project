# W09 票 #26（[T25] 智能体与铁路知识联动）验证记录

本文件记录 W09 #26 的范围、实现补充、逐条验收证据、真实检查命令与结果、失败修复与未测项。默认测试不调用真实 DeepSeek、在线铁路 API 或加载真实 BGE 权重，使用受控模型、临时 SQLite、FakeLocalPredictor 与确定性假编码器/假重排器。

- 分支：`codex/w09-t25`（起点 `26d4736f96d511efff36d0edb9dff1e137e2c1c5`）；审查修复分支：`codex/w09-review-fixes`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w09-t25`；审查修复工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w09-review-fixes`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）
- 原票未改动 `frontend/`、既有截图基准、迁移链、`docs/api.md`、`docs/tools.md`、`docs/database.md`、`docs/agents/implement-spec.md` 或任何 GitHub issue；审查修复新增前端知识画布 Playwright 测试并更新本文件受影响事实；未 push、未合并集成分支。

## 1. 范围与边界

W07 #20/#23 已交付两项只读知识工具、引用校验、主题延续/切换、并行复合查询、来源阅读面板与纯咨询不写状态等能力。本票不重写已确认模块，仅补齐缺口并强化自动化验收：

1. **相对时间修改（新增内部语义字段 `relative_time_shift`）**：
   - `backend/app/nlp/temporal.py`：`extract_relative_time_shift` 只识别带明确时长的相对时间短语（“晚一小时/晚1小时/推迟半小时/晚30分钟/晚半个小时/晚一刻钟/早半小时/提前一小时/晚一个半小时”等），解析 `LATER|EARLIER`、分钟数（中文数字、阿拉伯数字、半小时、一刻钟、一个半小时）与目标段提示 `RETURN|OUTBOUND|SEGMENTS`（按短语所在分句的“返程/回程/回来/返回/去程”推断，避免被另一分句的“去程不变”误导）。纯“早一点/晚一点/晚点/不要太晚”不产生相对时间字段、不补充修改意图、不派发自动修改，交由回答/对比路径澄清（审查修复后行为，原票曾将“早一点/晚一点”归一为 30 分钟）；同时保留避免“一点”被误解析为 01:00 时间窗的保护，不会把“列车晚点半小时”政策咨询识别为相对时间修改。
   - `backend/app/nlp/rules.py`：仅存在明确时长时生成 `StateUpdate(field="relative_time_shift", value={direction, minutes, target_segment})`；非政策/费用/票务办理语境且意图未匹配时补充 `MODIFY_TRIP`；无具体到发时刻窗口，不伪造时间窗。
   - `backend/app/nlp/rule_helpers.py`：`MODIFY_TRIP` 缺失字段检查纳入 `relative_time_shift`，不再误报缺 `change`。
   - `backend/app/conversation/state_updates.py`：`NON_FOCUS_FIELDS` 排除 `relative_time_shift`，不污染工作记忆槽位。
   - `backend/app/agent/trip_plan_fields.py`、`trip_plan_intent.py`：`build_modify_trip_task` 基于当前绑定 `focus["last_canvas"]` 各段已选 `legs` 计算受影响段：LATER 用该段首 leg `departure_at + minutes` 生成 `departure_after`，EARLIER 用末 leg `arrival_at - minutes` 生成 `arrival_before`；无 legs 时回退已有段约束 `departure_after`/`arrival_before` 平移，仍无则不派发修改；`RETURN` 取最后段（两段即第 2 段），`OUTBOUND` 取第 1 段，`SEGMENTS` 在多段往返时不派发（交由回答澄清）、单段时定位该段；若同句还有显式时间窗，既有显式时间窗优先。
   - 该字段是语义内部字段，不新增/修改 REST、DB 或工具契约；`modify_trip` 仍走既有 `PlanChanges`/`ModifyTripInput` 校验与只重查受影响段、锁定其他段的修改用例。
2. **组合/固定计划插问宠物后继续修改**：纯政策咨询轮保持 `focus.last_canvas`、`focus.active_plan`、`result_refs`、`slots`、工作记忆待办与持久计划/票据不变；随后“晚一小时回来”仅修改返程段并递增 revision、更新结果集/画布。
3. **验收证据测试**：新增 3 个测试文件与 1 个共享支撑文件（均在 `backend/tests/`，单文件真实物理行数 ≤500），覆盖 #26 五条验收项；既有知识/状态/规划/工具测试全部保留。

### 1.1 新增/修改文件

| 文件 | 变更 |
| --- | --- |
| `backend/app/nlp/temporal.py` | 相对时间短语解析与“一点”时间窗误匹配规避 |
| `backend/app/nlp/rules.py` | 生成 `relative_time_shift` 更新、意图补全与政策/费用语境隔离 |
| `backend/app/nlp/rule_helpers.py` | `MODIFY_TRIP` 变更字段集合加入 `relative_time_shift` |
| `backend/app/conversation/state_updates.py` | `relative_time_shift` 列入 `NON_FOCUS_FIELDS` |
| `backend/app/agent/trip_plan_fields.py` | 按 `last_canvas` 当前 legs/约束计算相对时间平移 change |
| `backend/app/agent/trip_plan_intent.py` | 合并相对时间平移与显式时间窗（显式优先） |
| `backend/tests/test_w09_t25_relative_time.py` | 相对时间解析、计划器、槽位隔离、缺索引插问后平移返程集成测试 |
| `backend/tests/test_w09_t25_knowledge_linkage.py` | 只读知识工具、学生追问/切题溯源、两日比价+政策并行与知识失败、固定计划插问宠物后修改 |
| `backend/tests/test_w09_t25_plan_safety.py` | 计划场景幻造引用/冲突规则安全、费用咨询只读不办理 |
| `backend/tests/w09_t25_support.py` | 测试语料、受控工具注册表（含写/办理监听）与计数辅助 |

## 2. 逐条验收证据

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | 注册两项只读知识工具；问题、原文版本和证据 ID 可回溯，行内预览与来源阅读按定稿，关闭恢复画布 | `test_w09_t25_knowledge_linkage.py::test_readonly_knowledge_tools_registered_and_no_write_or_ticket_tools`：断言 22 项白名单、`search_railway_knowledge`/`get_knowledge_source` 可用、handler 非空、`ToolMode.READ`、严格入参/出参、无提交/票务写工具且 `prepare_*`/`save_trip` 等仍不可用；`::test_student_followup_keeps_topic_clears_on_switch_with_provenance` 断言引用 `evidence_id=E1`、`version=2026-12-20`、`reader_url` 回读原文含“毕业生”；`::test_fixed_plan_pet_policy_citation_then_relative_return_shift_preserves_state` 断言宠物引用 `E1`/版本/`reader_url` 回读。原票未改前端；审查修复新增 `frontend/tests/w09_knowledge_canvas.py`：正式入口先经真实 `plan_trip` 打开 `ServerPlanner` 行程画布，再问带引用知识问题、点击行内引用打开来源阅读面板并断言原画布被替换，关闭来源后断言原 `ServerPlanner` 画布恢复且版本/计划状态与草稿保留（命令结果见 `docs/w09-review-fixes.md`）。 |
| 2 | 学生优惠票后问“那毕业生呢”沿用主题；改谈另一事项时不携带无关条款 | `test_w09_t25_knowledge_linkage.py::test_student_followup_keeps_topic_clears_on_switch_with_provenance`：原始问题保留为“那毕业生呢？”，`followed_from` 指向“学生优惠票怎么买？”，`topic=STUDENT_TICKET`，补全保留毕业生+学生优惠票，引用 `E1` 原文含毕业生且版本可回读；改问“退票费怎么收？”后 `topic=REFUND`、`topic_changed=true`、`cleared_context` 非空、条件仅为 `{"policy_topic":"REFUND"}` 且补全问题不再含学生/毕业生。既有 `test_knowledge_qa_resolution.py`、`test_knowledge_qa_chat.py`、`test_knowledge_qa_api.py` 保持通过。 |
| 3 | “比较周五周六票价，顺便查退票规定”可独立并行，比较等待两次查询成功，检索失败仍交付有效价格 | `test_w09_t25_knowledge_linkage.py::test_compare_two_days_and_policy_parallel_knowledge_failure_still_delivers_prices`：三次工具调用共用 `threading.Barrier(3)` 包装 handler，证明两次 `search_trains` 与 `search_railway_knowledge` 真实重叠启动；断言全部工具 `task.started` 早于首个工具 `task.completed`；知识索引缺失任务 `FAILED` 且错误码 `KNOWLEDGE_INDEX_UNAVAILABLE`；两次查车均 `COMPLETED`，模型调用恰一次，工具上下文中两日 `2026-12-25`/`2026-12-26` 均有有效车次结果，两日查车完成事件早于首个 `message.delta`；执行轨迹状态为 `COMPLETED, COMPLETED, FAILED`。既有 `test_runs_tools.py::test_compare_partial_failure_still_answers...` 与 `test_runs_tools_policy_cancel.py` 保持通过。 |
| 4 | 固定计划验证组合方案时插问宠物规定，随后“晚一小时回来”仍定位正确返程；纯咨询不改变票据、计划或待办 | `test_w09_t25_relative_time.py::test_plan_pet_policy_missing_index_then_relative_return_shift_only_touches_return`（知识索引缺失场景）与 `test_w09_t25_knowledge_linkage.py::test_fixed_plan_pet_policy_citation_then_relative_return_shift_preserves_state`（知识可用且引用核验通过场景）：真实 `plan_trip` 生成固定两段往返计划并植入 `pending_operation`；插问“宠物规定是什么”后计划 revision/legs、工作记忆待办、`last_canvas`、`active_plan`、`result_refs`、`slots`、订单/票据计数均不变，无写/办理工具调用；随后“晚一小时回来”仅更新返程段 `departure_after`（原返程首 leg 出发时间 +60 分钟），去程车次/出发时间不变，返程切换到更晚车次，revision 1→2，`canvas.updated` 恰一次，`active_plan` 与 `result_refs` 更新至 revision 2，待办保持未确认，未生成订单/票据。`test_w09_t25_relative_time.py` 另覆盖明确时长解析变体、显式时间窗优先、无 legs 约束回退、多段歧义不派发、`relative_time_shift` 不进入工作记忆槽位，以及“晚一点回来/早一点回来/晚点/不要太晚/推荐晚一点的方案”不产生相对时间字段、不误解析 01:00 时间窗、不派发 `modify_trip`（交由回答/对比路径澄清）。 |
| 5 | 模型幻造引用、冲突规则和缺索引均不输出虚假结论；费用咨询不触发办理 | 幻造/冲突：`test_w09_t25_plan_safety.py::test_plan_scenario_forged_citation_and_conflicting_rules_safe_without_plan_changes` 在已有计划+待办上下文下，模型给出 `[E9]` 被引用存在性校验阻断（`BLOCKED/INVALID_CITATION`，最终答复不含 E9 与虚假费率、给出 12306 入口、`citations=[]`）；“列车已经开了还能退票吗？”返回 `CONFLICT/NEEDS_CLARIFICATION` 澄清（含晚点/停运/普通情形与 12306 入口、不展示模型确定结论、`citations=[]`）；两轮均不改计划/待办/订单/票据，仅运行 `search_railway_knowledge`。缺索引：上条 #4 的索引缺失用例与既有 `test_chat_knowledge_forged...` 等验证不输出虚假结论。费用咨询：`test_w09_t25_plan_safety.py::test_fee_consultation_is_read_only_without_prepare_write_pending_order_or_plan_changes` 对“退票要多少钱”“改签手续费多少”在已有计划上下文中执行，监听并强制 `prepare_booking`/`prepare_refund`/`prepare_change`/`save_trip`/`rename_trip`/`copy_trip`/`delete_trip`/`estimate_fee` 均未被调用，工具执行轨迹无这些工具，`pending_operation` 为空且工作记忆不变，计划 revision/legs、`active_plan`/`last_canvas`/`result_refs`/`slots` 与订单/票据计数不变。 |

## 3. 真实检查命令与结果

所有命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`：

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 190 source files` |
| `python -m pytest -q tests/test_w09_t25_relative_time.py tests/test_w09_t25_knowledge_linkage.py tests/test_w09_t25_plan_safety.py` | `10 passed in 9.93s` |
| `python -m pytest -q`（受影响既有知识/状态/规划/规划画布/工具/业务语义/计划测试 33 个文件） | `214 passed in 91.17s (0:01:31)` |
| `python -m pytest -q`（全量） | `597 passed in 408.49s (0:06:48)` |
| 行数检查（`backend/app`、`backend/tests` 全部 `.py` 真实物理行数） | 无超过 500 行文件（新增测试 `test_w09_t25_relative_time.py` 416、`test_w09_t25_knowledge_linkage.py` 409、`test_w09_t25_plan_safety.py` 290、`w09_t25_support.py` 223；`rules.py` 499、`temporal.py` 359）；仓库根 `.py/.ts/.tsx` 扫描仅既有 #12 文件 `experiments/railway/tests/test_live.py`（560）、`test_validation.py`（597）超过 500，非本票文件且未修改 |

受影响的既有定向集合包含：`test_knowledge_qa_resolution.py`、`test_knowledge_qa_validation.py`、`test_knowledge_qa_api.py`、`test_knowledge_qa_chat.py`、`test_knowledge_qa_review_fixes.py`、`test_knowledge_api.py`、`test_runs_tools.py`、`test_runs_tools_policy_cancel.py`、`test_runs_tools_trace.py`、`test_state_tracking.py`、`test_state_tracking_integration.py`、`test_context_builder.py`、`test_w06_tool_state_integration.py`、`test_w06_tool_state_records.py`、`test_w06_context_rolling.py`、`test_w06_reference_priority_conflicts.py`、`test_w08_plan_canvas_planner.py`、`test_w08_plan_canvas_flow.py`、`test_w08_plan_canvas_modification.py`、`test_w08_plan_canvas_api_tools.py`、`test_w08_review_fixes.py`、`test_tool_registry_graph.py`、`test_tool_planner.py`、`test_business_semantics.py`、`test_business_semantics_assist.py`、`test_business_semantics_review_fixes.py`、`test_runs_semantics.py`、`test_semantics_state_persistence.py`、`test_trips_domain.py`、`test_trips_service.py`、`test_trips_schema.py`、`test_trips_passengers.py`、`test_trips_save_atomic.py`。

## 4. 失败与修复记录

1. **“晚一点/早一点”被时间解析误识别为 01:00**：新增相对时间测试首次失败，`extract_times` 把“晚一点回来”中的“一点”解析为 `departure_time_window=01:00`，与相对时间修改冲突。修复：`temporal.py` 在时钟正则匹配阶段跳过紧跟在“早/晚/推/迟/延/后/顺/移/前”等方向词后的“一点”（限定 hour=“一”且无分钟、非冒号时间），既保留真正“上午一点/晚上一点”等时刻，又消除虚假时间窗。
2. **修复首次过度跳过导致既有冲突测试回归**：初版跳过条件包含“后”字，误跳“明天九点以后八点前”中的“八点前”，导致 `test_business_semantics.py::test_conflicts_do_not_produce_writable_updates` 失败（`contradictory.applied` 变成 True）。将条件收紧为仅 hour=“一”且无分钟的“一点”后，该既有测试与新增相对时间测试全部恢复通过（48 passed）。
3. **策略/费用语境误触发相对时间修改风险**：实现时将 `QUERY_POLICY`/`ESTIMATE_FEE`/票务办理类意图视为隔离语境，不生成 `relative_time_shift`，也不因“提前”等词补 `MODIFY_TRIP`；测试断言“列车晚点半小时还能退票吗”“退票规定是什么，提前一小时退票费怎么收”均不产生相对时间字段/修改。
4. **Ruff**：修复 `rules.py` 导入排序（`app.nlp.schemas` 与 `app.nlp.temporal` 顺序）、测试循环变量遮蔽 `text`、未使用变量/导入；最终 `All checks passed!`。

## 5. 未测项与待用户知悉

- **前端与 Playwright/视觉回归**：原票未修改 `frontend/`，未运行前端 lint/tsc/Vitest/build 或 Playwright 视觉回归；审查修复新增 `frontend/tests/w09_knowledge_canvas.py` 并在本工作树重新运行前端 lint/tsc/Vitest/build 与 Playwright（含 `knowledge_qa.py`、`w09_knowledge_canvas.py`、既有 `planner.py`/`comparison.py`/`preview.py`/`w08_plan_canvas.py`/`w09_compare.py`/`chat.py`/`streaming.py`），结果见 `docs/w09-review-fixes.md`；未改任何截图基准。
- **真实外部服务**：未调用真实 DeepSeek、在线铁路 API 或加载真实 BGE 权重/重排模型；引用校验、主题延续、冲突规则与费用咨询只读均通过受控模型、确定性假编码器/重排器与本地合成语料验证，未验证真实模型输出分布与真实检索质量。
- **#25 组合采用协议**：本分支不含 #25 的 `compare_trips`/`recommend_trips` 启用与组合采用 PATCH selection 实现；本票“固定组合方案”以真实 `plan_trip` 生成并选定的固定往返区间（去程/返程各自选定车次）及预置 `last_canvas`/`active_plan` 表达，未通过 #25 组合采用入口端到端验证。合并 #25 后“第N套去程配第M套返程”文本采用仍由 #25 负责，本票的相对时间修改只读取 `last_canvas` 当前段 legs，可与新组合自然衔接。
- **票务表/订单**：W10/W11 之前的当前迁移链尚未交付 `orders`/`tickets` 表；只读边界通过“无写/办理工具 handler 与调用监听、工具执行轨迹仅知识检索或为空、`pending_operation` 为空/不变、`sqlite_master` 不存在的订单票据表计数为 0、计划 revision/legs 与会话焦点不变”验证，未验证真实票务表写入后保持不变（表尚未存在）。
- **“晚一点/早一点”等模糊相对时间（审查修复后）**：不再归一为 30 分钟、不生成 `relative_time_shift`、不派发自动修改；仅明确时长（一小时/半小时/30分钟/一刻钟/一个半小时等）触发相对时间修改，模糊表达交由回答/对比路径澄清。解析、规则、计划器与文档均已在 `docs/w09-review-fixes.md` 记录。
- **其余**：未运行 `scripts/check.ps1` 完整汇总；未修改或关闭 GitHub issue；未 push 或合并集成分支。
