# W11 #32 算法实验室真实数据接入验证记录

本文件记录 `#32`（[T29] 算法实验室真实数据接入）的范围、实现、逐条验收对应测试、实际命令结果、失败修复记录、未测项与待用户确认项。默认自动化测试不联网、不调用真实 DeepSeek 或在线铁路 API、不加载真实大模型权重、不启动训练、不消耗外部额度。

- 分支：`codex/w11-t29`（起点 `9a47c9b0572bff90a9f47b59de54fb96a8cc5685`，基于集成分支 `codex/railmind-integration`）
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w11-t29`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）
- 范围：只接入已定稿的只读算法实验室，不改离线 `frontend/src/studio/Lab.tsx`、`Studio-2/3/4.html` 与 `studio-2/3/4.png` 截图基准；不改既有离线实验算法与产物；不碰 W11 #29 的实现；未新增数据库迁移（head 继续为 `0007_orders_ticketing`）。

## 1. 实现概览

| 层级 | 文件 | 职责 |
| --- | --- | --- |
| 配置 | `backend/app/core/config.py` | 新增 `Settings.experiments_dir`（环境变量 `RAILMIND_EXPERIMENTS_DIR`，默认 `artifacts/experiments`，不提交大产物） |
| 实验读取 | `backend/app/laboratory/experiments.py`、`experiment_counterexamples.py`、`schemas.py` | 扫描/校验统一 `experiment_run.json`，输出列表诊断、版本配置、样本分母、指标、资源；详情读取反例（NLP `error_cases.jsonl`、RAG `metrics.failures` + `results.json`）与分页；路径越界/损坏跳过并可诊断；不暴露绝对路径；只读不训练 |
| NLP 预览 | `backend/app/laboratory/nlp.py`、`schemas.py` | 复用应用装配的 `SemanticService` 与规则；区分 `PREDICTED`/`RULE_ONLY`/`DEGRADED`、真实预测与规则演示；真实实体半开区间、归一化槽位；只读 `evolve_conversation_state` 预览上一轮→本轮状态差异；无概率时 `confidences=null` |
| 执行追踪 | `backend/app/laboratory/trace.py`、`app/agent/tool_registry.py` | 只读复用 `agent_runs` + `tool_executions` 脱敏轨迹（与 SSE `task.*` 同源）：实际工具 DAG、中文任务名、依赖、状态、任务耗时、首尾总耗时、`token_usage`（缺失 `null`）；保留取消/部分失败/跳过；仅返回错误码/异常类名/阻塞依赖等脱敏字段 |
| 检索分析 | `backend/app/laboratory/retrieval.py`、`retrieval_search.py`；`agent/tool_stage.py`、`manager.py`、`manager_persist.py`、`repository.py` | 从同轮真实 `search_railway_knowledge` 输出构建严格 `RetrievalAnalysisSnapshot`（补全问题/条件、BM25/BGE/RRF 前10、重排前6、最终证据摘录、充分性、耗时、降级原因、无依据/不可用/失败），成功轮次经既有 `persist_assistant_message` 事务写入 `focus["retrieval_analyses"]`（最多 8 个 run）；新增只读诊断检索复用生产补全与知识检索服务，不写库/不持久化 |
| REST | `backend/app/api/laboratory.py`、`router.py` | 实现 `GET /api/experiments`、`GET /api/experiments/{id}`；新增只读 `GET /api/lab/nlp/parse`、`GET /api/lab/conversations/{id}/trace`、`GET /api/lab/conversations/{id}/retrieval`、`GET /api/lab/retrieval/search`；参数校验与 404/422 错误体 |
| 前端服务 | `frontend/src/services/lab.ts`、`labProtocol.ts`、`labRetrievalProtocol.ts` | 严格解析、camelCase、可注入 `fetchImpl`、`ApiError` 传播、拒绝未知字段/非法枚举 |
| 前端页面 | `frontend/src/studio/ServerLab.tsx`、`labModel.ts`、`main.tsx` | 正式入口复用 `Lab` 已验收 DOM/class/样式与四个标签页：NLP 标记/槽位/状态差异与模式徽标、真实执行追踪流与详情、检索分析排名/证据/耗时/降级/无依据、实验表/诊断/配置/分母/指标/资源/反例分页；加载/空/错误重试；支持 URL `lab_conversation`/`conversation_id` 与 `lab_run`/`run_id` 只读查看；`main.tsx` 仅 3 行条件接线，普通对话不展示调试数据 |
| 文档 | `docs/api.md`、`docs/database.md`、本文件 | W11 #32 只读契约、配置、focus 保留键与验证记录，均标明“待用户知悉” |

## 2. 逐条验收对应证据

| 验收标准 | 实现与自动化证据 |
| --- | --- |
| 1) 展示预测多意图、实体原文半开区间、状态差异，区分规则演示、真实预测、未运行及降级，不伪造置信度 | 后端 `backend/tests/test_laboratory_nlp.py`（4 项）：真实预测返回多意图/概率/半开区间 `text[start:end]==text`；本地模型缺失标 `RULE_ONLY`/`NOT_RUN`/`RULE_DEMO` 且 `confidences=null`、`entities=[]`；推理失败标 `DEGRADED`；模型 OK 但无概率时 `confidences=null`；带 `conversation_id` 时用真实工作记忆计算状态差异且会话状态/表计数不变；空白/超长 422、未知会话 404。前端 `frontend/src/services/lab.test.ts` 与 `frontend/src/studio/labModel.test.ts` 覆盖解析、区间标注、模式标签、缺失值未知；`frontend/tests/w11_lab.py` 在正式入口点击示例断言“规则演示”“未提供预测置信度”、`.sxMarked mark`、槽位与状态差异可见。 |
| 2) 复用聊天进度事件呈现实际 DAG、任务名、依赖、状态、耗时、总耗时及 Token，缺失标未知，不输出私有推理或敏感参数 | 后端 `backend/tests/test_laboratory_trace.py`（4 项）：真实两任务 DAG 依赖/中文任务名/任务耗时/总耗时/Token 与 SSE `task.completed` 的 `tool/display_text/depends_on/duration_ms` 和 `run.completed` 一致；部分失败保留 `FAILED` + 依赖 `SKIPPED`（`blocked_by`）且错误消息里的伪造密钥不出现在响应、无 `params` 字段；模型异常无 Token 时响应 `token_usage=null` 且终态 `run.failed`；在途取消保留 `CANCELLED` 任务/执行与 `run.cancelled`，并断言 `task.cancelled` 存在；无执行返回 `NO_RUNS`，越权 run/未知会话 404。前端 `lab.test.ts` 覆盖追踪严格解析与 Token 缺失 `null`；`w11_lab.py` 在真实对话后核对 `/api/lab/.../trace` 与 `/api/runs/{id}/events` 任务状态、耗时一致，并断言页面显示“检索铁路知识”“依赖”“总耗时”“Token”。 |
| 3) 展示补全问题、各路排名、融合、重排、最终引用、耗时与无依据情形 | 后端 `backend/tests/test_laboratory_retrieval.py`（5 项）：同轮真实知识问答经 `search_railway_knowledge` 写入 `focus["retrieval_analyses"]` 后可读，验证 `original_query/resolved_query/conditions`、BM25/BGE 前10、RRF、重排、`final_chunk_ids` 与最终证据一致、六项耗时、`REAL` 模式、摘录 ≤300 字且无完整正文/绝对路径；无检索会话返回 `NO_RETRIEVAL`、指定无快照 run 返回该 run 的 `NO_RETRIEVAL`、跨会话 run 404；只读诊断端点覆盖 `REAL`、无依据 `NO_RESULT/NO_EVIDENCE`（保留候选轨迹、空证据）、需澄清 `NEEDS_INPUT/NEEDS_CLARIFICATION`（`conditions.refund_reason`）、重排异常 `DEGRADED_RRF_FALLBACK`（`reranked=false`、`trace.rerank=null`、`RRF_FALLBACK` 证据）及缺索引 `UNAVAILABLE`；同轮对话在索引缺失时也记录 `UNAVAILABLE` 快照且不伪造证据。前端 `lab.test.ts` 覆盖读取/诊断解析与降级字段；`w11_lab.py` 在正式入口断言“同轮会话快照”“降级（重排失败，回退 RRF）”“原问题/补全问题/BGE/RRF/最终引用/售票窗口退票”，再运行只读诊断“量子纠缠火星旅行”断言“无依据（未生成引用）”“无最终证据”且诊断不新增会话。 |
| 4) 通过只读实验契约展示 E0～E3、R0～R3、P0～P2 的版本配置、样本分母、指标、资源和反例；空结果可诊断，页面不触发训练 | 后端 `backend/tests/test_laboratory_experiments.py`（5 项）：根目录缺失成功空列表 + `ROOT_MISSING`；有效记录按 `created_at` 降序、版本/种子/样本分母/指标/资源/config 脱敏；损坏 JSON、越界 `artifact_path` 跳过并给相对路径 `INVALID_ARTIFACT` 诊断；缺失预期 E0～E3/R0～R3/P0～P2 给 `EXPECTED_ARTIFACT_NOT_FOUND`；详情 `limit/offset` 分页、NLP `error_cases.jsonl` 截断、RAG `metrics.failures` + `results.json` 题面/期望/实际、无来源 `NO_COUNTEREXAMPLE_SOURCE`、不存在 404、损坏可识别 id 422；列表/详情请求前后产物文件大小与 mtime 不变。前端 `labModel.test.ts` 验证 E/R/P 行与缺失诊断、分母/指标格式；`w11_lab.py` 用临时 fixture 断言 E0 真实指标 `0.9224/379`、R3 `96.759 ms`/`23/24`、P0～P2 行“未找到实验产物”与 `EXPECTED_ARTIFACT_NOT_FOUND` 诊断、E0 详情“样本分母”“sample_count=379”“版本配置”“反例”内容，并核对页面操作前后产物哈希不变、会话数量不变。另手工以只读方式指向主仓库真实产物验证：列表 5 项（`nlp-e3/e2/rag-r0-r3/nlp-e1/nlp-e0`）、NLP/检索详情分母与反例总数真实读取、`planning-p0` 为 404；未写入主仓库或产物目录。 |
| 5) 核对示例与真实结果隔离、取消及部分失败、同轮追踪一致性和截图基准；新增读取契约须先确认 | 离线 `Lab.tsx` 未改，`tests/studio.py` 复跑 `Studio-2/3/4` 截图基准与离线交互通过（`studio OK`），正式 `ServerLab` 只在 `formal` 条件渲染，普通对话界面不变；正式实验室初始 NLP/检索为空态，示例按钮只发真实只读请求，不渲染离线示例解析/示例 trace/示例实验表；`w11_lab.py` 覆盖取消由后端用例覆盖、部分失败追踪在 `test_laboratory_trace.py`、同轮 trace 与 SSE 一致性、检索快照与 `focus` 同 run、失败/取消不提交快照（后端用例 + 代码路径）；新增契约与配置/保留键已在 `docs/api.md`、`docs/database.md` 明确标“待用户知悉”，未获得用户确认前按实现补充记录。 |
| 6) 以用户可观察结果或可复现实验验证，补充自动化用例；使用独立环境运行检查；提交验证记录、失败原因和未测项 | 见第 3 节真实命令结果；新增后端测试 18 项、前端 Vitest 8 项（`lab.test.ts` 5 + `labModel.test.ts` 3）、Playwright `frontend/tests/w11_lab.py`；全量后端 `705 passed`、前端 21 文件/102 测试通过；行数检查所有 `.py/.ts/.tsx` ≤500；默认不消耗外部额度。 |

## 3. 实际检查命令与结果（2026-12-22，独立 `railmind` 环境）

| 命令（工作目录） | 真实结果 |
| --- | --- |
| `python -m ruff check app tests`（`backend`） | `All checks passed!` |
| `python -m mypy app`（`backend`） | `Success: no issues found in 234 source files` |
| `python -m pytest -q tests/test_laboratory_experiments.py tests/test_laboratory_nlp.py tests/test_laboratory_trace.py tests/test_laboratory_retrieval.py`（`backend`） | `18 passed in 12.94s`（含新增失败轮次不提交检索快照用例） |
| `python -m pytest -q tests/test_runs_tools_trace.py tests/test_runs_semantics.py tests/test_runs_tools_policy_cancel.py tests/test_knowledge_qa_chat.py tests/test_state_tracking_integration.py tests/test_config.py tests/test_startup.py`（`backend`） | `40 passed in 26.95s` |
| `python -m pytest -q`（`backend` 全量，最终复跑） | `705 passed in 349.57s (0:05:49)` |
| `npm run lint`（`frontend`） | 通过（ESLint 无输出错误） |
| `npx tsc --noEmit`（`frontend`） | 通过（无类型错误） |
| `npm test`（`frontend`） | `21 passed (21)` 文件，`102 passed (102)` 测试 |
| `npm run build`（`frontend`） | 通过（`dist/index.html` 7,536.94 kB，含 `previews.mjs` 生成离线入口副本） |
| `python tests/w11_lab.py`（`frontend`，使用本地 mock OpenAI、临时 SQLite/索引/实验产物 fixture、Edge headless） | 退出码 0，输出 `w11 lab OK: NLP preview, real trace, retrieval analysis, experiment artifacts`；正式截图写入 `frontend/test-results/w11-lab-formal.png` |
| `python tests/studio.py`（`frontend`，离线 `Studio-2/3/4` 截图基准 + 正式入口回归） | 退出码 0，输出 `studio OK`；未修改任何既有基准图 |
| 只读真实产物抽查（`backend` 内 TestClient，`experiments_dir` 指向主仓库 `artifacts/experiments`） | 列表 200、5 个真实记录、诊断含 `EXPECTED_ARTIFACT_NOT_FOUND`；`nlp-e0` 379 样本/反例 153（`error_cases.jsonl`），`nlp-e3` 379/反例 53，`rag-r0-r3` 30 题/分母 `30/24/6`/反例 14（`metrics.failures`），`planning-p0` 404；未写入主仓库或产物 |
| 行数检查（`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 全部 `.py/.ts/.tsx`） | 无超过 500 行的文件（`main.tsx` 482 行；`ServerLab.tsx` 497 行；`labProtocol.ts` 491 行；`labRetrievalProtocol.ts` 256 行；`experiments.py` 357 行；`experiment_counterexamples.py` 220 行） |

## 4. 失败与修复记录（如实记录）

- TDD 红灯：先写 `test_laboratory_experiments.py` 后运行 5 项全部失败（`/api/experiments` 尚无路由/配置字段），实现实验读取与路由后通过；随后补 NLP/追踪/检索测试同样先红后绿。
- `test_laboratory_experiments.py::test_experiments_handle_corrupt_ids_and_denominators` 首次失败：测试假设缺失 `metrics.splits` 的 RAG 记录应不可读，但统一 schema 只要求 `metrics` 为对象；修正测试为验证回退分母 `{"question_count": 30}` 并保留对 `metrics` 非对象的损坏 422 断言。
- `test_laboratory_retrieval.py::test_same_turn_chat_retrieval_persists_and_reads_real_analysis` 首次失败：实际生产问题补全对“退票费”给出 `conditions={"policy_topic":"REFUND"}`，测试原断言 `{}` 与真实契约不符；按真实输出修正断言（未改生产逻辑）。
- 类型/风格修复：首次 `mypy app` 报 7 项（`Any` 返回值、RAG failure 标题 `str|None`、`snapshot_from_output` 未使用 ignore、`tool_stage` 查询参数类型等），通过显式 `int()`/`or key`/`RetrievalMode` 类型别名/显式字符串收窄修复；`ruff` 报告 8 处长行与导入排序后修复；`tsc` 首次发现 `ServerLab` 误用 snake_case 字段（`business_intents`/`missing_fields`），改为解析后的 camelCase 字段。
- 行数治理：拆分超 500 行的文件而不改行为：`experiments.py` → `experiment_counterexamples.py`；`labProtocol.ts` → `labRetrievalProtocol.ts`；`ServerLab.tsx` 删除局部冗余辅助函数保持 497 行。
- 前端 Vitest 首次失败 3 项：详情解析复用摘要解析时过早拒绝 `counterexamples` 未知字段（拆分严格摘要校验与字段解析）、检索协议拆分后缺少 `nnum` 辅助、测试 mock 路由把 `/api/lab/retrieval/search` 先匹配到读取分支；分别修复后 `lab.test.ts` 通过。
- `frontend/tests/w11_lab.py` 首次失败：fixture 的 R3 P95 延迟按公式生成 `90.5 ms` 而断言固定值 `96.759 ms`；修正 fixture 为固定真实形状数值后通过（非放宽业务断言）。

## 5. 未测项与已知边界

- 未调用真实 DeepSeek 外部 API：审查修复后 `/api/lab/nlp/parse` 固定以 `allow_assist=False` 只使用本地 E1/规则，不触发任何辅助调用（即使配置真实凭据）；标准对话路径默认仍可触发辅助解析，未消耗额度实测。
- 未加载真实 BGE 权重：后端实验室单测使用确定性假编码器/假重排器与临时 SQLite/索引；`w11_lab.py` 的正式服务测试使用缺失本地 BGE 模型目录，真实验证了“编码缺失/重排失败回退 RRF”的降级检索分析，但未在浏览器中验证真实 CUDA BGE 重排的 `REAL` 检索分析展示（`REAL` 路径由 `test_laboratory_retrieval.py` 注入假模型覆盖）。
- P0～P2：主仓库当前 `artifacts/experiments` 无规划 `experiment_run.json`，因此仅验证缺失时如实空行/诊断与 404，不编造 P0～P2 指标；假定未来规划产物 id 为 `planning-p0`/`planning-p1`/`planning-p2`，若实际命名不同需调整映射。
- 未执行训练脚本、未生成新的大产物、未提交 `artifacts/`、未修改或重跑离线实验算法；`RAG` 真实产物抽查只读，不改变主仓库文件。
- 未运行 `scripts/check.ps1` 完整脚本（其覆盖项已分别执行后端 Ruff/mypy/全量 pytest、前端 lint/tsc/Vitest/build、Playwright `w11_lab.py` 与 `studio.py`）；未重跑其它与本票无关的 Playwright 脚本（如 w10 订单/行程）但既有后端全量与前端单测均通过；未在真实 GPU 上做并发/显存压测。
- 快照中证据 `excerpt` 截断为 300 字符、`question` 截断为 4000 字符、`error_cases` 最多读取 5000 行；超长截断未单独做端到端大数据量压测。

## 6. 待用户确认的新协议/配置/决策（均已在文档标明“待用户知悉”）

1. 新增只读端点：`GET /api/lab/nlp/parse`、`GET /api/lab/conversations/{id}/trace`、`GET /api/lab/conversations/{id}/retrieval`、`GET /api/lab/retrieval/search`；以及实际落地的 `GET /api/experiments`、`GET /api/experiments/{id}` 响应字段（诊断、`resources`、分页反例字段）。
2. 新增配置项 `Settings.experiments_dir` / `RAILMIND_EXPERIMENTS_DIR`，默认 `artifacts/experiments`。
3. 新增会话状态保留键 `conversation_states.focus["retrieval_analyses"]`（最多 8 个 run 的严格快照；成功完成轮次写入；失败/取消不提交；无数据库迁移）。
4. 执行追踪任务 DAG 以既有 `tool_executions` 脱敏记录为节点（与 SSE `task.*` 同源），回答生成阶段以 run 级状态/总耗时/Token 呈现，不伪造未持久化的独立耗时；如用户希望将 `answer_generation` 也作为显式节点展示需确认依赖与耗时口径。
5. NLP 预览复用当前 `SemanticService`（审查修复后已确认严格本地-only：`SemanticService.parse` 新增默认 `allow_assist=True` 兼容参数，实验室预览固定传 `allow_assist=False`，不触发辅助调用；标准对话路径行为不变）。
6. 规划实验产物预期 id 映射 `planning-p0`～`planning-p2` 与 `label` 映射（E0～E3/R0~R3/P0～P2）；如用户确认不同命名可在后续仅调整映射表。
7. `ServerLab` 支持的可选 URL 查询参数 `lab_conversation`/`conversation_id`、`lab_run`/`run_id`（只读选择查看对象，不切换/重放业务执行）。

## 7. W11 集成差异审查修复补记（2026-12-22）

本次按 W11 集成差异审查在 `codex/w11-review-fixes` 修复 #32 相关差异，均保持既有离线基准未改：

- **依赖方向与脱敏**：检索分析领域类型/构建/校验/存储从 `app.laboratory.schemas`/`app.laboratory.retrieval` 迁至中性领域层 `app/rag/retrieval_analysis.py`，`agent` 只依赖 `rag`，`laboratory` 读取复用该领域类型；API 响应字段保持不变。`laboratory/experiments.py` 绝对路径脱敏升级为递归替换任意字符串内嵌 Windows 盘符/UNC 绝对路径（`[绝对路径已隐藏]`），不破坏 URL/相对路径/指标文本；`laboratory/experiments.py` 与 `experiment_counterexamples.py` 共用 `laboratory/paths.py` 的 `safe_child`。
- **追踪显示名与 SSE 一致**：`RedactedSummary` 新增可选 `display_text`（默认 `None`，为 `None` 时不写入摘要 JSON）；确认内部任务 `confirm_pending_operation` 在开始与 `COMPLETED`/`FAILED`/`CANCELLED` 收尾写入 `确认模拟购票`/`确认模拟退票`；`laboratory/trace.py` 优先取 `display_text`，旧数据缺省时 `confirm_pending_operation` 回退 `确认模拟购票`，其余回退既有工具中文名。`docs/api.md` 与 `docs/database.md` 已补充该可选脱敏字段说明。
- **NLP 预览不消耗付费辅助**：`SemanticService.parse` 新增默认兼容参数 `allow_assist: bool = True`；`/api/lab/nlp/parse` 调用固定传 `allow_assist=False`，只使用本地 E1/规则，不调用已配置的辅助解析；标准对话路径不变。新增测试注入记录调用的假 assist 断言实验室预览零调用且标准 `parse` 默认仍调用。
- **文档修正**：`docs/api.md` 的“W11 #32 实现补充”描述由误写 `#29` 更正为 `#32`，并同步内嵌绝对路径脱敏、追踪 `display_text` 与 NLP 本地-only 说明。
- **非代码项保留**：新增只读契约/配置/保留键仍标“待用户知悉”；`ServerLab` 未新增截图基准、既有离线基准未修改；P0～P2 产物 id 映射仍按文档说明保留可诊断缺失，未编造实验指标。

审查修复后复跑结果（真实命令，工作目录按说明）：

- 后端：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 246 source files`；全量 `python -m pytest -q` → `742 passed in 349.98s (0:05:49)`（含新增 `test_w11_review_fixes.py` 4 项与实验室/退票回归）。
- 前端：`npm run lint` 通过；`npx tsc --noEmit` 通过；`npm test` → `Test Files 23 passed (23)`、`Tests 108 passed (108)`；`npm run build` 通过（`dist/index.html` 7,555.43 kB）。
- Playwright（仓库根）：`python frontend/tests/w11_refund.py` → 通过（订单中心退票全流程，退出码 0）；`python frontend/tests/w11_lab.py` → `w11 lab OK: NLP preview, real trace, retrieval analysis, experiment artifacts`（退出码 0）；`python frontend/tests/studio.py` → `studio OK`（退出码 0，离线截图基准未改）。
- 行数：本次新增/修改的 `.py/.ts/.tsx` 均 ≤500 行；`backend/app/ticketing/refund_confirm.py` 492 行。
