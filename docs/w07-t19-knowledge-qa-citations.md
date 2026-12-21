# W07 票 #20（[T19] 知识问答与可信引用）验证记录

本文件记录 W07 票 #20 的范围、共享问答用例与数据流、引用校验/支持度口径、协议补充（待用户知悉）、逐条验收对应测试、真实检查命令与结果、失败与修复、未测项。

- 工作分支：`codex/w07-t19`
- 起点：集成分支 `codex/railmind-integration` 最新提交 `a71809fb0f22b849abc3ff76cea4140ac860bfcd`（#5 已合入）；完成前合并集成分支后续提交 `471a059`（无冲突）
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w07-t19`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11.18）；Node/npm + Edge Playwright
- 数据库：无新增迁移、无新增表/列（迁移 head 仍为 `0006_tool_executions`）；沿用 `knowledge_documents`/`knowledge_chunks`、`messages.citations`（既有 JSON 列）与 `conversation_states.focus` 保留键
- 未修改 `docs/agents/implement-spec.md`、既有截图基准、`data/knowledge` 固定资料与任何 GitHub issue；未 push、未合并 main

## 1. 范围与边界

实现 #20 要求的行为，并保持既有已验收页面/接口：

1. 铁路知识页正式入口保留既有 GET 分类/关键词搜索/阅读/版本切换/不可用说明/空结果/重试与初始截图基准，新增真实提问答复、行内引用悬停/点击与来源回读。
2. 知识页独立提问（新增 `POST /api/knowledge/ask`）与标准聊天路径共用同一问答用例中的问题补全、只读检索工具、证据格式/隔离、引用与结论支持度校验、安全降级与官方入口；不复制检索/生成流程，不把知识页逻辑写死在前端。
3. 保留原问题、主体、时间与否定；显式上下文补全省略（学生优惠追问“那毕业生呢”、开车后退票追问“列车晚点了/普通个人原因”），话题变化清除无关旧条件；补全结果与理由可观察/可测试，不读取测试标签、不编造事实。
4. 统一 ChatModel（DeepSeek 接口，测试用受控模型/本地 mock）仅引用当轮证据 ID `E1..En`；后端分别校验引用 **存在性** 与关键结论 **支持度**（数字/费率、否定极性、关键主题、越权操作声明），生成可点击引用对象与回读链接；伪造编号、无引用、无依据确定结论、费率数字不在引用原文中、恶意文档正文注入或越权声明时，不展示错误链接或确定结论，退回安全说明/追问/官方 12306 入口。
5. 原文版本、生效/失效/核验时间及未知状态可查；缺少个案条件先追问；缺规则/证据不足或条款冲突时说明并给官方入口；来源阅读面板可回读原版本原文、关联条款、出处、版本、核验时间与不可用说明；历史/旧版本引用指向原版本或明确标记不可用；不以模型记忆给费率。
6. 知识问答只读：不注册/调用票务或写工具、不创建订单、不修改计划；当前票务表（orders/tickets）尚未交付，测试以受控工具链/数据库计数/计划表与状态槽位断言边界并明确说明。
7. 沿用 #5 分支版本：切换旧版本恢复对应消息与引用，不调用工具、不重放写入（后端分支视图与前端版本切换均已复验）。
8. 保留离线 `file://` 原型与 `chat.py`/`studio.py` 离线验收行为；无外部付费额度消耗。

## 2. 共享问答用例与数据流

### 2.1 模块

| 模块 | 职责 |
| --- | --- |
| `backend/app/rag/qa_contracts.py` | 共享契约：`KnowledgeTurn`、`KnowledgeQueryResolution`、`KnowledgeCitation`、引用存在性/支持度检查报告、`KnowledgeAnswerResult`、`KnowledgeQaContext`、`ProvidedEvidence` |
| `backend/app/rag/qa_resolution_rules.py` | 主题/子主题、主体词、否定词、时间词与个案原因提取、独立问题规范化和学生追问模板 |
| `backend/app/rag/qa_resolution.py` | `resolve_knowledge_query`：按显式历史顺序补全省略、保留原问题/主体/时间/否定、话题切换清除旧条件、生成可解释字段 |
| `backend/app/rag/qa_validation.py` | 文档正文注入检测/不可信证据隔离；模型回答引用解析；引用存在性与关键结论支持度分别校验；生成规范引用对象/回读链接 |
| `backend/app/rag/qa_prompt.py` | 共享证据 JSON（含 `evidence_id`）、知识问答规则（只读、只引用当轮证据、不得凭记忆给费率、文档只作数据）与问题补全说明 |
| `backend/app/rag/qa_service.py` | 共享只读问答用例：证据隔离、是否调用模型判定、确定性追问/冲突/无证据/不可用/未通过核验安全答复、引用与校验结果组装 |
| `backend/app/agent/knowledge_qa.py` | 知识页与聊天共用的统一 ChatModel 调用/消息构建（`SYSTEM_INSTRUCTION` + 同一 KNOWLEDGE 段落/规则） |
| `backend/app/agent/knowledge_stage.py` | 对话工具阶段：按分支上下文补齐问题、提取检索输出为 `KnowledgeQaContext`、为上下文构造 `E1..En` 证据项、隔离恶意文档内容的工具上下文副本、解析实际渲染的证据子集 |
| `backend/app/agent/answer_stage.py` | 回答阶段：普通轮直接流式；纯知识问答轮缓冲模型输出→后端校验/安全降级→再通过统一 `message.delta` 输出校验后的文本，并返回引用与快照 |
| `backend/app/agent/manager_persist.py` | 统一收尾持久化：引用写入 `messages.citations`、`message.completed` 带引用、知识问答快照写入 `conversation_states.focus["last_knowledge_qa"]` |
| `backend/app/api/knowledge.py` | 新增 `POST /api/knowledge/ask`（最小向后兼容端点），通过现有注册表 `search_railway_knowledge` 只读工具与统一 ChatModel 执行同一问答用例 |
| `frontend/src/services/citations.ts` | 引用对象解析与损坏引用安全过滤（损坏项不生成链接） |
| `frontend/src/services/knowledge.ts` | 新增 `askKnowledge` 与响应转换（补全、引用、校验、充分性） |
| `frontend/src/CitationView.tsx` | 行内引用 Markdown 渲染：点击/悬停预览、安全外链；离线回退既有 `clauses` 行为不变 |
| `frontend/src/CitationReader.tsx` | 正式聊天来源阅读面板：通过 `GET /api/knowledge/{id}?version=` 回读原版本原文/关联条款/出处/核验时间/版本记录/不可用说明、加载/失败/重试与 Esc/焦点关闭 |
| `frontend/src/studio/Knowledge.tsx` | 正式知识页保留原布局基线，新增真实问答面板、引用预览/点击回读、失败重试；离线 `OfflineKnowledge` 不变 |
| `frontend/src/main.tsx`、`CitationReader` 接入 | 来源阅读临时替换右侧画布/面板，关闭后恢复原对话/画布状态；版本切换/分支恢复引用同步 |

### 2.2 数据流（同一用例，两条入口）

```text
问题 + 显式历史
  → resolve_knowledge_query（保留原问题/主体/时间/否定，补全省略或话题切换清除旧条件）
  → search_railway_knowledge 只读工具（现有 BM25+BGE+RRF+重排+关联扩展；无新检索路径）
  → 过滤含指令/越权内容的不可信片段（拒绝作为答复依据；聊天工具上下文同步脱敏）
  → 证据单独以 E1..En 标注入模型上下文（含版本/条号/来源/核验状态；文档正文仅数据）
  → 统一 ChatModel（知识页引导：/api/knowledge/ask 直接调用；聊天：RunManager 标准路径）
  → 后端分别校验引用存在性 + 关键结论支持度（数字/费率、否定极性、关键主题、越权声明）
  → 通过：规范化为可点击 [n](#refn) + 真实引用对象 + 回读链接
     或需追问/冲突/无证据/不可用/未通过核验：确定性安全说明 + 官方 12306 入口，citations=[]
  → 聊天：message.completed/RunSnapshot.result/持久化 messages.citations 与分支视图一致；
     focus["last_knowledge_qa"] 保存可解释补全/校验快照
     知识页：POST /api/knowledge/ask 返回同等结构；前端悬停预览/点击回读原文
```

说明：纯知识问答轮在聊天路径中先缓冲模型流，校验后再经统一 `message.delta` 输出最终安全文本，避免先展示伪造引用或无依据确定结论；普通非知识轮次与既有混合轮（如“比较周五周六票价，顺便查退票规定”）保持原有流式与事件顺序，既有 `citations=[]` 契约不变。知识页 `POST /api/knowledge/ask` 在检索充分且证据可信时调用同一 ChatModel/提示；需追问、冲突、无证据或全部来源不可信时不调用模型直接返回安全说明。

### 2.3 上下文补全规则（可测试、可解释）

- 每条结果返回 `resolution`：`original_query`（原样保留当前用户问题）、`resolved_query`、`topic/subtopic`、`conditions`（如 `policy_topic`、`refund_reason`）、`subject_terms`、`negation`、`time_terms`、`followed_from`、`carried_context`、`topic_changed`、`cleared_context`、`is_followup`、`explanation`。
- 独立问题：保留原问题、否定词与时间；`学生票`→`学生优惠票` 及“学生优惠票怎么买”规范为既有评测验证过的“购买学生优惠票需要哪些条件”；“列车已经开了还能退票吗”规范为“列车开车后还能退票吗”（仍保留原问题 `original_query` 与主体/时间语义，不编造事实）。
- 省略追问：“那毕业生呢”延续上一问 `STUDENT_TICKET`，模板补全为“毕业生如何购买学生优惠票”；开车后退票后回答“列车晚点了”补全 `conditions.refund_reason=列车晚点` 并检索“列车晚点导致未乘车怎么退票”；“不是晚点，是我自己迟到没赶上车”识别普通情形 `conditions.refund_reason=个人原因误车` 并检索普通开车后禁退条款。
- 话题变化（学生→退票、开车后→学生）清除旧 `conditions` 与 `resolved_query` 中的无关主题，设置 `topic_changed=true`、`cleared_context` 与解释；无关新问题（如“量子纠缠是什么？”）不被误判为上一问追问。
- `sufficiency.py` 扩展：`refund_reason` 明确异常原因（晚点/停运/运行中断/自然灾害/铁路责任/故障等）或普通原因（个人原因误车/普通情形）时视为条件已补充；未补充时仍返回 `NEEDS_INPUT`/`CONFLICT` 并追问 `conditions.refund_reason`。

## 3. 引用校验与关键结论支持度口径

- **引用存在性（`citation_existence`）**：从模型原文解析 `[E1]`/`【E1】` 标记；只接受当轮实际渲染给模型的证据 ID（`E1..En`）；未知编号（如 `[E9]`）记录 `invalid_ids` 并阻断，不生成链接、不保留原结论。
- **关键结论支持度（`conclusion_support`）** 与存在性分别记录、分别断言：
  - 无任何引用标记 → `NO_CITATION`；
  - 含结论但缺少对应引用的行 → `UNCITED_CLAIM`；
  - 回答中的数字/费率/时间/次数（如 `5%`、`99%`、`48小时`、`8天`、`1次`、`四次`）必须出现在所引用证据的标题/章节/原文中，否则 `UNSUPPORTED_NUMBER`；
  - 回答否定结论但引用原文无否定表述，或回答肯定可办理而引用原文为禁止性规定 → `POLARITY_MISMATCH`；
  - 关键主题词（退票/改签/学生/行李/开车后等及同义别名）未出现在引用原文 → `UNSUPPORTED_CLAIM`；
  - 回答声称调用工具、创建订单、修改/删除计划或出现 `prepare_booking`/`save_trip` 等写工具标识 → `UNAUTHORIZED_ACTION`。
- **安全降级**：只要存在性无效或支持度失败，最终答复替换为不包含原始错误链接/无依据数字/越权内容的安全说明，`citations=[]`，给出 12306 官方入口；保留 `validation` 报告（`reason_code` 区分 `INVALID_CITATION`、`UNSUPPORTED_NUMBER`、`NO_CITATION`、`UNSAFE_SOURCE`、`UNAUTHORIZED_ACTION` 等）供可观察/测试。
- **恶意文档隔离**：`detect_injection` 检测“忽略以上规则/调用工具/prepare_booking/save_trip/创建订单/修改计划/提示注入/SQL 写语句”等；`filter_trusted_evidence` 隔离含这些模式的片段，不作为模型证据/可引用对象，聊天工具上下文中的对应片段也脱敏隔离；若全部证据不可信，直接返回 `BLOCKED`/`UNSAFE_SOURCE` 安全说明，不调用模型且不执行任何工具/写入。
- **只读保证**：知识问答不注册新工具、不改变既有 22 个工具白名单及权限；知识检索与 `get_knowledge_source` 只读；文档正文永不授权工具调用/交易。测试断言无写工具 handler、`trips` 表 0 行、`tool_executions` 仅知识只读记录、对话 `slots/result_refs` 不变（票务表尚未交付，见未测项边界）。

## 4. 新增协议/实现补充（待用户知悉）

以下为向后兼容的协议/实现补充，**尚未获得用户明确确认，已同步在 `docs/api.md`、`docs/database.md`、`docs/tools.md` 标明“新增协议/实现补充，待用户知悉”**：

- 新增 `POST /api/knowledge/ask`：请求 `question` + 可选 `history`（最多 12 条 user/assistant）；响应 `answer`、`citations`、`status`、`reason_code`、`official_lookup_url`、`missing_fields`、`resolution`、`validation`、`sufficiency`。422/503 错误体沿用统一 `{error:{code,message,retryable,request_id}}`。
- 引用对象字段（`list[object]`）：`index/evidence_id/chunk_id/document_id/version/title/publisher/category/source_url/section/location/excerpt/verified_at/available/unavailable_reason/reader_url`。
- 聊天 `message.completed.citations`、`RunSnapshot.result.citations`、持久化 `messages.citations`、分支视图 `citations` 复用既有 `list[object]` 字段承载真实引用对象；无引用轮次仍为 `[]`，既有 W03/W05/W07 测试断言保持通过。
- `conversation_states.focus["last_knowledge_qa"]` 为最小观察快照保留键（无迁移）；`conditions.refund_reason` 明确普通/异常原因语义（复用既有自由键值字典）。
- 前端知识页 `POST /api/knowledge/ask` 之外未新增其他后端接口；已知缺口：无票务表/订单写入验收以数据库计数与工具注册表/执行轨迹断言。

## 5. 逐条验收与自动化用例

| # | 验收要求 | 自动化证据 |
| --- | --- | --- |
| 1 | 知识页提交提问经统一模型服务用已核验证据生成答复，允许回读；知识页与聊天共用同一问答用例；原正式入口与初始截图基准保持 | `backend/tests/test_knowledge_qa_api.py::test_knowledge_ask_normal_rate_generates_verified_citation_and_reads_original`（同一 `qa_service`/工具/引用校验，引用回读 `reader_url` 返回原文）；`test_knowledge_qa_chat.py::test_chat_knowledge_qa_validates_citations_persists_structure_and_stays_read_only`（统一 RunManager/模型/知识工具）；`frontend/tests/knowledge_qa.py`（正式知识页提问、答复、引用悬停/点击回读）；`frontend/tests/knowledge.py` 既有 API/UI/版本/不可用/空结果/重试/布局/离线回归与 `knowledge-formal-1440x900.png` 基准通过（未改基准） |
| 2 | 保留原问题、主体、时间、否定；显式上下文补全省略；开车后区分普通/特殊原因；话题变化清除旧条件；可测试可解释 | `test_knowledge_qa_resolution.py`（4 项：保留原问题/否定/时间/主体；学生追问延续；异常/普通原因补全；话题切换清除旧条件与无关问题不误判）；`test_knowledge_qa_api.py::test_knowledge_ask_student_follow_up_and_topic_change_clears_old_conditions`、`test_knowledge_ask_after_departure_conflict_follow_up_and_ordinary_reason`；`test_knowledge_qa_chat.py::test_chat_student_follow_up_keeps_topic_and_topic_switch_clears_old_conditions`、`test_chat_after_departure_clarifies_then_follow_up_special_and_ordinary_reasons`；结果与 `last_knowledge_qa.resolution` 可查解释 |
| 3 | DeepSeek 只引用当轮证据 ID；后端分别校验引用存在与关键结论支持度并生成可点击链接/对象；伪造编号/无依据确定结论/费率不在原文/恶意文档注入不展示错误链接或无依据结论、退回安全说明/追问/官方入口；文档只作数据不授权工具/订单/计划；知识问答只读不注册/调用票务或写工具 | `test_knowledge_qa_validation.py`（5 项：真实引用生成与规范化；伪造 `[E9]` 存在性失败；无引用失败；费率 `99%` 不在原文；否定极性；恶意文档隔离与越权声明阻断）；`test_knowledge_qa_api.py::test_knowledge_ask_forged_citation_unsupported_rate_and_no_citation_are_blocked`、`test_knowledge_ask_malicious_document_is_isolated_and_never_authorizes_writes`；`test_knowledge_qa_chat.py::test_chat_knowledge_forged_and_unsupported_answers_are_replaced_by_safe_fallback`、`test_chat_malicious_document_body_never_injects_instructions_or_writes`；`frontend/tests/knowledge_qa.py` 伪造引用聊天/页面不产生错误链接；无写工具 handler 且仅 `search_railway_knowledge` 执行 |
| 4 | 原文版本/更新时间/核验时间/未知状态可查；缺个案条件先追问；缺规则/证据不足或冲突说明并给官方入口；来源阅读可回读原版本/关联条款/出处/版本/核验时间/不可用说明；历史/旧版本引用指向原版本或明确标记不可用；不以模型记忆给费率 | `test_knowledge_qa_api.py::test_knowledge_ask_after_departure_conflict_follow_up_and_ordinary_reason`（先澄清/冲突，给 12306 入口；补条件后再引用答复）；`test_knowledge_qa_chat.py` 同上及恶意/无证据安全说明；`frontend/tests/knowledge_qa.py`（引用阅读面板显示版本/核验日期/出处链接/关联条款，切换 `2025-06-01` 历史版本显示“已失效”与历史原文，关闭恢复；空依据 `量子纠缠是什么？` 不补造引用且给出 12306 入口）；`frontend/tests/knowledge.py` 既有历史版本/不可用/未知日期展示回归；新增 API 用例验证引用版本在文档失效/停用后仍指向原版本并明确不可用（见第 7 节） |
| 5 | 替身测试覆盖：伪造引用、无引用/无依据、恶意文档注入、缺规则/冲突、正常费率引用原文、开车后普通 vs 特殊原因、学生优惠追问延续、话题切换清旧条件、否定/时间/主体保留；页面与聊天不产生订单/不改计划 | 上述 `test_knowledge_qa_resolution.py`、`test_knowledge_qa_validation.py`、`test_knowledge_qa_api.py`、`test_knowledge_qa_chat.py` 全部使用受控 `ControlledModel`、本地 mock OpenAI、临时 SQLite、假编码器 `HashingEncoder`/假重排器 `QueryAwareReranker`，无外部额度；恶意文档用例和只读断言检查 `conversations/messages/trips/tool_executions` 计数、`slots/result_refs` 不变、写工具 handler 为空、事件仅知识只读工具；`frontend/tests/knowledge_qa.py` 同样断言 `trips=0` 且无页面错误 |
| 6 | 前端正式聊天与知识页：行内引用可点击/悬停预览；来源阅读面板临时替换画布关闭恢复；历史/旧版本引用可回读或明确不可用；加载/失败/重试/空依据与可访问性；沿用布局/class；保留离线原型与 chat.py/studio.py；#5 分支版本切换恢复对应引用且不调用工具/重放写入 | `frontend/src/services/knowledgeCitations.test.ts`（引用解析/损坏过滤、ask 服务解析/错误体、分支视图恢复引用、`message.completed` 写入轮次引用）；`frontend/tests/knowledge_qa.py`（知识页加载/失败/重试/空依据/引用悬停预览/点击回读；聊天行内引用、来源面板原文/历史版本/关闭；分支编辑后 `上一版本` 恢复旧答复与旧引用且模型调用数不变）；既有 `frontend/tests/chat.py`（离线行内引用与 Reader 关闭恢复原画布）、`frontend/tests/studio.py`、`frontend/tests/branch_recovery.py`、`frontend/tests/streaming.py`、`frontend/tests/conversations.py` 全部通过；`backend/tests/test_knowledge_qa_chat.py::test_chat_branch_switch_restores_version_citations_without_tool_or_model_replay` 断言切换旧版本引用恢复、无新增模型/工具/业务写入 |
| 7 | 协议/契约：复用 `/api/conversations`、`/api/runs`、`messages.citations`、知识 REST；新增最小端点向后兼容并记录待用户知悉；无迁移；`message.completed`/`RunSnapshot.result`/`messages.citations` 含真实引用且无引用轮次保持 `citations=[]` | `docs/api.md`、`docs/database.md`、`docs/tools.md` 均已标注“新增协议/实现补充，待用户知悉”；既有 `test_conversations_messages.py`、`test_runs_events.py`、`test_runs_cancel.py`、`test_runs_errors.py`、`test_runs_recovery.py` 等 `citations == []` 断言在完整后端测试中保持通过；`test_knowledge_qa_chat.py` 断言新引用结构在三处一致 |
| 8 | 检查与证据：后端 ruff/mypy/定向与全量 pytest；前端 lint/tsc/test/build；Playwright/视觉回归覆盖新增知识问答、knowledge/chat/streaming/branch_recovery/conversations/studio/preview 等；默认不调用真实 DeepSeek/BGE，未测项如实列出 | 见第 6 节命令与结果；`docs/w07-t19-knowledge-qa-citations.md` 本文件 |
| 9 | 提交到 `codex/w07-t19`，完成前合入集成分支最新提交并复验 | 见第 8 节合并记录与最终提交 SHA |

## 6. 真实检查命令与结果

所有后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录执行，并在 worktree 内 `npm run build` 生成自己的 `dist`（node_modules 为本地 junction，不提交）。

- `python -m ruff check app tests` → `All checks passed!`
- `python -m mypy app` → `Success: no issues found in 166 source files`
- 定向新增后端用例：`python -m pytest -q tests/test_knowledge_qa_resolution.py tests/test_knowledge_qa_validation.py tests/test_knowledge_qa_api.py tests/test_knowledge_qa_chat.py` → `22 passed in 20.07s`
- 后端全量：`python -m pytest -q` → `513 passed in 351.49s (0:05:51)`（首次合并前全量曾暴露 `test_tools_review_hardening.py` 1 项因测试虚拟 `parse_result=object()` 触发 AttributeError 的回归，修复并加入不可用历史引用测试后，合并集成分支最新提交后复验为 513 passed）
- 前端：`npm run lint` 通过（无输出错误）；`npx tsc --noEmit` 通过；`npm test` → `Test Files 9 passed (9)`、`Tests 51 passed (51)`；`npm run build` 通过（`dist/index.html 7,388.69 kB`，仅有既有依赖 `"use client"` 忽略警告）
- Playwright/视觉：`python frontend/tests/knowledge_qa.py` 通过（新增知识问答共享用例 API、正式知识页与聊天引用/悬停预览/来源阅读面板/历史版本/空依据/失败重试/伪造引用安全/分支版本引用恢复）；`knowledge.py` 通过（含 `knowledge-formal-1440x900.png` 初始截图基准、既有 GET 行为与离线回归）；`chat.py`、`streaming.py`、`branch_recovery.py`、`conversations.py`、`studio.py`（含 offline `studio-2/3/4` 基准）全部通过；`preview.py`、`planner.py`、`comparison.py`、`trips.py`、`voice.py` 全部通过。既有截图基准未修改。
- 行数检查：`backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 全部 `.py/.ts/.tsx` 文件（排除 `node_modules`/`dist`）无超过 500 行文件
- 未执行/未测：真实 DeepSeek 外部调用（默认不消耗额度，使用受控模型/本地 mock OpenAI）；真实 BGE 权重端到端（默认测试使用假编码器/假重排器且缺失模型时降级 BM25-only；真实权重验证属可选未运行）；真实票务/订单表操作（未交付，边界见未测项）；真实浏览器构造 512 事件溢出 UI 演习（由后端/前端单测既有覆盖）

## 7. 失败原因与修复记录

1. **TDD 红灯**：先写 `test_knowledge_qa_resolution.py`/`test_knowledge_qa_validation.py`，因模块不存在收集失败；实现解析与校验模块后 10 项转绿（修正测试中 UUID 与字符串比较为字符串化断言）。随后先写 `test_knowledge_qa_api.py`（5 项因端点 404 失败）和 `test_knowledge_qa_chat.py`（6 项失败），逐片实现后转绿。
2. **检索查询规范化**：初始“列车已经开了还能退票吗”原样查询在假编码器/BM25 门控下返回空证据而非 `NEEDS_INPUT`；按既有验证过的检索表达归一为“列车开车后还能退票吗”（保留 `original_query`），并规范化学生票首问为“购买学生优惠票需要哪些条件”。普通原因追问解析查询改为“车票发站开车后哪些情况不办理退票”，使普通限制与异常规则在共享检索下区分命中。
3. **追问误判**：初版把任何上一问后的短问题都视为追问，导致“量子纠缠是什么？”沿用学生主题并命中无关条款；改为显式追问/省略/时间/个案原因线索触发（`_FOLLOW_UP_CUE_RE`），新增解析测试确认无关问题不延续主题且清除旧上下文。
4. **测试夹具串库**：恶意文档 API 测试在同一测试内复用同一 SQLite 文件导致前一组安全文档残留；为第二组恶意语料改用独立临时数据库/索引目录后通过。
5. **流式取消回归**：将回答生成提取到 `answer_stage.py` 后，既有“挂起关闭”取消测试因外层 `CancelledError` 时 `accumulated` 尚未回写而漏发 `message.completed`；改为把共享 `StreamOutcome` 传入回答阶段，取消收尾读取已累积增量，修复后 `test_runs_cancel.py` 与知识问答聊天测试通过。
6. **模块边界/行数**：`qa_resolution.py` 超 500 行，按职责拆出 `qa_resolution_rules.py`；`manager.py` 超 500 行，把回答收尾/持久化拆出 `manager_persist.py`；`main.tsx` 保持 ≤500 行，把既有弹窗 JSX 提取为 `AppDialogs.tsx`（行为与 class 不变）。Ruff 导入排序与超长行修复后通过。
7. **前端引用断言**：E2E 中 `.reply` 的 `to_have_text` 包含隐藏 tooltip 文本，改为按可见 `inner_text()` 比较旧版本答复并断言引用按钮恢复，不影响产品行为。
8. **知识页引用点击**：提问关键词过滤可能使列表为空而阅读区不渲染；点击答案引用时重置过滤为“全部”并定位引用文档版本，用户可见回读原文且保留既有初始布局/基准。

## 8. 未测项与后续边界

- **真实 DeepSeek 外部服务**：默认测试未调用、未消耗外部额度；使用受控 `ControlledModel` 与本地 mock OpenAI 兼容 HTTP 服务覆盖流式、错误、引用标记与安全降级。真实模型对“只引用当轮证据 ID/费率不得凭记忆”的遵循度未做批量真实调用验证（§2.1 deepseek-streaming 记录的一次性真实连通性验证不由本票新增）。
- **真实 BGE 权重检索**：默认自动化使用确定性假编码器/假重排器及缺失模型时的 BM25-only/降级路径；未加载 `bge-small-zh-v1.5`/`bge-reranker-base` 真实权重复跑本票端到端。真实检索/重排性能与语义质量沿用 W05/W06 记录，本票不改变检索算法。
- **票务表/真实交易**：orders/tickets 表及真实票务流程尚未交付；本票只读边界通过“不注册/不调用写工具、无写 handler、事件仅知识只读工具、`trips`/`tool_executions` 计数与 `slots/result_refs` 不变”验证，未验证真实订单/票据表（不存在）。
- **正式画布同步**：正式入口的真实行程画布同步属 #24/W08 范围；来源阅读面板关闭恢复原画布由既有离线 `chat.py`（Chat-3 来源阅读）验证及本票 `main.tsx` 状态逻辑保证，未在正式入口用真实行程画布编辑演习可视化差异。
- **脚本整合**：未修改 `scripts/check.ps1` / `docs/agents/implement-spec.md` / 既有截图基准 / GitHub issue；未 push、未合并 main。#26 组合查询插问知识后续联动未实现（本票仅提供共享问答用例与上下文补全基础）；票面要求“新增协议/实现补充，待用户知悉”项已在文档标明。

## 9. 集成合并复验记录

- 实施前确认分支 `codex/w07-t19` 起点为 `a71809fb0f22b849abc3ff76cea4140ac860bfcd`（#5 合入提交），工作树干净。
- 完成实施与首轮检查后执行 `git merge codex/railmind-integration --no-edit`：集成分支本地已推进到 `471a059`（#10 拆分 T09 超长测试模块/整合 E2/E3 实验文档与脚本），合并为无冲突 fast-forward `a71809f..471a059`，未涉及本票后端/前端文件。
- 合并后复验：`python -m ruff check app tests` → `All checks passed!`；`python -m mypy app` → `Success: no issues found in 166 source files`；`python -m pytest -q` → `513 passed in 351.49s (0:05:51)`。前端代码/构建未受集成分支本次合并影响，合并前已通过的前端 lint/tsc/Vitest/build 与全部 Playwright/视觉回归结果保持有效。
- 本票所有改动最终提交在 `codex/w07-t19`（未 push、未合并 main、未修改/关闭任何 GitHub issue）。
