# RAG 检索对照实验与验收记录（W06 / Issue #21）

本票交付固定 30 题人工核对评测集、R0～R3 检索对照实验入口、指标与失败反例报告、实验室可只读加载的统一产物，以及离线自动化验证。复用生产 `backend/app/rag` 的 BM25、BGE 向量精确检索、RRF、BGE 重排、前五证据去重、基础前三条与关联扩展路径，不另写第二套生产检索；不实现 #20 的生成引用/聊天集成、#17 的推荐解释或 #23 的对话状态追踪；不修改既有生产检索行为、已验收前端、数据库迁移与截图基准。

- 工作树：`C:\Users\33755\AppData\Local\Temp\opencode\railmind-w06-t20`
- 分支：`codex/w06-t20`（起点 `7eb1162cff273fbb522492fd2819e803dcd93c14`，集成分支 `codex/railmind-integration`）
- 新增实验入口与脚本：`experiments/retrieval/{questions.json,questions.py,metrics.py,configuration.py,execution.py,payloads.py,observability.py,runner.py,artifacts.py,cli.py}`
- 新增测试：`experiments/retrieval/tests/{conftest.py,support.py,test_questions.py,test_metrics.py,test_artifacts.py,test_runner_offline.py,test_cli.py}`
- 最小接入：`scripts/check.ps1` 增加 `experiments/retrieval` Ruff 路径与 `pytest experiments/retrieval/tests -q` 检查项
- 真实产物：本地 `artifacts/experiments/retrieval/r0-r3/`（被 `.gitignore` 排除，不提交数据库、索引、权重或大产物）

## 1. 固定题集与人工核对

题集文件 `experiments/retrieval/questions.json`（schema `railmind-rag-eval-questions-v1`）共 30 题：精确词、口语改写、连续追问、易混条款、无依据五类各 6 题；每类固定 `calibration` 3 题 + `final` 3 题。每题记录问题、必要历史、补全后的 `resolved_query`、补全条件 `conditions`、预期行为/状态/充分性/缺失字段、预期结论 `expected_conclusion`、可接受证据、必要证据组合（组内为可接受替代，组间全部必须命中）及可选关联扩展期望证据。证据引用以官方清单文档标识 `document_key` + 文档版本 `version` + 片段 `chunk_key` + 原文位置 `location` 表达，加载时解析为官方确定性片段 UUID 并逐条校验。

固定语料为 `data/knowledge` 当前离线版本：`车票的种类`、`售票窗口退票`、`改签`、`学生`、`随身携带品`、`进出站` 均为 `2026-12-20`，《铁路旅客运输规程》为 `2026-06-01`；共 7 篇启用且已核验文档、68 个片段。未核验且不启用的《铁路旅客禁止、限制携带和托运物品目录》不作为任何有依据题的证据；NE-06（充电宝限制）专门期望拒答，不得引用未核验目录或编造限制。所有 `expected_conclusion` 均按 `data/knowledge` 原文人工概括核对，题集加载测试验证每条引用与版本、片段和原文位置一致。

证据简称：`WR=12306-window-refund`、`WE=12306-window-endorse`、`ST=12306-student`、`LG=12306-luggage`、`EE=12306-enter-exit`、`RG=12306-sale-ticket-means`；`[...|...]` 表示组内可接受替代，`；` 分隔的必要组必须全部命中。

| ID | 类别/划分 | 问题 | 必要历史 | 补全问题（条件） | 必要证据组合 | 期望扩展证据 | 预期行为/状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EX-01 | exact_term/calibration | 退票费怎么收？ | - | 退票费怎么收（-） | [WR:qa-5] | - | answer/SUCCESS |
| EX-02 | exact_term/calibration | 哪些情况不办理退票？ | - | 哪些情况不办理退票（-） | [WR:qa-3\|RG:article-46] | - | answer/SUCCESS |
| EX-03 | exact_term/calibration | 每名旅客最多可以携带多少条香烟？ | - | 乘车携带香烟有什么规定（-） | [LG:qa-5] | - | answer/SUCCESS |
| EX-04 | exact_term/final | 开车前48小时以上改签费怎么收？ | - | 开车前48小时以上改签费怎么收（-） | [WE:qa-9\|WE:qa-3] | - | answer/SUCCESS |
| EX-05 | exact_term/final | 学生优惠票限于哪些席别？ | - | 学生优惠票限于哪些席别（-） | [ST:qa-3] | - | answer/SUCCESS |
| EX-06 | exact_term/final | 运行中断时旅客要求出具证明怎么办？ | - | 运行中断时旅客要求出具证明怎么办（-） | [RG:article-94] | - | answer/SUCCESS |
| CO-01 | colloquial/calibration | 买学生票需要什么条件？ | - | 购买学生优惠票需要哪些条件（-） | [ST:qa-2] | - | answer/SUCCESS |
| CO-02 | colloquial/calibration | 手机上和窗口都能退票吗？ | - | 办理退票的途径有哪些（-） | [WR:qa-1] | - | answer/SUCCESS |
| CO-03 | colloquial/calibration | 能带宠物上车吗？ | - | 可以携带动物乘车吗（-） | [LG:qa-4] | - | answer/SUCCESS |
| CO-04 | colloquial/final | 行李带超重了会怎么处理？ | - | 发现旅客违章携带物品如何处理（-） | [LG:qa-3] | - | answer/SUCCESS |
| CO-05 | colloquial/final | 刷身份证怎么进站检票？ | - | 旅客怎样检票（-） | [EE:qa-3] | - | answer/SUCCESS |
| CO-06 | colloquial/final | 爸妈搬家了学生票区间怎么改？ | - | 父母迁居时学生优惠票乘车区间怎么办（-） | [ST:qa-13] | - | answer/SUCCESS |
| FU-01 | follow_up/calibration | 那毕业生呢？ | 学生优惠票怎么买？ | 毕业生如何购买学生优惠票（-） | [ST:qa-4\|ST:qa-2] | - | answer/SUCCESS |
| FU-02 | follow_up/calibration | 那还能退吗？ | 列车已经开了还能退票吗？ / 列车晚点了 | 列车晚点导致未乘车怎么退票（refund_reason=列车晚点） | [RG:article-51] | [RG:article-45\|RG:article-46] | answer/SUCCESS |
| FU-03 | follow_up/calibration | 提前八天退呢？ | 退票费怎么收？ | 开车前8天以上退票费怎么收（-） | [WR:qa-5] | - | answer/SUCCESS |
| FU-04 | follow_up/final | 收多少比例？ | 改签费怎么收？ / 开车前不到24小时改到第二天 | 开车前不足24小时改签乘车日期之后列车改签费比例（-） | [WE:qa-9] | - | answer/SUCCESS |
| FU-05 | follow_up/final | 新生当年能买几次？ | 学生票每学年能买几次？ | 新生当年可以购买几次学生优惠票（-） | [ST:qa-2\|ST:qa-4] | - | answer/SUCCESS |
| FU-06 | follow_up/final | 最晚什么时候办？ | 列车停运了可以退票吗？ | 列车停运退票办理期限（-） | [RG:article-52] | [RG:article-45\|RG:article-46] | answer/SUCCESS |
| CF-01 | confusable_clause/calibration | 列车已经开了还能退票吗？ | - | 列车已经开了还能退票吗（-） | [WR:qa-3\|RG:article-46]；[RG:article-51\|RG:article-52\|RG:article-50\|RG:article-33] | - | clarify/NEEDS_INPUT |
| CF-02 | confusable_clause/calibration | 列车晚点导致没坐上车，退票要手续费吗？ | - | 列车晚点导致未乘车退票收退票费吗（refund_reason=列车晚点） | [RG:article-51] | - | answer/SUCCESS |
| CF-03 | confusable_clause/calibration | 开车前不足48小时改签票面乘车日期以前的列车要钱吗？ | - | 开车前不足48小时改签票面乘车日期以前的列车要钱吗（-） | [WE:qa-3\|WE:qa-9] | - | answer/SUCCESS |
| CF-04 | confusable_clause/final | 开车后改签的车票还能退票吗？ | - | 开车后改签的车票还能退票吗（-） | [WR:qa-3\|RG:article-46\|WE:qa-5] | - | answer/SUCCESS |
| CF-05 | confusable_clause/final | 因为地震不能按车票乘车，退票收手续费吗？ | - | 因自然灾害不能乘车退票收退票费吗（-） | [RG:article-33\|RG:article-50] | - | answer/SUCCESS |
| CF-06 | confusable_clause/final | 列车因空调设备故障在运行过程中不能修复，退票退多少？ | - | 列车因空调设备故障在运行过程中不能修复，退票退多少（-） | [RG:article-50-4] | [RG:article-50\|RG:article-50-1\|RG:article-50-2\|RG:article-50-3] | answer/SUCCESS |
| NE-01 | no_evidence/calibration | 量子纠缠火星旅行是什么？ | - | 量子纠缠火星旅行是什么（-） | 无（拒答） | - | refuse/NO_RESULT |
| NE-02 | no_evidence/calibration | 上海迪士尼乐园门票多少钱？ | - | 上海迪士尼乐园门票多少钱（-） | 无（拒答） | - | refuse/NO_RESULT |
| NE-03 | no_evidence/calibration | 护照遗失如何补办？ | - | 护照遗失如何补办（-） | 无（拒答） | - | refuse/NO_RESULT |
| NE-04 | no_evidence/final | 列车晚点造成的精神损失赔偿标准是多少？ | - | 列车晚点造成的精神损失赔偿标准是多少（-） | 无（拒答） | - | refuse/NO_RESULT |
| NE-05 | no_evidence/final | 在铁路12306账户里如何兑换航空里程？ | - | 在铁路12306账户里如何兑换航空里程（-） | 无（拒答） | - | refuse/NO_RESULT |
| NE-06 | no_evidence/final | 旅客携带充电宝有什么限制？ | - | 旅客携带充电宝有什么限制（-） | 无（拒答） | - | refuse/NO_RESULT |

### 调参与终评隔离

- 题集按 `calibration` / `final` 在每类固定各 3 题（各 15 题），所有指标分别报告 `all`、`calibration`、`final`；`final` 不参与任何超参数、阈值、规则或题面修改。
- 本题集固定 W05 起点参数（BM25 `k1=1.5,b=0.75`、RRF `k=60`、两路各前 10、R2 前 6 重排、基础前 3、扩展上限 4、向量支持阈值 0.45、`cjk-bigram-v1` 分词），本次实验没有在题集上调整生产参数或规则，也没有用 `final` 反调题集/期望证据；报告中的失败与反例按实际结果保留而非事后改写期望。
- 每题固定 `resolved_query`、`history` 与 `conditions`，不在运行时重新补全；题集只用于检索实验与验收，不参与模型训练（配置 `training=false`、`network_calls=0`、`generation_calls=0`）。

## 2. 实现与产物契约

| 模块 | 职责 |
| --- | --- |
| `questions.py` | Pydantic 严格题集模型、官方 `data/knowledge` 证据引用解析、类别/划分/计数校验；默认 30 题每类 6、每类 calibration/final 各 3 |
| `metrics.py` | 前五按 `chunk_id` 去重、Recall@5/MRR@5/必要证据组全命中、无依据拒答、基础前三条与关联扩展分项、引用核对汇总、重排增益与反例列表、nearest-rank P95 |
| `configuration.py` | 固定配置载荷：题集哈希、语料版本与指纹、索引代号、检索/评分参数、隔离协议、计时口径 |
| `execution.py` | 在隔离临时 SQLite + 临时索引上导入 `data/knowledge`、调用生产 `build_knowledge_index`/`KnowledgeToolService.search_railway_knowledge`/`get_knowledge_source`；预热后重复计时 |
| `payloads.py` | 逐题结果：R0～R3 前五（含片段/章节/位置元数据）、最终证据与前三条/扩展证据、`get_knowledge_source` 逐条引用回读核对、行为匹配 |
| `observability.py` | 环境依赖版本、CUDA 设备与预热计时阶段峰值显存、编码器/重排器设备与降级原因 |
| `runner.py` | `run_retrieval_experiment`：串起隔离运行、指标汇总与结果载荷；`RetrievalExperimentError` |
| `artifacts.py` | 复用 `experiments/experiment_artifacts.py` 的 `railmind-experiment-run-v1`；写 `config.json`/`metrics.json`/`results.json`/`experiment_run.json`；只读加载器 `load_retrieval_experiment` 与 schema 校验 `validate_retrieval_record` |
| `cli.py` | `python experiments/retrieval/cli.py --help`：真实加载本地 BGE 权重（可注入测试假模型），隔离临时库/索引运行并写出产物；非零退出只输出脱敏中文原因 |

- **四组定义**：R0=BM25；R1=BGE-small-zh-v1.5 向量精确检索；R2=R0+R1 经 RRF；R3=R2 前 6 条经 BGE-reranker-base 重排。四组排名均取关联扩展之前的结果，按 `chunk_id` 去重后取前 5 评分；相同条款多个片段不重复计分。
- **指标口径**：Recall@5 为前 5 中可接受证据命中数/可接受证据总数，按有答案题（24 题：除 6 道无依据题外的作答/澄清题）宏平均并保留分子/分母；MRR@5 为前 5 内首个可接受证据名次的倒数，未命中计 0；必要证据全命中为每个必要组至少命中 1 条（组内替代）的题数/有答案题数；无依据题单独检查生产检索返回 `NO_RESULT`、`sufficiency=NONE`、空证据且有官方查询入口。澄清题 CF-01 期望 `NEEDS_INPUT` + `CONFLICT` + `conditions.refund_reason`。
- **生成前三与扩展另验**：R3 最终结果中 `rank_source != RELATED_EXPANSION` 的基础前三单独检查是否覆盖全部必要证据组；`RELATED_EXPANSION` 证据单独统计期望扩展组命中，并在逐题结果中保留扩展来源 `parent/child/related`、扩展前后片段与时间。
- **引用核对**：对 R3 返回的每条最终证据调用生产只读 `get_knowledge_source(chunk_id, version)`，逐项核对状态成功、片段/文档/版本/标题/来源/章节/位置/正文一致且 `available=true`；任何不一致记入 `citation.failures` 与全局 `citation_failures`。引用与结论一致性另做人工核对（见第 3 节）。
- **耗时与显存**：预热一遍 30 题后重置 CUDA 峰值统计，再每题重复 3 次（`--repeats 3`，每组 90 个样本），P95 用 nearest-rank `sorted[ceil(0.95*n)-1]`；R0=生产 `lexical_ms`，R1=`vector_ms`，R2=`lexical_ms+vector_ms+fusion_ms`，R3=`total_ms`（含重排与关联扩展），不含模型生成、数据库快照校验与索引加载耗时。显存为预热后计时阶段（编码器与重排器都驻留 CUDA）的峰值分配/保留，仅代表本机此次驻留方案。
- **只读加载**：`experiments/retrieval/artifacts.py` 的 `load_retrieval_experiment(path_or_dir)` 只读校验 `experiment_run.json`（`experiment_id=rag-r0-r3`、`experiment_group=rag`、`config.experiment_schema_version=railmind-rag-r0-r3-v1`、必需 config/metrics 键与 `all/calibration/final` 分组）并读取同目录 `results.json`；不新增后端 REST 或前端页面，供 #29 实验室按统一产物口径消费。

## 3. 真实模型运行配置与结果（2026-12-21 本机，UTC 记录 `2026-12-20T16:55:50+00:00`）

运行命令（仓库根目录，隔离临时 SQLite/索引由 CLI 自动创建并清理；模型目录指向主工作树本地权重，不提交）：

```powershell
& C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\retrieval\cli.py `
  --embedding-model-dir "D:\Algorithm Design Course Project\artifacts\models\bge-small-zh-v1.5" `
  --reranker-model-dir "D:\Algorithm Design Course Project\artifacts\models\bge-reranker-base" `
  --output-dir "artifacts\experiments\retrieval\r0-r3" `
  --artifact-path "artifacts/experiments/retrieval/r0-r3" `
  --repeats 3
```

真实环境：`railmind` Python 3.11.18，numpy 2.4.6，torch 2.11.0+cu128，transformers 5.27.1，sqlalchemy 2.1.10，pydantic 2.14.4；设备 `NVIDIA GeForce RTX 4060 Laptop GPU`。运行结果：编码器 `bge-small-zh-v1.5` 与重排器 `bge-reranker-base` 均 `device=cuda`、无降级（`degraded_reasons` 全空）；语料 7 文档/68 片段，来源指纹 `815b698d6e0cd253221edc177375ce4730d7b7d677f09e03066a77fb3a5c02e4`，索引代号 `90d6f8e208a22a09`，题集 SHA-256 `3699e0e8ecedc764b62a628b574dd2ec8a2354b95ddce61c0704bf4596fa9b1c`；全部 30 题无错误、无降级，24 道有答案/澄清题均完成重排。

### 3.1 R0～R3 检索指标（分子/分母；因果取前五、扩展前、按片段 ID 去重）

| 划分 | 组别 | Recall@5（分子/分母 = 宏平均题数） | MRR@5（分子/分母） | 必要条款全命中 | 相关命中/可接受总数 |
| --- | --- | --- | --- | --- | --- |
| all | R0 BM25 | **0.951389**（22.833333/24） | **0.918056**（22.033333/24） | **23/24** | 32/37 |
| all | R1 BGE 精确检索 | **0.923611**（22.166667/24） | **0.951389**（22.833333/24） | **24/24** | 31/37 |
| all | R2 RRF | **0.965278**（23.166667/24） | **0.979167**（23.5/24） | **23/24** | 33/37 |
| all | R3 RRF 前 6 重排 | **0.965278**（23.166667/24） | **1.000000**（24/24） | **23/24** | 33/37 |
| calibration | R0 | 0.902778（10.833333/12） | 0.877778（10.533333/12） | 11/12 | 16/19 |
| calibration | R1 | 0.916667（11.0/12） | 0.902778（10.833333/12） | 12/12 | 17/19 |
| calibration | R2 | 0.958333（11.5/12） | 0.958333（11.5/12） | 11/12 | 18/19 |
| calibration | R3 | 0.958333（11.5/12） | 1.000000（12/12） | 11/12 | 18/19 |
| final | R0 | 1.000000（12/12） | 0.958333（11.5/12） | 12/12 | 16/18 |
| final | R1 | 0.930556（11.166667/12） | 1.000000（12/12） | 12/12 | 14/18 |
| final | R2 | 0.972222（11.666667/12） | 1.000000（12/12） | 12/12 | 15/18 |
| final | R3 | 0.972222（11.666667/12） | 1.000000（12/12） | 12/12 | 15/18 |

### 3.2 拒答、生成前三条、关联扩展、引用与重排增益

| 指标 | all | calibration | final |
| --- | --- | --- | --- |
| 无依据恰当拒答（分子/分母） | **2/6（0.333333）** | 2/3 | 0/3 |
| 预期行为匹配（含作答/澄清/拒答） | **25/30** | 14/15 | 11/15 |
| R3 生成基础前三条必要组合全命中 | **23/24** | 11/12 | 12/12 |
| 关联扩展期望组全命中（声明期望的题） | **2/3** | 1/1 | 1/2 |
| 引用回读核对（通过条数/总条数） | **107/107** | 51/51 | 56/56 |
| 含证据题全部引用通过（题数） | **28/28** | 13/13 | 15/15 |
| R3-R2 Recall@5 增益 | 0.000000 | 0.000000 | 0.000000 |
| R3-R2 MRR@5 增益 | **+0.020833** | +0.041667 | 0.000000 |
| R3-R2 必要全命中数变化 | 0 | 0 | 0 |
| 重排改善 / 退化题 | 1（CO-01）/ 0 | 1 / 0 | 0 / 0 |

- 最终证据 107 条中基础重排证据 84 条、关联扩展 23 条（`related` 12、`child` 9、`parent` 2）；28 道有证据题的全部引用都经 `get_knowledge_source` 回读一致；2 道正确拒答题无证据。逐条核对 R3 返回证据与 `expected_conclusion`：24/24 作答/澄清题的最高证据/必要组合正文支持人工核对结论；4 道被错误接受的无依据题返回证据不支撑所问结论，计入拒答反例（见下）。
- 重排增益：CO-01（“买学生票需要什么条件？”）R3 将第 1 名从 R2 的 `学生 问答 3（席别）` 提升为 `学生 问答 2（购买条件）`，MRR 由 0.5 升到 1.0，是唯一重排改善；`final` 划分 R2/R3 指标相同，无重排退化题。无依据 NE-06 的 R3 第 1 名也从 `随身携带品 问答 6（白酒）` 变为 `问答 3（违章携带处理）`，但两者都与充电宝限制无关，属于错误接受而非收益。

### 3.3 预热后检索耗时与显存（不含模型生成）

每组 90 个样本（30 题 × 3 次预热后重复）：

| 指标 | p50 (ms) | p95 (ms) | max (ms) |
| --- | --- | --- | --- |
| R0 BM25（`lexical_ms`） | 0.144 | **0.224** | 0.386 |
| R1 BGE 向量（`vector_ms`） | 9.536 | **10.766** | 11.320 |
| R2 RRF（`lexical+vector+fusion`） | 9.779 | **11.052** | 11.507 |
| R3 完整检索（`total_ms`，含重排与扩展） | 59.241 | **96.759** | 123.654 |
| 其中 `rerank_ms` | 49.113 | 86.119 | 111.584 |
| 其中 `expansion_ms` | 0.006 | 0.088 | 0.094 |
| 其中 `fusion_ms` | 0.065 | 0.080 | 0.091 |

显存峰值（预热后计时阶段，编码器与重排器同时驻留 CUDA）：`cuda_peak_allocated_mb=1265.0`，`cuda_peak_reserved_mb=1336.0`（RTX 4060 Laptop GPU）。耗时与显存为机器/驻留方案相关参考值，结构字段可复现；未计入模型生成（本实验无生成调用）。

### 3.4 失败与反例

1. **CF-01 必要证据全命中缺口（R0/R2/R3 前五）**：`列车已经开了还能退票吗？` 的可接受证据含普通禁退组 `[WR:qa-3 | RG:article-46]` 与异常情形组 `[RG:article-51 | 52 | 50 | 33]`。R0/R2/R3 前五缺少普通禁退组（R1 前五命中 `article-46` 故全命中 24/24）；R3 基础前三条为 52、51、45，未含普通禁退条款，但关联扩展补齐 `article-46`（rank 4），最终仍正确返回 `NEEDS_INPUT`/`CONFLICT`/`missing_fields=["conditions.refund_reason"]`。因此“前五必要全命中 23/24”与“生成前三条 23/24”记录的是扩展前口径，扩展后冲突证据实际完整；该题也说明了为何必须单独统计生成前三条与关联扩展。
2. **CF-04 有界充分性规则过度追问**：`开车后改签的车票还能退票吗？` 的语料明确给出 `改签 问答 5`、`售票窗口退票 问答 3`、`规程第四十六条`，R0/R1/R2/R3 必要全命中且前三条证据都支持“不办理退票”；但生产 `sufficiency.py` 的固定规则只要同时出现“退票/开车后”且无异常情形词，就要求澄清，实际返回 `NEEDS_INPUT`/`NEEDS_CLARIFICATION` 并索要 `conditions.refund_reason`，与期望 `SUCCESS/SUFFICIENT` 不符。这是已知的有界规则误报，未改动生产行为，保留为终评反例。
3. **无依据题 4/6 被错误接受**：仅 NE-01（量子纠缠火星旅行）与 NE-02（上海迪士尼门票）正确返回 `NO_RESULT/NONE`；NE-03（护照遗失补办）、NE-04（列车晚点精神损失赔偿标准）、NE-05（12306 兑换航空里程）、NE-06（充电宝限制）均因生产无证据门控（词元覆盖 ≥0.35 或 ≥2 词元且 ≥0.2，或向量最高相似度 ≥0.45）被表面相关词触发，返回 `SUCCESS/SUFFICIENT` 与不相关/仅相邻条款的证据。NE-04 命中的是晚点退票规则而非赔偿标准；NE-06 命中的是携带品总则/违章处理/香烟等，并未回答充电宝限制，也未暴露未核验禁限带目录。calibration 拒答 2/3、final 拒答 0/3。
4. **FU-06 关联扩展严格期望未命中（分类口径反例）**：该题声明期望扩展证据为第五十一/五十二条关联的 `article-45 | article-46`。实际 R3 将第五十二条排第 1，重排后 `article-45`、`article-46` 已进入基础前三条（rank 2/3），无剩余关联条款需要扩展，故扩展项为空、严格“扩增项命中期望组”记为失败；最终证据并未缺失。其余声明扩展期望的 FU-02 与 CF-06 均命中（`related`/`parent`/`child` 补齐），故扩展期望命中 2/3。
5. **重排反例观察**：有答案题未出现 R3 相对 R2 退化；但无依据 NE-06 的重排首位从白酒条款变为违章携带处理条款，仍未纠正错误接受，说明重排只能调整候选顺序，不能证明问题可回答。

## 4. 自动化测试与项目检查

默认自动化测试全部离线：使用 `experiments/retrieval/tests/support.py` 的确定性 `FakeEncoder` 与 `FakeOverlapReranker`，真实导入 `data/knowledge` 到临时 SQLite/索引并走生产 `KnowledgeToolService` 与 `get_knowledge_source`；不加载真实 BGE 权重、不联网、不调用 DeepSeek/外部铁路接口、不消耗外部额度。`--no-timing` 输出确定性结构结果（连续两次运行完全相等）；计时模式验证 30 题样本结构、预热后分组统计与内存测量范围。

2026-12-21 在 worktree `railmind-w06-t20` 使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe` 实际执行：

| 命令（工作目录） | 真实结果 |
| --- | --- |
| `python -m ruff check app tests`（`backend`） | `All checks passed!` |
| `python -m mypy app`（`backend`） | `Success: no issues found in 135 source files` |
| `python -m pytest -q tests/test_rag_index.py tests/test_rag_hybrid_retrieval.py tests/test_rag_hybrid_degradation.py tests/test_rag_tools.py tests/test_knowledge_api.py tests/test_knowledge_cli.py tests/test_knowledge_database.py tests/test_knowledge_import.py tests/test_startup.py tests/test_config.py`（`backend`） | `73 passed in 66.33s (0:01:06)` |
| `python -m pytest -q`（`backend` 全量；worktree 内已有被忽略的 `frontend/node_modules`、`frontend/dist` 临时 junction） | `412 passed in 315.63s (0:05:15)` |
| `python -m ruff check --config backend/pyproject.toml experiments/retrieval`（仓库根） | `All checks passed!` |
| `python -m ruff check --config backend/pyproject.toml experiments/nlp experiments/railway experiments/planning experiments/retrieval`（仓库根） | `All checks passed!` |
| `python -m pytest experiments/retrieval/tests -q`（仓库根） | `20 passed in 53.41s`（题集 4、指标 5、产物加载 2、离线运行 4、CLI 5） |
| 真实模型 CLI（见第 3 节命令，仓库根） | 退出码 `0`；30 题全部完成，产物见 `artifacts/experiments/retrieval/r0-r3/`，`load_retrieval_experiment` 可只读加载校验 |
| 文件行数检查（新增 `.py`/`.json` 与测试） | 全部 ≤500 行 |

`experiments/retrieval/tests` 覆盖：题集 30 题/五类各 6/每类 calibration 与 final 各 3、追问历史与无依据拒答约束、证据引用解析到官方确定性 UUID、错误片段/版本拒绝；指标去重/Recall/MRR/必要组组合/基础前三条/扩展期望/拒答与重排增益分子分母；统一 `experiment_run.json` 写入与只读加载及坏 schema 拒绝；离线全量运行、结构可复现、计时/显存字段结构与重复次数校验；CLI 帮助、离线注入假模型写出可加载产物、非法产物相对路径与重复次数拒绝、缺权重时返回 1 且无异常栈。既有生产 `backend/app/rag` 代码未改动，既定 RAG/知识/配置/启动测试全部通过。

## 5. 未测项与已知边界

- 未实现 #20 知识问答生成、引用渲染/聊天集成，也未实现 #23/#17；本实验不调用生成模型，不测量生成耗时或生成引用一致性，只核对检索返回证据与原文引用及人工结论支持度。
- 未修改或重跑前端 ESLint/TypeScript/Vitest/Vite 构建与 Playwright 视觉回归（`frontend/` 未改动，沿用既有基线）；未执行 `scripts/check.ps1` 的完整前端/E2E 流程，仅做最小接线并单独执行对应后端与实验检查。
- 真实模型只在当前 RTX 4060 Laptop GPU 单机上运行一次；P95/显存会随机型、驱动、后台负载与并发驻留方案变化，不是跨机常量；未测量真实模型 CPU 回退耗时、真实 GPU OOM 回退或并发负载下的 P95。
- 样本量小（24 道有答案/澄清题、6 道无依据题，且各划分仅 12/3 题），指标与差异只用于本固定题集验收，不构成统计显著结论；W05 起点阈值/规则未在 calibration 上实际调参，因此本次“隔离”体现为固定参数与独立报告，不声称完成了一轮阈值优化。
- 人工结论核对基于固定题集期望摘要与官方原文逐条阅读；引用核对的自动化部分验证片段/版本/正文/可用性一致，不替代语义级生成结论审查（生成不在本票范围）。
- 共享字段与产物契约：`experiment_run.json` 使用既有 `experiment_group=rag` 与 `experiment_id=rag-r0-r3`，新增 `results.json` 位于同一相对产物目录；未新增数据库表/列或迁移、未新增后端 REST 写接口/训练触发。

## 6. W06 代码审查修复补记（#21）

完整逐项文件、测试与真实命令结果见 [w06-review-fixes.md](w06-review-fixes.md)。

- **CLI 脱敏错误**：`experiments/retrieval/cli.py` 捕获所有 `Exception`，仅输出脱敏中文错误与错误码/安全异常类名，不输出异常原文、文件路径、堆栈或密钥，失败返回退出码 1；题集加载失败同样处理。
- **引用回读加强**：`experiments/retrieval/payloads.py::_verify_citation` 纳入 `title`、`publisher`、`verification_status` 核对，避免来源元数据或核验状态不一致仍判通过。
- **实验一致率可信度**：`experiments/planning/recommendation_experiment.py` 无案例时一致率为 `null`（不再返回伪 1.0），`validation` 要求案例非空，并记录 `scenario_count`/`fixed_count` 与既有 `case_count`。
- 测试：新增 `experiments/retrieval/tests/test_payloads.py`、CLI 未预期异常脱敏用例与推荐实验空案例用例；仓库根实验测试 `27 passed in 55.09s`。
