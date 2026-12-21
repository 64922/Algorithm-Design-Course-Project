# W07 两轴代码审查修复记录

本文件记录 W07 集成差异（起点 `beb0279a7780ce416ac7b6f818cc32826d083f3a`，集成分支 tip `f6d97f71b5ad875294d9dbf2f0062f2f823a582f`，票 #5/#10/#20）两轴代码审查发现的逐项修复、测试证据、失败修复、未测项与待用户确认项。

- 修复分支：`codex/w07-review-fixes`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w07-review-fixes`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11.18）；Node 24.14.0 / npm 11.9.0；Edge Playwright
- 未修改 `docs/agents/implement-spec.md`、既有截图基准、数据库迁移链（head 仍为 `0006_tool_executions`）或任何 GitHub issue；未 push、未合并 main
- 默认测试不调用真实 DeepSeek、在线铁路 API 或外部付费服务；源码与测试文件均不超过 500 行

## 1. 逐项审查发现与处理

### A. Standards 高优先级

1. **知识页问答编排下沉出 API 控制器，异常脱敏日志**
   - 新增 `backend/app/agent/knowledge_ask.py` 的 `KnowledgeAskUseCase`，集中完成问题补全、只读 `search_railway_knowledge` 检索、上下文构建、受控模型调用与最终校验；`backend/app/main.py` 在装配层构造并注入 `app.state.knowledge_ask`（测试通过 `create_app(chat_model=..., tool_registry=...)` 注入受控模型/注册表）。
   - `backend/app/api/knowledge.py` 的 `ask_knowledge` 只做请求校验、调用用例、将 `KnowledgeAskUnavailable` 转换为 503 中文错误体。
   - 检索异常与模型失败分别记录 `request_id`、错误码与异常类型名（不含正文、路径、密钥或堆栈）；测试捕获日志断言不含 `C:\private\secret-token-123` 与 `Traceback`。
   - 测试：`backend/tests/test_knowledge_qa_review_fixes.py::test_knowledge_ask_use_case_logs_redacted_search_and_model_failures`。

2. **知识问答取消/失败不持久化、不展示未校验原始回答**
   - `backend/app/agent/answer_stage.py` 严格知识路径使用独立 `StreamOutcome`，原始增量仅用于最终校验，不再写入共享流结果；取消/失败时返回空 `accumulated` 与 `final_content=None`，只有通过引用/支持度校验的安全文本才经统一 `message.delta` 输出并落库。
   - `backend/app/agent/manager.py` 不再在严格知识轮取消/失败时回退到原始 `accumulated`；`finish_cancelled`/`persist_and_complete` 支持在已通过校验的安全内容取消时保留引用，未通过校验的空白内容不创建助手消息。
   - 普通轮次停止保留已输出部分正文的既有行为不变（`test_runs_cancel.py`、`test_runs_errors.py` 等通过）。
   - 测试：`test_knowledge_qa_review_fixes.py::test_chat_knowledge_cancel_and_failure_never_persist_unvalidated_answer`（取消/失败后消息仅用户消息、无原始 `99%` 增量事件、分支视图保持终态与空助手）；前端恢复测试见第 12 项。

3. **`Last-Event-ID` 严格限定当前执行游标**
   - `backend/app/api/runs.py::parse_last_event_id` 只接受当前 run 的 `{run_id}:{sequence}`（及既有 `{run_id}:{sequence}:resync`），拒绝裸数字、旧执行、负号/非数字/越界游标；`subscribe_run` 继续将越界游标转换为 `resync.required(invalid_cursor)`。
   - 同步更新 `docs/deepseek-streaming.md` 的游标说明（删去“接受纯序号”的旧表述）。
   - 测试：`backend/tests/test_branching_recovery.py` 新增 `"0"`、纯最后序号、`{run_id}:-1`、多余段游标断言；缓冲溢出测试改用合法 `{run_id}:0`。前端 `formalRun`/`runs.ts` 续订游标核对通过既有 Vitest 与 `branch_recovery.py`。

4. **移除知识页前端问题分类硬编码**
   - 删除 `frontend/src/studio/Knowledge.tsx` 的 `looksLikeQuestion`/`looksLikeFollowUp`；知识页“提问”统一调用共享 `POST /api/knowledge/ask`，回答/追问/拒答由后端决定。
   - 保留分类浏览、关键词/文档阅读（q 检索与阅读区）、版本切换、不可用/空结果/重试、离线 `OfflineKnowledge`；初始截图基准 `knowledge-formal-1440x900.png` 未修改并通过。
   - 测试：`frontend/tests/knowledge.py` 增加断言关键词提交也会触发 `/api/knowledge/ask`，并保留分类/搜索/阅读/版本/不可用/空结果/布局/离线回归实质断言；`knowledge_qa.py` 覆盖真实提问、追问、拒答与重试。

5. **来源阅读面板不抢焦点**
   - `frontend/src/CitationReader.tsx` 用 `closeRef` 保存最新 `close`，聚焦与 Escape 监听仅在挂载时建立，不随父组件每次渲染重跑；版本状态改为按引用键派生，切换引用不误用上一引用版本。
   - 测试：`frontend/tests/knowledge_qa.py` 使用两引用回答打开阅读面板，断言初始焦点在“关闭来源”，点击“引用 2”后焦点保留在切换按钮、关闭按钮未抢焦点，Escape 仍可关闭。

### B. Spec 高/中优先级

6. **知识问答校验路径覆盖“购买学生优惠票需要哪些条件？”**
   - `ToolStageOutcome` 新增 `knowledge_only`（本轮实际工具仅 `search_railway_knowledge` 且产出知识问答上下文）；`is_pure_knowledge_turn` 改为基于实际工具执行与 `resolution.is_knowledge`，不再被 `BOOK_TICKET` 意图绕过；混合查询与真实交易准备/写保护路径保持原流式与工具边界。
   - 测试：`test_knowledge_qa_review_fixes.py::test_chat_student_purchase_question_enters_strict_validation_and_blocks` 用该问句的 `99次` 无据费率与伪造 `[E9]` 引用证明被拦截，助手消息 `citations=[]`、内容为安全说明、快照 `BLOCKED/INVALID_CITATION`；`test_runs_tools_policy_cancel.py`、写保护测试继续通过。

7. **结论支持度校验增强**
   - 新增 `backend/app/rag/qa_support.py` 承载主题词、数字费率边界匹配、否定/收费极性规则；`qa_validation.py` 改为：
     - 问号结尾行不再无条件跳过：带引用标记或含数字/越权断言时按断言校验；
     - 关键主题词不再“任一命中”：所有命中主题词（含主体/谓词）均须在引用原文中得到支持；
     - 数字/费率使用边界匹配，避免 `5%` 误命中 `15%` 的数字子串；
     - 新增肯定收费 vs 原文免收/不收取的否定极性拦截。
   - 测试：`backend/tests/test_knowledge_qa_validation.py` 新增问句伪装断言、主题错配、数字子串、收费/免收极性正反例；既有正常费率、学生票、退票规则答案继续通过。

8. **取消/失败泄漏回归覆盖**
   - 见第 2 项；另在 `frontend/src/services/branches.ts` 与 `formalRun.ts` 修复空失败/取消轮次恢复诊断（第 12 项），`frontend/tests/streaming.py`、`conversations.py` 刷新后断言失败空轮显示可诊断错误而非伪待回复。

9. **特殊/普通退票原因保留否定作用域**
   - `backend/app/rag/qa_resolution_rules.py` 按关键词位置判断否定作用域并优先识别正向异常原因，再识别正向普通原因；`_ORDINARY_REASON_RE` 移除否定异常短语；`qa_resolution.py` 将“仅否定异常原因未给出其他原因”识别为开车后退票追问并保留否定，不补造原因；`sufficiency.py` 改用同一正向原因判定，否定异常仍要求澄清。
   - 验证：“不是晚点，是停运”识别 `列车停运` 并检索引用停运条款；“不是自然灾害，是我自己迟到”识别个人原因误车；“不是晚点”继续追问 `conditions.refund_reason`。
   - 测试：`test_knowledge_qa_resolution.py::test_negation_scope_keeps_true_refund_reason_and_requests_clarification`；`test_knowledge_qa_review_fixes.py::test_after_departure_negated_abnormal_keeps_clarifying_and_true_stop_cites_rule`；`test_knowledge_qa_api.py` 既有正反例通过。

10. **POST 响应丢失重试幂等键生命周期**
    - 新增 `frontend/src/services/idempotency.ts`：同一逻辑消息/版本操作在可重试失败（断网/响应丢失）后复用同一 `client_message_id`；成功、明确冲突（404/409/422）或内容/动作变化后轮换新键；版本指纹含目标消息、动作、内容、来源，不含画布/写保护。
    - `frontend/src/services/conversationHistory.ts` 接入提交幂等键；`main.tsx` 对丢失响应的普通消息重试原地重试同一轮，对丢失响应的版本编辑/重新生成/重试保留分支请求元数据并复用同一逻辑请求；`formalRun.ts` 版本成功后清理分支提交元数据。
    - `frontend/src/main.tsx` 的分支/重试轮次构造抽至 `frontend/src/services/formalSubmission.ts`，`formalRun.ts` 事件处理拆至 `formalRunEvents.ts`，`HomeIntro` 拆至 `HomeIntro.tsx` 以保持单文件规模。
    - 测试：`frontend/src/services/idempotency.test.ts` 覆盖成功/冲突/重试/换内容/不同动作/清除作用域；`frontend/tests/w07_review_fixes.py` 用真实服务 + Playwright `route.fetch` 后 `route.abort` 模拟服务端已创建但浏览器响应丢失，验证消息提交与编辑版本提交重试复用同 ID、数据库消息/执行不翻倍、UI 保持单逻辑轮次；既有 `branch_recovery.py` 断线仅续订 SSE 不重发 POST、`streaming.py` 停止/失败/重试回归通过。

11. **历史版本引用回读**
    - `frontend/src/studio/Knowledge.tsx` 增加 `citationPin`（文档/版本/片段/标题），引用阅读不因代表列表重置 `selectedId`，直接按引用文档与版本回读；引用版本已被移除/不可用时显示版本、标题与不可用说明。
    - `frontend/src/CitationReader.tsx` 同步改为按引用键保存手动版本，避免切换引用时错用旧版本。
    - 测试：`frontend/tests/knowledge_qa.py` 用受控 ask 响应指向历史版本文档，断言知识页直接回读 `HISTORICAL_CONTENT`、显示已失效与历史版本；再用已移除文档引用断言显示“引用的历史版本 1999-01-01（已移除版本）不可用”；聊天来源面板历史版本切换继续通过。

12. **重同步/恢复关联与失败诊断**
    - `frontend/src/services/formalRun.ts` 在重同步快照、停止对账与终态快照收尾时回填 `assistantMessageId` 到运行状态与当前轮次，快照有助手消息但事件丢失时反馈仍归属正确消息；失败快照空白轮显示诊断错误。
    - `frontend/src/services/branches.ts::restoreTurnsFromBranchView` 依据 `runStatus/assistantStatus/errorCode` 恢复终态、停止与错误诊断；空失败轮不再变为 `pendingReply`，取消空轮恢复为已停止，只有非终态无助手轮保持待回复。
    - 测试：`frontend/src/services/formalRunRecovery.test.ts` 新增重同步回填助手 ID 与失败快照诊断用例；`frontend/src/services/branches.test.ts` 更新并新增空失败/取消/无正文终态用例；`frontend/tests/streaming.py`、`conversations.py` 调整刷新后空失败轮断言为诊断错误/非伪待回复；`test_knowledge_qa_review_fixes.py` 断言失败/取消分支视图终态/错误码/空助手。

13. **切换旧版本不递增业务 revision**
    - `backend/app/conversation/state.py::update_conversation_state` 增加 `bump_revision: bool = True`（默认语义不变）；`branch_store.write_layout` 透传；`branch_service.select_branch_version` 以 `bump_revision=False` 更新版本视图与画布快照，仅更新 focus 视图状态。
    - 测试：`backend/tests/test_branching_versions.py` 断言切换前后 `state.revision` 不变，且无新增消息/模型调用/工具执行；既有状态更新与分支反馈/写保护测试通过。

### C. Judgement-call smells

14. **分支视图/助手消息 ID 约定收敛**
    - 新增 `backend/app/conversation/branch_view.py` 承载视图数据加载与轮次视图组装（`view_item`/`linear_view` 共用 `_assemble_view_item`），`branch_service.py` 复用；新增 `backend/app/conversation/message_ids.py` 统一 `assistant:{run_id}` 约定，`repository.py`、`context_loader.py`、`branch_service.py`/`branch_view.py` 共用。

15. **结构化知识证据传递与常量收敛**
    - `ContextBundle` 新增 `knowledge_items` 暴露最终实际选中/裁剪后的知识证据；`knowledge_stage.provided_from_knowledge_items` 直接按 `evidence_id` 映射回校验证据，删除对渲染后 KNOWLEDGE 首行 JSON 的反解析（`provided_from_rendered`），`manager.py` 使用 `bundle.knowledge_items` 生成 `provided`。
    - `MAX_PROVIDED_EVIDENCE = 7` 提升到 `app/rag/qa_contracts.py`，`qa_service.py` 与 `manager.py` 共用，消除魔法数 `7`。
    - 测试：`test_knowledge_qa_review_fixes.py::test_context_bundle_exposes_structured_knowledge_items_for_validation`；既有知识问答/上下文测试通过。

16. **删除死代码**
    - 删除 `backend/app/rag/qa_service.py` 未使用的 `knowledge_qa_context_from_terminal`、`provided_lookup` 及 `Mapping` 导入/导出项。

17. **画布快照严格校验**
    - 新增 `frontend/src/services/canvasSnapshot.ts::parseCanvasSnapshot`，严格校验根字段、已知路线（只接受与已定义路线结构一致的规范对象并保留原对象引用）、行程字段类型/枚举/范围与日期/乘车人/选项边界；任一已识别字段非法或仅含未知键时整份忽略。
    - `frontend/src/main.tsx::applyCanvasSnapshot` 改用严格解析，非法快照保持当前视图并提示“画布快照格式不正确，已忽略”；删除 `branches.ts` 宽松转换。
    - 测试：`frontend/src/services/canvasSnapshot.test.ts` 覆盖正常快照/空值清除与 20+ 非法类型/枚举/范围/未知路线/损坏行程拒绝；`branch_recovery.py` 正常画布恢复继续通过。

18. **分支 API 校验与错误映射收敛**
    - `backend/app/api/branching.py` 用共享 `CanvasSnapshot` 注解（`AfterValidator` + `_validated_canvas`）替代两处重复 canvas validator；新增 `backend/app/api/conversation_errors.py::conversation_http_error`，`api/conversations.py` 与 `api/branching.py` 共用状态码/错误映射。

19. **500 行限制拆分**
    - 修复后拆分：`branch_service.py` → `branch_view.py`；`main.tsx` → `formalSubmission.ts`/`HomeIntro.tsx`；`formalRun.ts` → `formalRunEvents.ts`；测试 `knowledge_qa.py` 辅助响应构造 → `knowledge_qa_support.py`。全部 `backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 下 `.py/.ts/.tsx`（排除 `node_modules`/`dist`）均 ≤500 行；公共导出（`formalRun` 继续重导出 `finalizeRunTurn`/`handleRunEvent`，`branch_service` 继续重导出 `BranchTurnView`）与既有测试保持兼容。

## 2. 新增测试文件与调整

- 后端新增：`backend/tests/test_knowledge_qa_review_fixes.py`
- 后端扩展：`backend/tests/test_knowledge_qa_validation.py`、`test_knowledge_qa_resolution.py`、`test_branching_recovery.py`、`test_branching_versions.py`
- 前端新增：`frontend/src/services/idempotency.test.ts`、`canvasSnapshot.test.ts`；`frontend/tests/w07_review_fixes.py`、`frontend/tests/knowledge_qa_support.py`
- 前端扩展/调整：`branches.test.ts`、`formalRunRecovery.test.ts`、`knowledge_qa.py`、`knowledge.py`、`streaming.py`、`conversations.py`、`streaming_mock.py`（仅补充受控多引用回答分支，不改变既有触发词行为）

## 3. 实施中的 TDD 红灯与失败修复

- 先写后端支持度/否定原因测试，看到 3 项红灯（问句断言误通过、主题错配误通过、数字子串误通过、“不是晚点，是停运”误判个人原因）；实现 `qa_support.py`、校验规则与否定作用域解析后转绿。
- 知识问答用例边界/取消落库/学生购票严格校验/结构化上下文测试先红灯（无脱敏日志、取消落原始 `99%`、学生购买轮绕过校验、`ContextBundle` 无 `knowledge_items`、裸游标被接受、切换版本 revision 自增）；实现后定向与全量转绿。
- 前端先红灯：`idempotency`/`canvasSnapshot` 模块缺失，`branches.ts` 失败空轮仍为待回复，`formalRun` 重同步未回填 `assistantMessageId`；实现后转绿。
- 端到端首次运行 `knowledge_qa.py`：历史不可用引用提示缺少引用标题，已补充 `citationPin.title` 后通过；多引用测试初始问句未触发政策检索，改为带“怎么收”的问句后通过。
- `w07_review_fixes.py` 首次运行断言均通过但临时目录清理遇 SQLite 文件占用退出 1，改为显式关闭 sqlite 连接后退出码 0。
- `chat.py` 一次与并行脚本同跑时出现滚动按钮时序抖动，单独复跑退出码 0；未修改截图基准。
- 既有测试调整仅反映修复后的正确契约：`streaming.py`/`conversations.py` 刷新后空失败轮由“待回复”改为诊断错误；`knowledge.py` 增加共享问答调用断言；`branches.test.ts` 更新失败空轮恢复断言。

## 4. 真实检查命令与结果

所有后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端在 `frontend` 目录执行，并在工作树内重新 `npm run build` 生成自己的 `dist`。

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!` |
| `python -m mypy app` | `Success: no issues found in 171 source files` |
| `python -m pytest -q tests/test_knowledge_qa_review_fixes.py tests/test_branching_recovery.py tests/test_knowledge_qa_validation.py tests/test_knowledge_qa_resolution.py` | `20 passed in 9.37s` |
| 既有知识问答/上下文/运行工具回归定向 | `42 passed in 39.94s` |
| `python -m pytest -q tests/test_branching_versions.py tests/test_branching_feedback.py tests/test_branching_recovery.py tests/test_branching_write_guard.py tests/test_knowledge_qa_review_fixes.py` | `14 passed in 15.51s` |
| `python -m pytest -q`（全量） | `521 passed in 360.52s (0:06:00)`（随后仅删除两个因重构未再使用的常量，并复跑 `ruff`/`mypy` 与知识问答定向 30 项全部通过） |
| `npm run lint` | 通过（无错误输出） |
| `npx tsc --noEmit` | 通过（无错误输出） |
| `npm test` | `Test Files 11 passed (11)`、`Tests 58 passed (58)` |
| `npm run build` | 通过（`dist/index.html 7,394.23 kB`，仅既有依赖 `"use client"` 忽略警告） |
| `python frontend/tests/knowledge_qa.py` | 退出码 0；`OK: knowledge QA shared use case API + formal knowledge page and chat citations, hover preview, source reader with historical versions, no-evidence, error retry, forged citation safety, branch version restore` |
| `python frontend/tests/w07_review_fixes.py` | 退出码 0；`OK: lost POST response retry reuses client_message_id for message and version edit without duplicate message or run; UI stays single logical turn` |
| `python frontend/tests/knowledge.py` | 退出码 0；`OK: knowledge formal API + UI categories, search, chunks, keywords, versions, unavailable, empty, retry, layout, offline regression` |
| `python frontend/tests/chat.py` | 退出码 0（单独复跑）；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| `python frontend/tests/streaming.py` | 退出码 0；`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| `python frontend/tests/branch_recovery.py` | 退出码 0；`OK: branch edit/regenerate versions with followups and canvas snapshots, view-only switch, version feedback and copy, refresh restore, versioned retry, disconnect without duplicate POST, stop preserving draft and partial` |
| `python frontend/tests/conversations.py` | 退出码 0；`OK: conversations formal service, empty state, auto title, Asia/Shanghai grouping (hidden >7d), server search, rename, delete, persisted-only restore without fabricated replies, read-only state isolation, unknown id 404` |
| `python frontend/tests/studio.py` | 退出码 0；`studio OK` |
| `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| `ruff check --config backend/pyproject.toml frontend/tests/knowledge_qa.py frontend/tests/knowledge_qa_support.py frontend/tests/w07_review_fixes.py frontend/tests/knowledge.py frontend/tests/streaming.py frontend/tests/streaming_mock.py` | `All checks passed!` |
| 行数检查（排除 `node_modules`/`dist`/`migrations`） | 无超过 500 行的 `backend/app`、`backend/tests`、`frontend/src`、`frontend/tests` 源文件/测试文件 |

### 全量结果

- `python -m pytest -q`：`521 passed in 360.52s (0:06:00)`。
- 全量后清理：删除 `qa_resolution_rules.py` 中已不用的 `_NEGATED_ABNORMAL_RE` 与 `sufficiency.py` 中已不用的 `_ABNORMAL_CAUSE_TERMS` 两个死常量（行为不变），复跑 `ruff`/`mypy` 通过，并复跑 `test_knowledge_qa_resolution.py`、`test_knowledge_qa_validation.py`、`test_knowledge_qa_review_fixes.py`、`test_knowledge_qa_api.py`、`test_knowledge_qa_chat.py` → `30 passed in 27.91s`。

## 5. 未测项

- **真实 DeepSeek / 在线铁路 API**：未调用、未消耗真实额度；知识问答、流式、失败/取消、幂等与引用校验由 `ControlledModel`、本地 mock OpenAI 兼容服务、临时 SQLite 与受控工具验证。
- **真实 BGE 权重检索**：沿用既有假编码器/假重排器与 BM25-only 降级路径，未因本次修复重新加载真实权重复跑检索评测。
- **真实进程强杀重启**：重启核对沿用既有 TestClient 夹具/持久化执行测试与前端分支恢复测试，未强杀真实 Uvicorn 进程复演；前端失败空轮与重同步回填由 Vitest 与 Playwright 覆盖。
- **票务表/真实交易**：票务表尚未交付；本次修复未新增票务/写工具，写保护与只读边界沿用受控工具/数据库计数断言（`test_branching_write_guard.py`、`test_runs_tools_policy_cancel.py` 等）。
- **其他前端离线脚本**：未重新逐项执行本次任务未列出的 `planner.py`/`comparison.py`/`trips.py`/`voice.py`；已执行 `preview.py`（含已验收首页基准与离线回归）、`studio.py`、`chat.py`、`knowledge.py`、`knowledge_qa.py` 等含离线回归的脚本，首页/知识页既有基准未改动。

## 6. 待用户确认项（新增契约/实现补充）

以下由此前 W07 实现引入、本次修复保留且未删除的协议/实现补充仍属于“新增契约待用户确认”，已在 `docs/api.md`、`docs/database.md`、`docs/tools.md` 标明“待用户知悉”，本次未伪造已确认状态：

1. 分支相关新增端点：`GET /api/conversations/{id}/branches`、`POST /api/conversations/{id}/branches/select`、`POST /api/conversations/{id}/messages/{message_id}/versions`、`PATCH /api/conversations/{id}/messages/{message_id}/feedback`；
2. 既有 `POST /api/conversations/{id}/messages` 可选字段 `canvas`、`write_guard`，以及版本执行拒绝写工具错误码 `WRITE_REPLAY_FORBIDDEN`；
3. 知识页新增端点 `POST /api/knowledge/ask`、引用对象字段扩充、`conversation_states.focus["last_knowledge_qa"]` 观察保留键、`conditions.refund_reason` 异常/普通情形语义；
4. `Last-Event-ID` 严格当前执行游标及 `resync.required(invalid_cursor)` 行为（W03 已记录待用户知悉；本次按已更新契约移除裸数字兼容并同步文档/测试）。

说明：本次未发现可在不削弱验收前提下完全用既有契约替代上述新增端点的方案，因此保留并明确列为交接确认项；如用户不同意，可按记录中的最小移除方案处理（例如仅移除 `last_knowledge_qa` 观察快照不影响引用与安全校验）。

## 7. 交付状态

- 提交分支：`codex/w07-review-fixes`
- 提交 SHA：见最终提交与汇报；完成前已与 `codex/railmind-integration` tip `f6d97f71b5ad875294d9dbf2f0062f2f823a582f` 同步并复验。
