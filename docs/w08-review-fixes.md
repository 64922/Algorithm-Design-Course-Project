# W08（#24、#14）代码审查修复记录

本文件记录对 W08 集成（起点 `e206e8a`，分支 `codex/w08-t23`/`codex/w08-t13` 合并结果）代码审查发现的修复：硬性规范/行数、REST 来源一致、在线经停、PATCH 必填版本与会话隔离、AgentContext 版本校验、前端跨 plan/跨执行门控、精确同意/拒绝/重试识别、在线整体时限与取消。未修改截图基准确认文件、未放宽既有产品断言、未 push、未修改或关闭任何 GitHub issue、未合并 main。

- 工作分支：`codex/w08-review-fixes`
- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w08-review-fixes`
- 环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；Node/npm + Edge Playwright
- 默认测试不访问外部网络、不调用真实极速数据/DeepSeek 服务；在线测试使用 `backend/tests/fixtures/railway/` 脱敏样本与 `httpx.MockTransport`/受控慢流，凭据仅为测试假值并断言不泄露。

## 1. 逐项修复说明

### A. 硬性规范与代码整洁

1. **真实物理行数 ≤500 与拆分**
   - 使用 `(Get-Content $file).Count`（真实物理行数，含空行/ `__init__.py`）检查 W08 范围 `backend/app`、`backend/tests`、`frontend/src`、`frontend/tests`（排除 `node_modules`/`dist`/`migrations`）：共 380 个 `.py/.ts/.tsx` 文件全部 ≤500 行。
   - 拆分：
     - `backend/app/agent/trip_plan_intent.py`（原 543）→ `trip_plan_fields.py`（309）+ `trip_plan_intent.py`（263），公共导出 `build_plan_trip_task`/`build_modify_trip_task` 不变。
     - `backend/app/planning/modification.py`（原 534）→ `modification_plan.py`（327）+ `modification.py`（214），保留 `__all__` 兼容（`prepare_plan_modification` 仍从 `modification` 导出）。
     - `frontend/src/services/canvas.ts`（原 523）→ `canvasProtocol.ts`（464）+ `canvas.ts`（114），`canvas.ts` 重导出原公共 API。
     - `frontend/src/main.tsx`（原 504）→ `canvasSnapshotView.ts`（56）辅助后为 500 行。
     - `backend/app/agent/manager.py`（原 501）→ `manager_runtime.py`（121）混入（启动/生命周期/事件发射）后为 409 行。
     - `backend/app/planning/canvas.py`（修复中 520）→ `canvas_protocol.py`（168）+ `canvas.py`（382）。
   - 仓库根全量扫描：`experiments/railway/tests/test_validation.py`（597）与 `experiments/railway/tests/test_live.py`（560）为 #12 既有测试文件，不属于 W08 改动/新增范围且本轮未修改；其余所有 `.py/.ts/.tsx`（排除 `node_modules`/`dist`/`migrations`）均 ≤500 行。
2. 删除 `backend/tests/test_w08_plan_canvas_api_tools.py` 为压制 lint 的未使用导入 `make_plan as _unused  # noqa: F401`。
3. 去重/死代码：
   - 合并 `trip_plan_intent.build_modify_trip_task` 中两个相同的 `changes["segments"]` 赋值分支。
   - 删除无调用方的 `tool_state_records.apply_tool_records_to_focus` 及导出。
   - 合并 `railway_source_stage._coerce_context_source` 与 `trip_tool_handlers._context_source` 为共享 `railway_source_stage.context_source(context)`。
   - 在 `app/tool_contract.py` 新增共享 `error_result`/`error_result_from`，替换 `trip_tool_handlers`、`tool_registry`（删除未使用定义）、`railway/service`、`railway/local_service`、`railway/online_service` 重复错误信封拼装。

### B. 规格/行为修复

4. **REST `/api/trips` 来源与在线网关一致**
   - `backend/app/api/trips.py` 的 `GET/PATCH` 通过 `ToolRegistry.railway`（应用装配的 settings/在线客户端）获取 `RailwayQueryService`，不再每次默认本地模拟；`PlanningService` 也复用同一 railway。
   - `PATCH` 新增可选 `conversation_id`，来源按显式会话或确实绑定该计划的会话 `focus["railway_source"]` 经 `resolve_effective_source` 计算：明确 `SIMULATED` 用本地模拟，否则有凭据默认 `ONLINE_JISU`。
   - 在线来源失败时收集 `OnlineRailwayError` 并返回 503 脱敏错误（`code` 为 `RAILWAY_*`、固定中文消息、`retryable` 保留），原计划保持不写入；不会静默改查本地模拟。
   - `GET /api/trips/{id}` 的 `canvas` 按保存计划区间实际来源生成且经停与来源一致（在线候选走只读 `/train/line`）。
5. **画布来源/免责声明/覆盖说明动态化**
   - `planning/canvas.py` 新增 `CANVAS_ONLINE_DISCLAIMER`，`_source` 按 planning_result 或 legs 实际来源（有在线区间取 `ONLINE_JISU`），`_coverage_note`/`_disclaimer` 在线来源标明在线查询、查询时间/时效与缺失未知（null）、不宣称本地模拟；本地文案保持原意。
6. **经停在线/修改后新候选**
   - `OnlineRailwayGateway.stops()`/`OnlineRailwayService.stops_for()` 按在线缓存候选调用只读 `/train/line`，无缓存/无数据/失败返回 `None` 不编造。
   - `RailwayQueryService.stops_for(candidate_ids, source=..., cancel_check=...)` 在线来源走在线网关；缺失时仅对确实存在的本地锁定候选回退本地真实经停（混合/锁定区间），其余保持 `null`。
   - `trip_tool_handlers` 的 `plan_trip` 按当前来源查询经停；`modify_trip_handler` 通过动态 `stops_lookup` 在修改得到新 legs 后按**新 candidate_ids** 查询经停，而非修改前计划旧候选。
7. **PATCH 强制 `expected_revision`**
   - `TripPatchRequest` 缺少 `expected_revision`（含别名 `revision`）或为 null 时返回 422；移除按当前版本宽松通过的逻辑；前端 `modifyTrip` 始终发送 `expected_revision`；更新 api 文档与测试（原 404 调用补上版本）。
8. **PATCH 会话同步隔离**
   - `_matching_states` 只返回 `focus.active_plan` 或最新 `result_refs` 确实引用该 trip 的会话；显式 `conversation_id` 时只检查该会话；`_sync_conversation_binding` 只更新传入的匹配行，无关会话不变。
9. **AgentContext 版本校验不弱化**
   - `build_agent_context` 恢复冲突 revision 拒绝语义：同一 trip 多个不同 revision 时默认不绑定；仅当 `focus.active_plan` 明确指向该 trip 且等于最新追加 ref revision 时绑定该当前版本（适配 W08 追加式历史 refs 契约）。既有 `draft_trip_id` 仅作为本轮新草稿绑定保留。
   - 恢复 `test_tools_review_hardening.py` 原加固断言（冲突 revision 不绑定、允许对象仍保留授权集合），并新增 `active_plan` 确认最新版本/过期 active_plan 不绑定的测试。
10. **前端跨 plan/跨执行门控**
    - `CanvasRevisionGate` 记录当前 `planId` 与各 plan 最高版本：跨 `plan_id` 默认拒绝；已出现过的旧 plan 不能被“允许新计划”重新激活；仅显式 `allowNewPlan`（当前活跃执行）接受全新 plan；`note(..., {makeCurrent:true})` 供用户主动恢复分支版本视图且不回退最高版本。
    - `formalRunEvents.handleRunEvent` 增加当前会话 `entryKey` 检查并对 `canvas.updated` 再次校验当前 run/未停止/未终态，向 `applyCanvas` 传 `{runId, entryKey, allowNewPlan:true}`；`main.tsx` 校验 meta 中 `entryKey` 与当前 `activeRunRef.runId` 后才调用 hook 门控。
    - `useServerCanvas` 的 SSE/直接应用会递增同步 token 使在途 resync 失效；resync 按选项恢复；分支快照经 `canvasSnapshotView.ts` 仅恢复该快照对应版本画布视图、不写后端。
    - 新增 Vitest 覆盖跨 plan 旧事件/旧执行/停止后迟到/会话 key 变更拒绝、当前活跃执行新 plan 接受、分支快照仅本地恢复且不降低门控。
11. **#14 同意/拒绝识别精确化**
    - `detect_source_decision` 返回 `AGREE`/`REFUSE`/`RETRY`/`None`：同意必须包含“模拟/本地模拟”或“同意切换”且先排除否定/在线偏好；`切换到在线/改用在线/换成在线查询` 不算同意；裸“同意”返回 `None`；拒绝词优先。
    - 新增 `RETRY` 分支：单独“重试”不判拒绝、不清状态导致丢失；保持/恢复在线，若保存 `failed_query` 自动注入同工具（`search_trains`/`get_train_details`/`check_availability`）按在线来源只读重跑；成功清除 `pending_switch`/`failed_query`，失败保持在线并重新记录 `pending_switch`，绝不自动切换模拟。无 `failed_query` 时保持原 `pending_switch` 并引导重新发送查询。
    - 补测试：参数化“同意，切换到本地模拟数据”与“用模拟数据”同意后本地重跑、`切换到在线` 不切换、`重试` 在线失败不自动模拟、`重试` 成功清除 pending、新会话隔离保持原测试。
12. **在线调用整体时限/取消**
    - `JisuOnlineClient._request` 以可注入单调时钟从请求开始计算整体 deadline（`railway_timeout_seconds`），在连接前、响应头后、每个流式分块前后检查；慢速滴流总耗时超限中止关闭响应并映射 `RAILWAY_TIMEOUT`/TIMEOUT；取消在分块间检查并关闭响应，不再读取剩余字节；取消/失败不写候选缓存、不返回成功。
    - 新增受控慢流测试（假时钟确定性验证总时限/关闭/只读 2 块）与取消中途中关闭响应且 gateway 不缓存、不成功测试。
13. **前端在线来源与正式画布测试**
    - `sourceLabel` 对 `ONLINE_JISU` 显示“在线查询”、对 `LOCAL_SIMULATED` 显示“本地模拟”；新增 Vitest 覆盖在线来源画布解析、在线 leg/stops 解析与来源标签。
    - 正式入口多城市/跨夜/同站换乘/经停缺失/余票缺失明示继续由既有后端合成测试（`test_w08_plan_canvas_modification.py`）与前端解析/渲染测试（`canvas.test.ts`、`w08_plan_canvas.py`）覆盖；本轮未调用外部在线服务做浏览器 E2E。
14. **文档与待确认项**
    - 更新 `docs/w08-t23-plan-canvas.md`、`docs/w08-t13-online-railway.md` 的行为、行数与真实命令结果；更新 `docs/api.md`、`docs/tools.md`、`docs/database.md` 的 W08 补充；保留“待用户知悉”标记。

## 2. 真实检查命令与结果

所有后端命令在 `backend` 目录使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`；前端命令在 `frontend` 目录执行。

| 工作目录 | 命令 | 真实结果 |
| --- | --- | --- |
| `backend` | `python -m ruff check app tests` | `All checks passed!` |
| `backend` | `python -m mypy app` | `Success: no issues found in 190 source files` |
| `backend` | `python -m pytest -q tests/test_w08_plan_canvas_api_tools.py tests/test_w08_review_fixes.py tests/test_w08_plan_canvas_modification.py tests/test_w08_plan_canvas_planner.py tests/test_w08_plan_canvas_flow.py tests/test_tools_review_hardening.py tests/test_online_railway_client.py tests/test_online_railway_source_switch.py tests/test_online_railway_service.py tests/test_online_railway_source_tools.py` | `66 passed in 39.90s` |
| `backend` | `python -m pytest -q`（全量最终复跑） | `587 passed in 392.02s (0:06:32)` |
| `frontend` | `npm run lint` | 通过（无错误输出） |
| `frontend` | `npx tsc --noEmit` | 通过（无错误输出） |
| `frontend` | `npm test` | `Test Files 12 passed (12)`、`Tests 69 passed (69)` |
| `frontend` | `npm run build` | 通过（既有 `"use client"` 忽略警告，生成 `dist/index.html` 7,423.31 kB / gzip 5,203.07 kB） |
| 仓库根 | `python frontend/tests/w08_plan_canvas.py` | 退出码 0；`OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, editor PATCH revision/409 latest, abandon, refresh recovery` |
| 仓库根 | `python frontend/tests/planner.py` | 退出码 0；`OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan` |
| 仓库根 | `python frontend/tests/chat.py` | 退出码 0；`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| 仓库根 | `python frontend/tests/streaming.py` | 退出码 0；`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| 仓库根 | `python frontend/tests/branch_recovery.py` | 退出码 0；`OK: branch edit/regenerate versions with followups and canvas snapshots, view-only switch, version feedback and copy, refresh restore, versioned retry, disconnect without duplicate POST, stop preserving draft and partial` |
| 仓库根 | `python frontend/tests/preview.py` | 退出码 0；`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search` |
| 仓库根 | 真实物理行数检查（`(Get-Content $file).Count`，W08 范围 4 目录排除 `node_modules`/`dist`/`migrations`，含 `__init__.py` 与新增拆分文件） | 380 个 `.py/.ts/.tsx` 文件全部 ≤500 行（最大 `frontend/src/main.tsx` 500）；仓库根全量扫描仅 #12 既有 `experiments/railway/tests/test_validation.py` 597、`test_live.py` 560 超 500（非 W08 范围、未修改） |

## 3. 未测项

- **真实外部服务**：未调用真实极速数据在线 API 或真实 DeepSeek 模型；默认测试/E2E 均使用脱敏回放、`MockTransport`、受控慢流与受控模型/mock OpenAI；真实在线凭据下 REST GET/PATCH 与浏览器端到端未实测（由离线在线客户端+MockTransport 集成测试覆盖）。
- **浏览器在线来源 E2E**：正式画布在线来源解析/标签用 Vitest 覆盖，未在浏览器中接真实在线 mock 后端做完整在线来源 E2E；本地模拟正式画布 E2E 已由 `w08_plan_canvas.py` 复验。
- **真实进程取消中断在途 HTTP**：整体时限/取消关闭响应由受控慢流与 `MockTransport` 单元测试覆盖，未启动真实网络流复演进程级取消。
- **真实网络跨日 `day` 字段语义、真实极速服务 live 回归、进程重启/多进程缓存**：沿用 `docs/w08-t13-online-railway.md` 未测说明，本轮未新增外部调用。
- **多用户/并发 PATCH**：本机单用户单进程范围；未做 SQLite 多进程并发 PATCH 压测。
- **`experiments/railway/tests` 行数**：两个 #12 既有测试文件超过 500 行，按“范围限定 W08”未修改；未运行本轮未涉及的 experiments/语音/实验室 E2E 脚本。
- **真实多城市/跨夜/同站换乘自然语言 E2E**：仍由后端合成固定数据测试与前端解析/渲染测试覆盖，未在正式入口逐一发送自然语言生成所有组合场景（沿用原范围说明）。

## 4. 待用户确认项（均尚未获得用户明确确认，保留“待用户知悉”）

1. **PATCH `expected_revision` 改为必填**（缺失/ null 返回 422），不再按当前版本宽松通过；前端已始终发送。
2. **REST 来源一致性**：`GET/PATCH /api/trips/{id}` 复用应用在线客户端；`PATCH` 遵循显式/绑定会话 `focus["railway_source"].mode` 或服务端默认（有凭据 ONLINE 优先），在线失败返回 503 脱敏错误并保留原计划、不降级本地；`PATCH` 新增可选 `conversation_id`。
3. **画布动态来源说明**：`CanvasData.source`/`coverage_note`/`disclaimer` 按实际来源生成，在线来源不宣称本地模拟并标明时效/缺失未知；在线经停通过只读 `/train/line` 网关获取，缺失/失败保持 `stops=null`；`modify_trip` 经停按修改后新 candidate_ids 获取。
4. **前端跨 plan/跨执行门控**：全局按当前 plan + 最高 revision + 仅当前合法新计划门控；旧 plan 不能重新激活；分支快照仅本地恢复对应版本画布且不写后端。
5. **AgentContext 版本绑定**：追加式多 revision refs 仅在 `focus.active_plan` 明确指向最新 ref 时绑定当前版本，否则拒绝绑定（保留伪造/冲突 revision 拒绝语义）。
6. **#14 同意/拒绝/重试与调用时限**：裸“同意”/“切换到在线/改用在线/继续在线”不算同意模拟；拒绝/否定优先；单独“重试”保持在线并按 `failed_query` 只读在线重跑（失败不降级）；在线客户端整体 deadline 跨连接/读取/分块检查，慢速滴流超限中止关闭并映射超时，取消关闭响应且不写缓存/不返回成功；在线经停支持。
7. **既有 W08 协议补充**：`CanvasData` 协议/SSE `canvas.updated`、会话 `focus["last_canvas"]`/`focus["active_plan"]`/追加式 `result_refs`、`modify_trip` 启用与 `plan_trip` DRAFT 持久化、`focus["railway_source"]` 状态结构、`ONLINE_JISU` 来源/配置/错误码等（详见 `docs/api.md`、`docs/tools.md`、`docs/database.md` 的 W08 待用户知悉章节）。

## 5. 文件变更概览

- 后端：`backend/app/api/trips.py`、`backend/app/planning/canvas.py`、`canvas_protocol.py`、`modification.py`、`modification_plan.py`、`backend/app/railway/` 下 `online_client.py`、`online_gateway.py`、`online_service.py`、`service.py`、`local_service.py`、`backend/app/agent/` 下 `railway_source_stage.py`、`trip_tool_handlers.py`、`trip_plan_intent.py`、`trip_plan_fields.py`、`tool_registry.py`、`tool_stage.py`、`tool_state_records.py`、`manager.py`、`manager_runtime.py`、`backend/app/tool_contract.py`。
- 后端测试：新增 `backend/tests/test_w08_review_fixes.py`；更新 `test_online_railway_client.py`、`test_online_railway_service.py`、`test_online_railway_source_switch.py`、`test_tools_review_hardening.py`、`test_w08_plan_canvas_api_tools.py`。
- 前端：`frontend/src/services/canvas.ts`、`canvasProtocol.ts`、`useServerCanvas.ts`、`formalRunEvents.ts`、`formalRun.ts`、`canvasSnapshotView.ts`、`canvas.test.ts`、`canvasTestFixtures.ts`、`frontend/src/main.tsx`。
- 文档：`docs/w08-t23-plan-canvas.md`、`docs/w08-t13-online-railway.md`、`docs/w08-review-fixes.md`、`docs/api.md`、`docs/tools.md`、`docs/database.md`。
