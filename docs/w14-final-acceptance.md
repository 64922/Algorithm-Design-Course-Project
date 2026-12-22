# W14 · #33 全系统集成与最终验收

本记录对应唯一父规格 #1 与 W14 白名单 #33（[T30] 全系统集成与最终验收）。起点为集成分支 `codex/railmind-integration` 提交 `57d79d043125fad5195367ffa976dac590dccc07`；W14 先补充「统一检查覆盖全部正式 Playwright 脚本」与「完整旅程/固定票价/改签后退票完成足迹/统一检查覆盖」四类自动化验收，再按 `main...集成` 与 `57d79d0...集成` 两个范围完成代码审查、复验和本交接记录。未修改或关闭父规格 #1，未进入下一波，也未更改任何视觉基准。

## 1. 交付内容

| 文件 | 作用 |
| --- | --- |
| `scripts/check.ps1` | 补齐 W07～W14 的正式 Playwright 脚本，统一检查现覆盖全部 23 个端到端脚本（22 个既有 + `w14_journey.py`）；必需项失败保持非零退出，`-SkipE2E` 跳过属未完成的必需项亦返回非零并列出未执行项 |
| `backend/tests/test_w14_full_journey.py` | 真实 FastAPI + 临时 SQLite + 本地模拟车次 + 固定受控知识索引 + 受控模型（不触网）完整旅程：双人武汉↔上海预算 1500、比较并组合采用、插问学生票政策与「那毕业生呢」追问且画布不变、保存、续编、返程改期、对话购票一单四票、单退小王返程且其余三票快照与状态不变、重复确认幂等 |
| `backend/tests/test_w14_fixed_fare.py` | 受控固定票价样本回归：¥1344／¥1124／¥1476、第一套去程+第二套返程组合 ¥1234（人均 617）、修改返程后去程不变总价 ¥1410、预算 ¥900 时最小增加 ¥224（22400 分）才可行 |
| `backend/tests/test_w14_change_completion.py` | 改签后退票→到达完成→足迹区间回归：旧票 `CHANGED`、替换新票 `ISSUED` 且退票试算为 `CONDITIONS_INCOMPLETE` 不报确定金额、旧票不可再退（`TICKET_NOT_REFUNDABLE`）、单退另一票 `REFUNDED`、其余有效票 `COMPLETED`、订单 `PARTIALLY_REFUNDED→COMPLETED`、已退/被替换旧票不计入足迹、到达前一刻仍未完成、历史 3 条事件可追溯 |
| `backend/tests/test_w14_acceptance.py` | 按 `Script = 'frontend/tests/<name>'` 精确匹配，防止 `scripts/check.ps1` 再次遗漏 `frontend/tests` 正式端到端脚本 |
| `frontend/tests/w14_journey.py` | Windows Edge 1440×900、减少动效、干净临时数据库与真实本地后端：以受控固定票价种子（336／281／369 元）验证预算 1500 三套 ¥1344／¥1124／¥1476、第一套去程+第二套返程组合 ¥1234，再走知识引用阅读/关闭恢复→保存→我的行程续编→返程改期→对话购票→订单中心单退；校验画布/API/库存/票面一致 |
| 本文件 | 干净环境、统一检查、三层验收、53 条故事逐项结果、E/R/P 实验、RTX 4060 资源实测、全分支审查与未实测项 |

## 2. 干净环境初始化、启动与健康检查

在仓库外临时目录 `C:\Users\33755\AppData\Local\Temp\opencode\railmind-w14-clean-env` 以全新空数据库、全新知识索引目录执行，使用 `railmind` 独立 Conda Python 3.11.18（未从网络重建 Conda 环境）：

1. `powershell -File scripts\setup.ps1 -SkipInstall -SkipFrontend` → 退出码 0。全新 SQLite 自动迁移到 `0007_orders_ticketing`，写入 32 个站点、5597 个模拟车次、15633 条库存、5 名模拟乘车人、8 篇官方知识文档/68 个片段；启动检查 `configuration/database/migrations/models/indexes` 全 OK，索引尚未构建时如实提示「可选能力尚未就绪：铁路知识索引」。
2. `python -m app.rag.build_index`（在 `backend` 目录，指向新索引目录，加载本机 `artifacts/models/bge-small-zh-v1.5` 真实权重，57.7 秒）→ 退出码 0，生成 `generation=90d6f8e208a22a09`，文档 7、片段 68、维度 512（未核验禁用文档不进入索引）。
3. `powershell -File scripts\start.ps1 -Mode prod -NoBrowser` 启动单 Worker 服务，`scripts/health_probe.py http://127.0.0.1:8123/api/health --timeout 30` 退出码 0，`/api/health` 返回 HTTP 200、`status=OK`、`missing_capabilities=[]`、首页 HTTP 200（7,587,999 字节）。本地 `.env` 中已有凭据被本机配置读取，因此 `deepseek`/`railway_query` 能力显示可用；本次只使用健康检查与本地数据，未调用任何真实付费接口或写入在线库存。检查完成后已终止测试进程。

依赖一致性：`python -m pip check` → `No broken requirements found.`；`environment.yml`、`backend/requirements.txt`、`frontend/package-lock.json` 为锁定版本，`test_lockfile.py` 纳入全量 pytest。没有自动购买、上传凭据或下载付费资源。

## 3. 统一检查

`scripts/check.ps1` 现统一执行：

- 后端：Ruff、mypy、pytest 与 HTTPX 接口测试、实验目录 Ruff 与 NLP/铁路/规划/RAG 离线实验 pytest。
- 前端：ESLint、TypeScript、Vitest、Vite 生产构建（含离线入口副本生成）。
- Edge Playwright 与视觉回归：`preview`、`chat`、`planner`、`comparison`、`trips`、`studio`、`conversations`、`streaming`、`knowledge`、`voice`、`branch_recovery`、`knowledge_qa`、`w07_review_fixes`、`w08_plan_canvas`、`w09_compare`、`w09_knowledge_canvas`、`w10_orders`、`w10_trips`、`w11_lab`、`w11_refund`、`w12_change`、`w13_footprints`、`w14_journey` 共 23 项，全部串行运行，任一失败记入失败并最终非零退出。

实际运行命令（仓库根，`railmind` 环境）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
```

最终结果（2026-12-22）：退出码 0，`检查结果：全部已执行检查通过`。逐项实际结果：

- 后端：Ruff `All checks passed!`；mypy `Success: no issues found in 260 source files`；`pytest 与 HTTPX 接口测试` **781 passed in 698.92s**；实验 Ruff 通过；NLP 离线实验 127 passed；铁路数据源验证 31 passed；规划搜索离线实验 5 passed；RAG 检索评测 22 passed（离线实验合计 185 passed）。
- 前端：ESLint 通过；TypeScript 通过；Vitest **25 个测试文件、116 项测试通过**；Vite 生产构建通过（`dist/index.html` 7,588.23 kB）。
- Edge Playwright / 视觉回归：上述 23 个脚本全部退出码 0，`w14_journey.py` 输出 `OK: W14 clean-env full journey budget 1500, compare combo adoption, student policy Q&A preserving canvas, save/resume, return change, booking 4 tickets, single refund leaves other 3 tickets unchanged`；全部既有截图基准未修改。
- 首次全量试跑仅 `voice.py` 因固定 180ms 快照断言偶发失败，修正为等待相邻帧波形变化后本次全量全部通过（详见 7.1）。

> 既有视觉基准文件未修改。所有 Edge 脚本使用本机 Edge、固定数据与受控/本地 mock OpenAI，不触网。

## 4. 三层验收

### 第一层 · Windows Edge 用户流程

| 规格要求 | 结果与证据 |
| --- | --- |
| 复用已验收六套 Playwright 脚本及视觉基准，八个界面比对，正式入口无评审控件；首页六路线/12 城照片、输入侧栏、对话/规划/对比/我的行程及后三页联动；保留视口/缩放/减少动效与截图判据 | 通过。`preview.py`、`chat.py`、`planner.py`、`comparison.py`、`trips.py`、`studio.py` 在 `check.ps1` 中通过并逐字节比对既有基准；`w08_plan_canvas.py`、`w09_compare.py`、`w09_knowledge_canvas.py`、`w10_orders.py`、`w10_trips.py`、`w11_lab.py`、`w11_refund.py`、`w12_change.py`、`w13_footprints.py`、`w14_journey.py` 正式入口联动通过 |
| 语音取消/权限拒绝/转写编辑/流式滚动/中断/重试/引用开关/分支反馈；切换旧分支不发业务请求，恢复原会话不重放交易 | 通过。`voice.py`、`streaming.py`、`branch_recovery.py`、`w07_review_fixes.py`、`knowledge_qa.py` 通过；后端与 Vitest 对应 `test_speech*`、`test_runs*`、`test_branching*`、`formalRunRecovery.test.ts`、`runs.test.ts` |
| 双人往返固定样例 ¥1344／¥1124／¥1476，组合 ¥1234；采用后对话与画布一致；¥900 差 ¥224；一套/两套、跨日、待核实、失败保旧、重试、锁定 | 通过。正式入口 `w14_journey.py` 用受控固定票价数据库种子断言画布 ¥1344、对比 ¥1344/¥1124/¥1476、组合与采用 ¥1234；`test_w14_fixed_fare.py` 断言固定金额与预算 ¥900 最小增加 22400 分（¥224）；`comparison.py` 保持离线固定金额与 ¥224 基准；`w09_compare.py` 验证 3/2/1 套布局、组合/锁定/模糊澄清、PATCH 采用、旧引用/未知库存禁用、失败保旧与重试恢复、后续修改一致；跨日/待核实由 `w08_plan_canvas.py` 与后端用例覆盖 |
| 空行程创建、保存、按名搜索、续编、另存与更新；南京多停留一天只顺延后续段；删除原计划不改订单与足迹；逐人退改后切页再查；知识无依据不答；实验室标出真实/模拟/未测 | 通过。`w10_trips.py` 覆盖空态/保存/搜索/续编/更新/另存/复制/删除与 409；`test_w08_plan_canvas_modification.py` 验证南京仅顺延后续段；`w13_footprints.py`、`w14_journey.py`、`test_w14_change_completion.py` 覆盖删除/退改/足迹；`knowledge_qa.py`、`w11_lab.py` 覆盖无依据与模式标识 |

### 第二层 · FastAPI 外部行为

| 规格要求 | 结果与证据 |
| --- | --- |
| pytest + HTTPX 隔离 SQLite/可控服务验证成功、空、非法、依赖故障、并发、回滚；迁移、外键、幂等初始化、金额、时间、版本、错误体、秘密脱敏 | 通过。全量后端 pytest（含 `test_database.py`、`test_conversations_api.py`、`test_runs_*`、`test_online_railway_*`、`test_ticketing_*`、`test_plain` 等）与 `test_scripts.py`、`test_health.py`、`test_config.py`、`test_lockfile.py` 通过；W14 额外覆盖干净环境迁移/初始化/健康 |
| 同时比较周五周六并咨询退票规则；两次查票与检索并发，比较等两次成功，检索失败仍给价差；旧北京查询迟到不覆写新上海；拒绝循环依赖/非法工具/越权对象/非法引用 | 通过（受控依赖）。`test_w09_t25_knowledge_linkage.py` 用 `threading.Barrier(3)` 证明读工具并发且检索失败仍交付两日价格；`test_tool_scheduler*`、`test_tool_registry_graph.py`、`test_runs_tools*`、`test_w09_t25_plan_safety.py` 覆盖迟到结果、依赖环、未知工具、越权对象与引用安全校验 |
| 同轮“第二套去程配第三套返程，顺便问能否带宠物”，后续“晚一小时回来”仍改新组合；新会话缺出发地先追问；新会话不读旧焦点 | 通过（受控依赖）。`test_w09_t25_knowledge_linkage.py`、`test_w09_t25_relative_time.py`、`test_state_tracking_integration.py`、`test_context_builder.py`、`test_w09_compare_flow.py` 覆盖组合后插问与相对时间、新会话追问与隔离 |
| 晚订阅、重复序号、停止、过期缓冲、重启恢复、结果丢失均无重复提交或多终态；重复消息异内容、过期 revision 正确冲突 | 通过。`test_runs_events.py`、`test_runs_recovery.py`、`test_branching_recovery.py`、`test_branching_write_guard.py`、`test_conversations_messages.py`、`test_w08_plan_canvas_api_tools.py`；前端 `formalRunRecovery.test.ts`、`runs.test.ts`、`branch_recovery.py` |
| 双人直达往返一单四票、单退小王返程只影响一张、同站换乘每人两票；并发重复确认仅一次，过期不扣库存，写中断后库存/票据/事件一致；改名删除不改快照，费用变化重报，查询编辑不授权交易 | 通过。`test_w10_ticketing_{domain,confirm,api,flow}.py`、`test_w11_refund_{rules_domain,confirm,edges,api,flow}.py`、`test_w12_change_{domain,confirm,edges,api,flow}.py`、`test_w14_full_journey.py`、`test_w14_change_completion.py`；W14 Edge `w10_orders.py`、`w11_refund.py`、`w12_change.py`、`w13_footprints.py`、`w14_journey.py` 通过 |
| DeepSeek 超时保输入与事实、凭据错误提示配置；铁路故障不报无票、切换前询问；MacBERT 缺失标未运行、缺索引不编造、重排失败标 RRF；显存不足明确 CPU 降级 | 通过（受控替身/本地依赖）。`test_runs_errors.py`、`test_runs_openai_mock.py`、`test_online_railway_source_switch.py`、`test_rag_hybrid_degradation.py`、`test_laboratory_nlp.py`、`test_laboratory_retrieval.py`、`test_speech_runtime.py`、`test_speech_endpoint_errors.py` |

### 第三层 · 独立算法实验

#### E0～E3（NLP；`artifacts/experiments/nlp/e0..e3`，`docs/nlp-*.md`，`experiments/nlp/tests`）

固定 RiSAWOZ 划分与当前轮目标，全程关闭 DeepSeek；E0 当前句字符 TF-IDF + 一对多逻辑回归 + 词典规则槽位，E1 MacBERT 共享编码器，E2 上轮系统回复句对，E3 预测历史状态摘要句对。E1～E3 训练配置一致（`max_length=128`、fp16 AMP、微批 4、梯度累加 4、AdamW lr=2e-5、8 轮、seed 20261220），首轮仅当前句、逐对话重置、先预测再更新；测试集仅最终评估；错误案例与分组可复核，无未来消息/测试标签/历史真值泄漏，历史真值诊断单列。

| 模型 | 意图宏 F1 | 集合完全匹配率 | 实体严格 macro F1 | 实体严格 micro F1 | 测试样本 | 推理 P95 ms（RTX 4060 fp32） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| E0 | 0.9224 | 0.8179 | 0.8482 | 0.8462 | 379 | 4.094（CPU） |
| E1 | 0.9402 | 0.8575 | 0.9347 | 0.9328 | 379 | 30.410 |
| E2 | 0.9449 | 0.8364 | 0.9204 | 0.9140 | 379 | 30.944 |
| E3 | 0.9526 | 0.8839 | 0.9740 | 0.9723 | 379 | 29.616 |

训练资源（RTX 4060 Laptop GPU，8187.5 MB，CUDA 12.8）：E1 987.27 秒/峰值 1964.6 MB；E2 995.69 秒/峰值 1965.1 MB；E3 1000.55 秒/峰值 1993.2 MB。E1/E2/E3 均正常训练完成，无 OOM；短答、多属性、指代分组与失败案例记录在各自 `error_cases*.jsonl` 与 `docs/nlp-*.md`；E0 工具化指标 `0.9224` 已在任务 #9 记录中复现。

#### R0～R3（检索；`artifacts/experiments/retrieval/r0-r3`，`docs/rag-evaluation-experiment.md`，`experiments/retrieval/tests`）

固定 30 题人工核对题集（精确词/口语/追问/易混/无依据各 6，calibration/final 各 3 隔离，final 不参与调参），固定语料 7 篇/68 片段与补全条件，关联扩展前取前 5、按证据去重，R0=BM25、R1=BGE-small-zh-v1.5 向量、R2=RRF、R3=RRF 前 6 经 BGE-reranker-base 重排；全程不生成、不训练、不联网。

| 组 | Recall@5（24 题） | MRR@5 | 必要证据全命中 | 无依据拒答（6 题） | 生成前三条全命中 | 引用核对 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| R0 | 0.9514 | 0.9181 | 23/24（0.9583） | 2/6（0.3333） | — | — |
| R1 | 0.9236 | 0.9514 | 24/24（1.0） | 2/6 | — | — |
| R2 | 0.9653 | 0.9792 | 23/24（0.9583） | 2/6 | — | — |
| R3 | 0.9653 | 1.0 | 23/24（0.9583） | 2/6 | 23/24（0.9583） | 107/107（1.0） |

预热后 P95 延迟（90 样本/组）：R0 0.224 ms、R1 10.766 ms、R2 11.052 ms、R3 96.759 ms；关联扩展期望命中 2/3；R3 重排相对 R2 的 MRR@5 增量 +0.020833，改进 `CO-01`，无回归。RTX 4060 计时阶段峰值显存 allocated 1265 MB、reserved 1336 MB（编码器与重排器均 CUDA）。失败与反例如实保留：`CF-01` 必要证据漏检、`NE-03/04/05/06` 无依据误接受（final 拒答 0/3）、`FU-06` 扩展漏检、`CF-04` 行为不匹配；开列车后/晚点等异常情形由 `CF-01/CF-02/RG` 题与 `docs/rag-evaluation-experiment.md` 区分说明。

#### P0～P2（规划；`experiments/planning/tests`，`docs/planning-search-experiment.md`）

固定 12 场景候选树与评分、无外部查询与生成。本次复跑 `python experiments/planning/cli.py --repeats 50`（2026-12-22，当前机器）：

| 算法 | 总访问节点 | 加权节点减少（分母 P0） | 可行集一致率 | 最优一致率 | 硬违规 | 可行方案总数 | 平均方案多样性 | 平均耗时 ms（仅搜索） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 81 | 0 | 1.0 | 1.0 | 0 | 25 | 2.0833 | 0.5497 |
| P1 | 35 | 0.5679 | 0.5 | 0.9167 | 0 | 9 | 0.75 | 0.2016 |
| P2 | 58 | 0.283951 | 1.0 | 1.0 | 0 | 25 | 2.0833 | 0.4096 |

`validation`：`p2_feasible_set_matches_p0=true`、`p2_best_matches_p0=true`、`p2_hard_violations_zero=true`、`greedy_failure_counterexample_present=true`。覆盖 29/30/180/181 分钟、同城异站、跨夜、三人两票、未知价/余票、预算恰好用尽、局部超支、极值重合与常量指标；P1 失败不能证明无解（保留反例场景 `G1101+G2102` 超预算 vs P0/P2 `G1102+G2101` 可行）。

### 真实服务与 RTX 4060 资源测量

- 真实硬件探测：`torch.cuda.is_available()==True`，`NVIDIA GeForce RTX 4060 Laptop GPU`，显存 8187.5 MB，torch 2.11.0+cu128。
- 真实本机 faster-whisper 转写（`python -X utf8 -m app.speech.benchmark --audio tests/fixtures/audio/wuhan_shanghai.wav --model-dir ..\artifacts\models\speech --device auto --runs 2`，本次实测）退出码 0：第 1 次含加载 5.017 秒、第 2 次热推理 0.423 秒，两次文本一致 `两个人从武汉去上海,坐高铁二等坐。`，`language=zh`、`duration_seconds=4.9529375`、`device=cuda`、`degraded=false`；显存采样 baseline 1081.5 MB / peak 1739.5 MB / after 1675.5 MB。
- 真实 BGE/重排检索与 E1/E2/E3 训练测量来自本机 RTX 4060 真实产物（见上表；搜索/重排与训练分别运行，不假设全部模型同时常驻）。
- 真实 DeepSeek 与真实在线铁路服务：W01 已在 2026-12-20 对极速官方 5 条路线完成 10 次认证调用（连同核对合计 16 次，均在免费 50 次额度内，`verified=true`，记录于 `docs/railway-data-source-validation.md`）；W14 默认回归未重跑真实付费调用。真实 DeepSeek 在线调用、真实模型对复杂工具结果的遵循度以及阿里云市场 6 个候选（无 AppCode）仍未实测。

## 5. 父规格 #1 的 53 条故事逐项核对

状态说明：通过 = 已有可复现自动化/受控实验证据；通过（受控）= 默认验证使用受控模型、替身或离线样本，已在未测项注明真实服务差异。所有条目未把未测项伪报为通过。

### 对话与查询

| # | 故事 | 结果 | 证据 / 未测说明 |
| ---: | --- | --- | --- |
| 1 | 启动后直接进入浅色中文工作台、免登录 | 通过 | `preview.py`、`chat.py`、`test_frontend_serving.py`、`test_scripts.py`、干净环境 `/` HTTP 200 |
| 2 | 从六条灵感路线或自己描述发起规划 | 通过 | `preview.py`（6 路线/12 城照片）、`w08_plan_canvas.py`、`w14_journey.py` |
| 3 | 同一输入框完成查票/规划/咨询/办理，无模式选择器 | 通过 | `w14_journey.py`、`w09_compare.py`、`w09_knowledge_canvas.py`、`w10_orders.py`、`w11_refund.py`、`test_tool_planner.py` |
| 4 | 中文输入法编辑多行草稿 | 通过（受控） | `streaming.py` 模拟 composition 事件与 Shift+Enter 多行；真实 OS 中文输入法人工交互未单独录制 |
| 5 | 本地听写后先检查文字再发送 | 通过（受控） | `voice.py`（授权/实时波形/停止/取消/编辑后手动发送/source=voice/拒权/无设备/错误保草稿/退出释放麦克风）；真实本机模型转写结果见第 4 节基准，浏览器真实麦克风人工未测 |
| 6 | 只追问阻碍下一步的条件 | 通过 | `test_state_tracking*.py`、`test_w09_t25_relative_time.py`、`w10_trips.py`（缺出发地/澄清）；追问优先级见 `docs/orchestration.md` |
| 7 | 区分城市与具体车站 | 通过 | `test_railway_resolve.py`、`test_planning_transfer.py`、`test_planning_search_constraints.py`（同城异站拒绝换乘）、`w08_plan_canvas.py` |
| 8 | 查看车次/席别/始末站/经停/次日到达/票价/余量 | 通过 | `w08_plan_canvas.py`、`planner.py`、`test_railway_details.py`、`test_railway_search.py`、`test_planning_constraints_transfer.py` |
| 9 | 查看数据来源与查询时间，区分在线/模拟/未知 | 通过（受控） | `w08_plan_canvas.py`、`w11_lab.py`、`test_railway_*`、`test_online_railway_mapping.py`、`test_planning_availability_contract.py`；真实在线调用仅 W01 记录，W14 未重跑 |
| 10 | 折叠进度并可停止生成、保留已完成结果 | 通过 | `streaming.py`、`branch_recovery.py`、`test_runs_cancel.py`、`test_runs_events.py`、`formalRun.test.ts` |
| 11 | 复制、反馈、编辑、重新生成，切换版本查看对应追问与画布 | 通过 | `branch_recovery.py`、`w07_review_fixes.py`、`test_branching_{versions,feedback,write_guard}.py`、`branches.test.ts` |
| 12 | 搜索、重命名、删除或续聊原会话 | 通过 | `conversations.py`、`test_conversations_api.py`、`test_conversations_messages.py`、`w10_trips.py` 续编 |
| 13 | 新对话独立，不带入上次旅行要求 | 通过 | `test_state_tracking_integration.py::test_new_conversation_does_not_inherit_focus_summary_or_preferences`、`test_context_builder.py`、`w09_compare.py` 刷新恢复隔离 |
| 14 | 说“第二趟几点到”可查询已展示车次 | 通过 | `test_state_tracking.py`、`test_state_tracking_integration.py`（第二趟引用、过期复核、歧义澄清）、`test_w06_tool_state_integration.py` |
| 15 | 查询失败保留草稿与旧结果，决定重试或同意使用模拟数据 | 通过（受控） | `w09_compare.py`（失败禁用/旧结果保留/重试恢复）、`streaming.py`（失败保草稿/重试）、`test_online_railway_source_switch.py`（切换前同意/拒绝）；真实在线故障未实网触发 |

### 行程与推荐

| # | 故事 | 结果 | 证据 / 未测说明 |
| ---: | --- | --- | --- |
| 16 | 为 1～5 位模拟成人规划单程/往返/多城市 | 通过 | `test_planning_constraints*.py`、`test_w08_plan_canvas_modification.py`、`planner.py`（单人/双人/多城市）、`w14_fixed_fare.py`（双人往返） |
| 17 | 最多四段分别设定日期、停留与乘车要求 | 通过 | `test_planning_constraints*.py`、`test_w08_plan_canvas_modification.py`（南京停留顺延）、`planner.py`（四段）、`test_trips_domain.py` |
| 18 | 区分人均上限与全程总预算 | 通过 | `test_planning_constraints_budget.py`、`test_planning_search_constraints.py`、`w08_plan_canvas.py`（总预算/差额）、`canvas.test.ts` |
| 19 | 比较直达与同站换乘 | 通过 | `test_planning_transfer.py`、`test_planning_constraints_transfer.py`、`test_planning_search_constraints.py`、`planner.py` 场景 4 |
| 20 | 展示综合推荐、实际最低价、实际最短耗时 | 通过 | `test_planning_recommendation*.py`、`comparison.py`、`w09_compare.py`、`serverCompareModel.test.ts` |
| 21 | 展开五项评分并对照实际车次与费用 | 通过 | `w09_compare.py`（“为什么推荐”/五项）、`comparison.py`、`test_w09_compare_protocol.py` |
| 22 | 同尺度时间带、换乘等待与预算占用 | 通过 | `comparison.py` 视觉回归、`w09_compare.py`、`Compare` 前端单测（`serverCompareModel.test.ts`） |
| 23 | 文字或画布锁定去程、替换返程并重新核验 | 通过 | `w09_compare.py`（组合/锁定/解锁/模糊澄清/PATCH 采用）、`test_w09_compare_{flow,adoption,protocol}.py`、`test_w14_fixed_fare.py` |
| 24 | 采用指定方案后对话与画布同步 | 通过 | `w09_compare.py`、`test_w09_compare_flow.py`、`test_w14_full_journey.py`、`w14_journey.py` |
| 25 | 无解时说明至少需增加多少钱或调整多少分钟 | 通过 | `test_planning_recommendation_relaxations.py`、`test_w09_compare_protocol.py`、`comparison.py`/`w09_compare.py` 预算差额与放宽提示 |
| 26 | 余票不明与查询失败分别说明，不误判无票 | 通过 | `test_planning_availability_contract.py`、`test_railway_availability.py`、`test_online_railway_mapping.py`、`w09_compare.py` 待核实与失败文案 |
| 27 | 调整面板宽度、全屏比较并返回，保留草稿与阅读位置 | 通过 | `w09_compare.py`（64% 宽度、方向键、展开/恢复、草稿保留）、`w08_plan_canvas.py`（画布拖动/收起/恢复）、`comparison.py` |
| 28 | 改人数/席别/日期/停留先看差异，确认或放弃修改 | 通过 | `w08_plan_canvas.py`（暂估/放弃不 PATCH/应用带 revision/409 保留）、`test_w08_plan_canvas_modification.py`、`canvas.test.ts` |
| 29 | 插问政策后直接补充原计划不丢失待处理要求 | 通过 | `w09_knowledge_canvas.py`、`test_w09_t25_knowledge_linkage.py`、`test_w14_full_journey.py`、`w14_journey.py` |

### 我的行程与票务

| # | 故事 | 结果 | 证据 / 未测说明 |
| ---: | --- | --- | --- |
| 30 | 保存、重命名、复制、删除计划 | 通过 | `w10_trips.py`、`test_w10_trips_api.py`、`test_w10_trips_planner.py`、`test_trips_service.py` |
| 31 | 最近出发倒计时与城市封面 | 通过 | `trips.py`、`w10_trips.py`、`trips` 视觉基准、`frontend/src/trips/serverTripsModel.test.ts` |
| 32 | 按状态/名称/城市/出发时间/修改时间查找或排序 | 通过 | `w10_trips.py`、`test_w10_trips_api.py`、`trips.py` |
| 33 | 并列查看 2～3 份已保存计划比较真实费用与时间 | 通过 | `w10_trips.py`、`test_w10_trips_api.py`、`trips` 列表/对比测试 |
| 34 | 查看时间线、电子票面、经停站、城市停留、费用与关联订单 | 通过 | `trips.py`、`w10_trips.py`、`w10_orders.py`（关联订单跳转）、`test_w10_trips_api.py` |
| 35 | 明确载入计划续编，选择更新或另存保留原方案 | 通过 | `w10_trips.py`、`test_w10_trips_resume.py`、`w14_journey.py` |
| 36 | 从已完成模拟乘车记录查看城市、次数与估算里程 | 通过 | `w13_footprints.py`（空足迹、3 城/5 次/4170 km、线路高亮）、`test_w14_change_completion.py`、`test_w13_completed_orders.py` |
| 37 | 用昵称区分同行人，无需真实身份 | 通过 | `test_trips_passengers.py`、`test_trips_api`/`test_w10_trips_api.py`、`/api/passengers` 昵称 PATCH |
| 38 | 针对指定人和段模拟购票 | 通过 | `test_w10_review_ticketing_flow.py`、`test_w10_ticketing_api.py`、`w10_orders.py`（只买去程/部分票）、`test_w10_ticketing_flow.py` |
| 39 | 按订单号、城市或乘车人查近期及历史订单 | 通过 | `w10_orders.py`、`test_w10_ticketing_api.py`（q/status/departure_date/trip_id 筛选） |
| 40 | 先询问退票费或改签差额，不触发交易 | 通过 | `w11_refund.py`、`w12_change.py` 只读试算、`test_w11_refund_api.py`、`test_w12_change_api.py`、`test_w11_refund_rules_domain.py`、`test_w12_change_domain.py` |
| 41 | 针对一人一段退改并显示换乘段涉及全部票，不影响他人 | 通过 | `test_w11_refund_{intents,confirm,edges}.py`、`test_w12_change_{intents,confirm,edges}.py`、`test_w14_full_journey.py`、`test_w14_change_completion.py` |
| 42 | 提交前核对对象、金额与期限，文字确认、暂停或改条件，避免误办 | 通过 | `test_w10_ticketing_confirm.py`、`test_w11_refund_confirm.py`、`test_w12_change_confirm.py`、`w11_refund.py`/`w12_change.py`（精确文字门控）、`test_branching_write_guard.py` |
| 43 | 断线重试后只生效一次，避免重复扣减模拟库存 | 通过 | `test_w10_ticketing_confirm.py`（并发/幂等/过期）、`test_w11_refund_edges.py`、`test_w12_change_confirm.py`、`test_branching_write_guard.py`、`branch_recovery.py`、`test_w14_full_journey.py` 重复确认 |
| 44 | 原计划删除或昵称变更后仍能查到原票与退改历史 | 通过 | `w10_orders.py`（改名/改期/删除计划与乘车人改名后票面不变）、`test_w11_refund_edges.py`、`test_w12_change_edges.py`、`test_w13_completed_orders.py` |

### 铁路知识与算法验证

| # | 故事 | 结果 | 证据 / 未测说明 |
| ---: | --- | --- | --- |
| 45 | 分类浏览或直接提问找到适用于当前行程的规则 | 通过（受控） | `knowledge.py`、`knowledge_qa.py`、`w09_knowledge_canvas.py`、`test_knowledge_api.py`、`test_knowledge_qa_*`；E2E 知识索引使用确定性假编码器，真实 BGE 质量见 R 实验 |
| 46 | 从行内引用查看条款、关联例外、版本、出处与核验时间 | 通过 | `knowledge_qa.py`、`w09_knowledge_canvas.py`、`w14_journey.py`、`test_knowledge_qa_api.py`、`test_w09_t25_knowledge_linkage.py` |
| 47 | 缺失事实追问或依据不足说明，不报未核实规则 | 通过 | `test_knowledge_qa_resolution.py`、`test_knowledge_qa_validation.py`、`test_w09_t25_plan_safety.py`、`knowledge_qa.py`、`w11_lab.py` |
| 48 | 追问“那毕业生呢”沿用学生票主题 | 通过 | `test_w09_t25_knowledge_linkage.py`、`test_w14_full_journey.py`、`w14_journey.py` |
| 49 | 开发者查看多意图、实体原文区间与状态变化 | 通过（受控） | `w11_lab.py`、`test_laboratory_nlp.py`、`labModel.test.ts`、`lab.test.ts`；真实 MacBERT 未加载时标 `RULE_ONLY/NOT_RUN`，不伪造置信度 |
| 50 | 查看任务依赖、工具状态、时延及 Token 用量 | 通过 | `test_laboratory_trace.py`、`w11_lab.py`（与 SSE 同源一致、缺失 Token 为 unknown）、`lab.test.ts` |
| 51 | 检查候选证据、融合、重排及最终引用 | 通过（受控） | `test_laboratory_retrieval.py`、`w11_lab.py`（同轮快照、降级回退 RRF、无依据）、R 实验产物；真实重排在 R 实验单独测量 |
| 52 | 在相同输入与划分下比较 NLP、检索、规划实验 | 通过 | `docs/nlp-*.md`、`docs/rag-evaluation-experiment.md`、`docs/planning-search-experiment.md` 与 `artifacts/experiments/*`；`test_laboratory_experiments.py` 只读加载；W14 复跑 P0～P2 并核对 E/R 产物指标与失败反例 |
| 53 | 检查依赖、模型、索引和配置健康状态，区分未运行/降级/真实结果 | 通过 | `test_health.py`、`test_capabilities.py`、`test_startup.py`、`test_config.py`、`w11_lab.py`、第 2 节干净环境健康检查 |

## 6. 代码审查（W14 差异与 main→集成分支全分支）

按 `implement-spec.md` 要求，在集成分支完成后分别审查：

- **W14 差异**：`git diff 57d79d0...HEAD`（W14 提交），Standards 与 Spec 两轴独立子代理审查。
- **全分支差异**：`git diff main...HEAD`（main 到整个集成分支，含 W01～W14），Standards 与 Spec 两轴独立子代理审查；重点检查依赖方向、单一执行路径、协议/领域/持久化/视图边界、凭据脱敏、只读与写事务边界、未删减已验收界面、53 条故事与未测项如实记录。

### 审查发现与处理

| 范围 | 轴 | 发现 | 处理 |
| --- | --- | --- | --- |
| W14 | Standards | 无硬性规范违规；提示测试辅助重复、`piece` 命名、固定金额测试名含魔法数字等轻微判断项 | 重命名 `piece→prepare_post` 与固定票价测试，保留跨后端/前端必要的重复断言（不同进程与类型边界）；无阻塞项 |
| W14 | Spec | 审查时尚未提交 53 条故事/三层验收记录；干净环境、统一检查、E/R/P 与资源测量无集中记录 | 补齐本文件并提交集成分支；完整记录见第 2～7 节 |
| W14 | Spec | 改签后退票未覆盖旧 `CHANGED` 票拒绝与替换票条件不完整 | 在 `test_w14_change_completion.py` 新增旧票 `prepare_refund` → `TICKET_NOT_REFUNDABLE`、替换票 `estimate_fee` → `fee_fen=null/CONDITIONS_INCOMPLETE` 断言 |
| W14 | Spec | `-SkipE2E` 可零退出跳过必需视觉回归；静态覆盖断言为弱子串 | `check.ps1` 在 `-SkipE2E` 时把必需项未完成记为失败并返回非零；`test_w14_acceptance.py` 改为精确匹配 `Script = 'frontend/tests/<name>'` |
| 全分支 | Standards | `experiments/railway/tests/test_validation.py`（597 行）与 `test_live.py`（560 行）超过单文件 500 行上限 | 按关注点拆出 `test_validation_errors.py`（277 行）与 `test_live_aliyun_env.py`（241 行），原文件降至 360/379 行；铁路离线测试 31 项全部通过 |
| 全分支 | Standards | Alembic 迁移引擎未启用 SQLite 外键 PRAGMA | `backend/migrations/env.py` 复用 `create_database_engine`，迁移连接同样启用 `PRAGMA foreign_keys=ON`；`test_database.py` 与迁移升降级 `test_w10_ticketing_schema.py` 通过 |
| 全分支 | Standards | `ServerCompare` 组件直接拼装 selection 线上协议字段 | 在 `services/canvas.ts` 增加 `modifyTripSelection` 与 `ComparisonSelection` 类型并让组件调用，新增 Vitest 断言协议字段；lint/tsc/Vitest/build 通过 |
| 全分支 | Spec | 正式入口未直接断言固定 ¥1344/¥1124/¥1476/¥1234；历史审查曾误认为大产物已入库 | `w14_journey.py` 使用受控固定票价种子在正式 Edge 入口断言全部固定金额；`artifacts/` 按 #1 明确不入库，E/R/P 本地真实产物与原始 JSON 保留在被忽略目录，文档记录指标与失败反例 |
| 全分支 | Standards / Spec | API 的行程会话绑定/复制恢复由接口层直接编排，与在线经停查询分成两次短事务；#1 部分新增协议仍标记「待用户知悉」未获明确确认 | 属既有设计取舍与需用户确认事项，不在 W14 擅自重构或改写既有契约；保留现状并在交接单列入待用户决定 |

## 7. 失败、修复与未实测项

### 7.1 W14 实际失败与修复

- `test_w14_full_journey.py` 首轮在续编会话发送“晚一小时回来”触发 `PLAN_CONFLICT`（返程锁定组合的原返程时刻较晚，加 60 分钟后当日已无可选车次），改用 `docs/w08-t23-plan-canvas.md` 已定义的返程日期修改“把返程改到对应次日”，验证仅返程变化且去程锁定；UI 完整旅程同步采用同一合法修改。属于测试数据选择，不是产品缺陷，未放宽产品约束。
- `test_w14_change_completion.py` 首轮发现到达前一刻较早到达的单张票已是 `COMPLETED` 而最晚一张仍 `ISSUED`、订单仍 `PARTIALLY_REFUNDED`，修正断言为到达边界前订单未完成且至少一张仍 `ISSUED`、到达后全部有效票完成，保留真实边界语义。
- `w14_journey.py` 首轮保存步骤因组合采用后画布为 `DRAFT` 且 `revision>1`，前端按已验收交互弹出保存对话框（更新原计划/另存），改为在对话框点击“更新原计划”后核对 PATCH 与保存状态；此前还修正了测试内固定票价比较的嵌套列表断言与 toast 断言。
- `test_w14_acceptance.py` 首轮按预期失败（`check.ps1` 遗漏 11 个既有正式端到端脚本与 `w14_journey.py`），补齐统一检查后通过。
- 审查后补强：`test_w14_fixed_fare.py` 增加预算 ¥900 最小预算增量 22400 分断言；`w14_journey.py` 的临时数据库替换为受控固定票价车次后，在正式入口断言 ¥1344／¥1124／¥1476／¥1234，并复跑通过；`check.ps1` 的 `-SkipE2E` 改为未完成必需项非零退出。
- 首次全量统一检查仅 `voice.py` 失败：固定等待 180ms 后在负载下偶发波形快照未变化（`levels_a == levels_b`）；改为等待相邻帧 `data-level` 实际变化（仍断言 23 根波形、多档电平且相邻快照不同，不放宽产品要求），复跑 `voice.py` 通过。

### 7.2 未实测项与明确边界

- **真实付费/在线服务**：W14 默认检查未调用真实 DeepSeek，也未重新调用真实在线铁路 API；真实 DeepSeek 模型标识、结构化解析、流式用量、超时与工具调用上限沿用既有未测记录。极速官方真实 live 结果仅代表 2026-12-20 W01 的 5 条路线，不构成实时余票承诺；阿里云市场 6 个候选因无 AppCode 未实测；跨日 `day` 语义未直接实测。
- **真实浏览器语音全链路**：`voice.py` 的转写响应除“模型缺失”外由 `page.route` 受控替身提供，未用真实麦克风录音 + 真实 faster-whisper 在浏览器中做完整端到端；真实本机 GPU 转写耗时与显存由 benchmark 实测，真实 GPU OOM/驱动故障自动降级未人为制造，仅由受控替身覆盖。
- **GPU 资源测量口径**：E、R、speech 的资源数据分别来自独立运行，不代表同时常驻；未做多模型并发显存压测。E1～E3 训练产物与 R 产物是真实本机 RTX 4060 实测，但 W14 未重新训练 E1～E3（耗时约 16/17 分钟且会改动被忽略的大产物），仅核对产物指标、离线测试与资源字段；P0～P2 已在本轮重新运行。
- **算法结果如实保留**：R3 无依据拒答 final 0/3、`CF-01` 漏检、`FU-06` 扩展漏检、`CF-04` 行为不匹配等已作为反例保留，不视为通过；E2 意图宏 F1 与 E3 各指标存在真实退化/差异，未按预期方向修饰。
- **环境复现**：全新独立目录完成了迁移、种子、知识导入、索引构建、启动与健康检查；Conda `railmind` 环境复用已安装的 Python 3.11.18 锁定依赖，未从网络重新执行 `conda env create -f environment.yml`。`pip check` 无冲突，依赖锁定测试通过。
- **浏览器/平台**：仅验证 Windows Edge 1440×900 与离线原型基准；Firefox/Safari、移动端、深色模式、公网部署、多用户登录不在范围或未测。
- **新旅程视觉基准**：W14 新增 `w14_journey.py` 为功能端到端，不新增截图基准也不替换既有基准；已有八个界面的视觉基准由既有脚本继续逐字节核对。
- **性能压测**：SQLite 并发仅同进程多线程确认场景，未做多进程高并发或多用户压测；长音频、多路真实语音排队未测。
- **需用户知悉/决定的既有协议**：分支版本与反馈端点、`POST /api/knowledge/ask`、实验室只读端点、退改试算/候选只读端点及 `QuoteData` 等扩展字段已在 `docs/api.md`、`docs/tools.md`、`docs/database.md` 标注「待用户知悉」，其中部分为既有票面验收所需但尚未获明确确认；W14 未私增写交易接口，是否确认这些补充由用户决定。
- **审查遗留判断项**：`backend/app/api/{trips,trip_management,conversations}.py` 的会话绑定/复制恢复直接编排事务（为避开在线经停查询持有写事务而分两次短事务），未在 W14 重构为独立应用用例；当前具备回归覆盖，但如需严格单向用例边界或跨事务原子性，应由用户确认后再改。

## 8. 交接核对

- 本波唯一票 #33 的验收项逐条见第 3～6 节；父规格 #1 的 53 条故事全部列出结果、证据与未测说明；父规格保持开放，未进入下一波。
- 视觉基准文件未改动；未删除已验收前端交互或另建执行路径；W14 新增协议决策为 0，未引入迁移或依赖变更。
- 本文件随 W14 集成分支提交，最终提交、远端 SHA、#33 评论与关闭记录见交接报告。
