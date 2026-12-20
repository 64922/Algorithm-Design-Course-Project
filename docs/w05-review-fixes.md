# W05 代码审查修复记录（#16 / #19 / #22）

本文件记录 W05 代码审查后对三票的修复范围、逐项结果、真实测试命令与未测/待用户确认项。分支 `codex/w05-review-fixes` 基于集成分支 `codex/railmind-integration` 的 `9d475d3`；未修改主工作树，未推送、未合 main、未修改或关闭 issue；未越界实现 #17/#20/#21/#23。

## 1. 逐项修复与验收证据

| 审查问题 | 修复结果 | 测试/证据 |
| --- | --- | --- |
| A1 #22 实际用量同源缺失 | `RedactedSummary` 新增 `usage`（未知显式为 `null`，不补零）与诊断字段 `error_type`；工具 `task.started/completed/failed/skipped/cancelled` 事件携带 `usage: null`；`RunManager.execution_trace(run_id)` 返回同一 run 的 `agent_runs.token_usage` 实际用量与各任务脱敏记录（`TaskExecutionRecord.usage`/摘要），`tool_executions` 保持只读列表；答案任务 `answer_generation` payload 与无工具轮既有事件序列保持完全不变 | `test_runs_tools_trace.py::test_execution_trace_and_task_events_carry_same_source_usage_without_fabrication`、`...unknown_usage_stays_null_and_no_tool_events_unchanged` |
| A2 #22 失效版本未拒绝 | `state_stage` 严格校验 `result_refs` 并在 `build_agent_context` 建立 `trip_revisions` 绑定；`task_graph_scope` 递归校验嵌套 `plan.revision` 及对象 revision，必须等于服务端绑定版本；过期或未绑定（含仅与 `state_revision` 相同数字的伪造版本）以 `REVISION_CONFLICT` 拒绝；`plan.id` 归属及嵌套对象授权同时校验 | `test_tools_review_hardening.py::test_nested_plan_revision_requires_bound_current_version_and_rejects_stale_or_unbound`、`test_runs_tools_trace.py::test_runtime_tool_stage_binds_trip_revision_from_state_and_rejects_stale` |
| B3 #19 检索阈值/门控破坏前十契约 | 恢复适用范围与时效过滤后 BM25 与 BGE 各取前 10，删除未校准阈值候选过滤与“向量为空即清空 BM25”门控；0.45 仅作充分性支持信号，无证据时保留 `trace.bm25/vector/rrf` 但 `items=[]`、`reranked=false`、`final_chunk_ids=[]`、`sufficiency=NONE`、`NO_RESULT`；编码器缺失/设备失败降级 BM25-only 仍返回合法候选并标 `degraded=true`；否定条件、冲突、同条多片段、交叉引用测试保持通过 | `test_rag_hybrid_retrieval.py`（含更新后的无证据/轨迹断言）、`test_rag_hybrid_degradation.py::test_encoder_failure_or_missing_model_degrades_to_bm25_with_sanitized_reason` |
| C4 文件超 500 行 | 生产拆分：`manager.py` → `manager_lifecycle.py`、`task_graph.py` → `task_graph_scope.py`/`task_errors.py`、`tool_scheduler.py` → `tool_outcome.py`；新增 `primitives.py`/`tool_contract.py`。测试拆分：`test_runs_tools.py` → `test_runs_tools_policy_cancel.py`/`test_runs_tools_trace.py`，`test_tool_scheduler.py` → `test_tool_scheduler_failures.py`/`test_tool_scheduler_store.py`，共享 `tools_api_support.py`/`scheduler_test_support.py`；新增 `test_tools_review_hardening.py`。检查本波触及的 `backend/app`、`backend/tests` 全部 `.py` ≤500 行，未删减既有测试覆盖，公共导入兼容；`experiments/railway/tests` 中既有 >500 行文件不属于本波触及范围，未改动 | 行数脚本检查 `backend/app`、`backend/tests` 无 >500 输出；拆分前后测试断言保留并复跑通过 |
| C5 结构化 JSON 边界与类型越权 | `state_stage` 使用 Pydantic `ConversationBinding`/`ResultRef` 严格校验，损坏的 `slots`/`focus`/`result_refs`/`revision` 安全降级并记录脱敏日志；损坏数据测试不崩溃。`extract_produced_ids` 按对象类型返回 `trip/order/candidate/option/ticket/passenger` 集合，`_allowed_for` 只合并同类型产出；跨类型 ID 注入被拒绝（含调度器依赖绑定路径） | `test_tools_review_hardening.py::test_state_stage_validates_boundary_and_degrades_corrupted_rows_safely`、`test_build_agent_context_ignores_invalid_refs_and_conflicting_revisions`、`test_upstream_produced_ids_are_typed_and_cross_type_injection_is_rejected`；`test_tool_scheduler_failures.py::test_scheduler_rejects_cross_type_upstream_id_injection` |
| C6 吞错与诊断上下文 | 工具 handler/`task_obj.result()` 异常记录脱敏日志（`run_id`/`task_id`/`tool`/异常类名，不含参数/路径/异常文本），摘要与 `task.failed` 保留 `error_type`；非法输出标 `INVALID_OUTPUT`；`start_task_execution` 唯一约束冲突记录日志并返回 `False`，调度器使任务明确 `FAILED`（`DuplicateTaskExecution`）且不派发 handler；`tool_stage` 区分 `TaskGraphError` 计划校验、`SQLAlchemyError` 依赖不可用（`TOOL_DEPENDENCY_UNAVAILABLE`）与非预期异常（`TOOL_EXECUTION_FAILED`），不再一律伪装成 `TOOL_PLAN_REJECTED`；检索适配器仅降级已定义 `ModelRuntimeError`/`ModelOutputError`，其他异常记录日志并明确 `FAILED`，不误归因为模型缺失/显存不足 | `test_tool_scheduler_failures.py`（异常日志与摘要诊断）、`test_tool_scheduler_store.py`（唯一约束、重复启动、非法输出）、`test_tools_review_hardening.py::test_tool_stage_distinguishes_dependency_failures_from_plan_rejections`、`test_rag_hybrid_degradation.py::test_unexpected_retrieval_exception_fails_clearly_without_model_misattribution` |
| C7 配置覆盖缺陷 | `RunManager` 保存构造时 `max_read_concurrency`，`set_tool_registry` 再用该配置重建调度器（不再硬编码 4） | `test_tools_review_hardening.py::test_set_tool_registry_preserves_configured_read_concurrency` |
| D 顺手修复（范围克制） | `model_runtime.py` 抽取共享懒加载/锁/GPU 回退/失败缓存基类（默认批量、降级文案与缺失模型原因码保持）；新增 `app/tool_contract.py` 统一 `ToolStatus/ToolError/ToolResult` 并由铁路/RAG 明确重导出，调度器严格使用 `ToolResult` 不再 `getattr` 鸭子类型；`task_graph`/`tool_stage` 共用 `parse_uuid`；`execution_store` 两函数共用终态更新辅助；`tool_registry` 收敛为单一 22 项工具目录；`planning/search.py` P1/P2 共用 `_candidate_has_hard_conflict`（行为/节点统计不变），P2 最后一段保持叶节点复核以保留 W04 冲突解释输出并在代码/文档说明；取消时等待信号量尚未开始的任务保持未派发（无事件/记录），测试与文档明确 | 对应文件改动与定向测试；规划 58 项、实验 2 项复跑通过 |
| E 契约待用户知悉项 | 未自行回退或扩大既有接口：`conditions: dict[str,str]`、`degraded_reasons` 放 `data`、Evidence/轨迹扩展字段、`get_knowledge_source` 的 `rank=null`/耗时字段、两个 BGE 模型目录配置名均保留原状，继续等待用户确认 | 见下方第 3 节 |

## 2. 真实检查命令与结果

环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）。工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w05-review-fixes`。默认测试不联网、不调用付费模型/外部铁路接口、不加载真实 BGE 权重。

| 命令（工作目录） | 真实结果 |
| --- | --- |
| `python -m ruff check app tests`（`backend`） | `All checks passed!` |
| `python -m mypy app`（`backend`） | `Success: no issues found in 135 source files` |
| `python -m pytest -q`（`backend`；临时为被忽略的 `frontend/node_modules`、`frontend/dist` 建立到主工作树的 junction，已在完成后移除） | `412 passed in 318.02s (0:05:18)`（首次并行启动时 junction 尚未就绪导致 `test_dev_proxy` 环境失败；junction 就绪后全量复跑全部通过） |
| `python -m pytest -q tests/test_rag_index.py tests/test_rag_hybrid_retrieval.py tests/test_rag_hybrid_degradation.py tests/test_rag_tools.py tests/test_knowledge_api.py tests/test_knowledge_cli.py tests/test_knowledge_database.py tests/test_knowledge_import.py tests/test_startup.py tests/test_config.py`（`backend`） | `73 passed in 71.60s (0:01:11)` |
| `python -m pytest -q tests/test_planning_search_modes.py tests/test_planning_search_constraints.py tests/test_planning_composition_pruning.py tests/test_planning_constraints.py tests/test_planning_constraints_budget.py tests/test_planning_constraints_transfer.py tests/test_planning_transfer.py tests/test_planning_availability_contract.py tests/test_planning_service.py tests/test_planning_service_integration.py tests/test_planning_demo.py`（`backend`） | `58 passed in 7.88s` |
| `python -m pytest experiments/planning/tests -q`（仓库根） | `2 passed in 2.24s` |
| `python -m ruff check --config backend/pyproject.toml experiments/planning`（仓库根） | `All checks passed!` |
| `python experiments/planning/cli.py --no-timing --output <临时文件>`（仓库根） | 退出码 `0`，输出结构固定 JSON |
| 定向新/改动测试：`python -m pytest -q tests/test_tools_review_hardening.py tests/test_runs_tools_trace.py tests/test_runs_tools.py tests/test_runs_tools_policy_cancel.py tests/test_tool_scheduler.py tests/test_tool_scheduler_failures.py tests/test_tool_scheduler_store.py tests/test_tool_registry_graph.py tests/test_tool_planner.py tests/test_tool_bindings.py`（`backend`） | `40 passed in 24.55s` |

## 3. 未测项与待用户决定

- **待用户确认的 #19 契约/配置扩展**（本次未回退、未扩大，继续保留文档“待用户知悉”标记）：
  1. `search_railway_knowledge.conditions` 选定为 `dict[str,str]`（最多 16 条，键/值长度 64/200，仅 `refund_reason` 参与充分性识别）。
  2. `degraded_reasons` 放入 `data` 而不扩大公共结果信封。
  3. `Evidence`/`trace` 的扩展字段（`rank_source`、`rrf_rank`、`bm25_rank`、`vector_rank`、`rerank_score`、`expanded_from`、`expansion_reason`、`elapsed_ms`、`trace.*`）。
  4. `get_knowledge_source` 的 `rank=null` 与耗时字段。
  5. 两个本地 BGE 模型目录配置 `RAILMIND_KNOWLEDGE_EMBEDDING_MODEL_DIR`、`RAILMIND_KNOWLEDGE_RERANKER_MODEL_DIR` 及默认值。
- **真实 BGE 权重**：未在本次修复中重新加载权重跑真实模型；`docs/rag-hybrid-retrieval.md` 第 6 节表格保留 #19 验收时的原始记录并注明修复后候选/轨迹语义变化。本次仅使用既有离线假编码器/假重排器测试与真实索引格式校验；真实模型旧答案/新门控表现需后续在权重环境复核。
- **真实 DeepSeek / 外部铁路接口**：未调用，仅使用受控流模型和本地模拟数据；真实模型对工具上下文的遵循情况不在本次修复测试范围。
- **前端**：未改动 `frontend/` 源码、基准或构建脚本，未重跑前端 lint/tsc/Vitest/Playwright 视觉回归；全量 backend pytest 期间仅为缺失的被忽略 `frontend/node_modules`/`frontend/dist` 建临时 junction，完成后移除且未进入提交。
- **`scripts/check.ps1` 完整脚本**：未运行包含前端构建/Playwright 的完整脚本；已运行其覆盖的后端 Ruff/mypy/pytest 与规划实验等离线可行项。NLP/铁路离线的其他实验测试未在本次修复中重复运行（未修改相关源码/实验数据）。
- **其他票范围**：#17（Pareto/推荐）、#20（知识引用生成）、#21（R0～R3 30 题实验）、#23（对话状态追踪）均未越界实现。
