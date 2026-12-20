# E0 传统 NLP 基线实验结果报告

本报告由 `experiments/nlp/run_e0.py` 根据本次实际运行结果自动生成；所有数字均来自本次对 `data/processed/risawoz` 的实际读取与评估，未伪造或手填结果。

## 1. 实际运行命令、环境与固定配置

- 实际运行命令：`python experiments/nlp/run_e0.py --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e0 --seed 20261220 --report docs/nlp-e0-baseline.md`
- 运行时间（ISO 8601）：`2026-12-20T07:36:04+00:00`
- Python：3.11.18（CPython）；平台：Windows-10-10.0.26300-SP0（AMD64）
- 关键依赖版本：`numpy==2.4.6`、`scikit-learn==1.9.1`、`scipy==1.17.1`、`joblib==1.6.0`、`threadpoolctl==3.8.0`、`cloudpickle==3.1.3`、`narwhals==2.31.0`
- 固定随机种子：`20261220`（`LogisticRegression(random_state=seed)`，训练/选参/评估流程不在运行中抽样或打乱）。
- 模型版本：`e0-char-tfidf-ovr-lr-v1`；槽位词典版本：`e0-slot-lexicon-v1`；配置 schema：`e0-config-v1`。
- 输入与离线纪律：仅通过 `risawoz.labels.build_model_input(record)` 读取当前句 `utterance` 作为模型输入；不读取历史、当前轮系统回复、未来消息、`belief_state`、目标描述、原始动作或标签。预测路径 `predict_utterances` 只接收当前句文本并输出冻结意图/槽位预测，不接收记录、真值标签或分组元数据；`intent_loss_mask`、gold 标签与分组（含 `multi_attribute` 读取的 `user_actions`）仅在预测完成后的评估元数据装配与报告阶段计算，不参与特征、训练、选模、阈值或样本筛选，不删选测试样本。全程离线，未启用 DeepSeek，未调用外部铁路 API。

## 2. 数据版本、哈希与样本数

- 处理后数据目录：`data/processed/risawoz`
- `manifest.json` SHA-256：`be9478c605a6c50c017b8a19e723e0b2b84faf0203cadf529bf2daa6a617195d`
- 上游数据：`https://github.com/terryqj0107/RiSAWOZ` @ `1e2d3be2b25a0540519db1664a172d85ddd62b29`，许可 `CC BY-NC 4.0`
- 冻结标签版本：意图 `risawoz-train-intent-v1`（8 类多热：INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_PRICE、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME、REQUEST_DURATION、GREETING、GENERAL）；BIO `risawoz-train-bio-v1`（11 类：O、B-DEPARTURE、I-DEPARTURE、B-DESTINATION、I-DESTINATION、B-DATE、I-DATE、B-TRAIN_TYPE、I-TRAIN_TYPE、B-SEAT_TYPE、I-SEAT_TYPE）。
| 划分 | 处理样本数 | 实际行数 | 屏蔽意图监督（#7 审计） | 全 O 槽位样本（#7 审计） | 文件 SHA-256 |
| --- | --- | --- | --- | --- | --- |
| train | 5071 | 5071 | 3 | 2750 | `864363a868aae3d0919759e40f442d676b11e47191a663bd906b924e2755e15b` |
| dev | 305 | 305 | 0 | 165 | `ad5f4fd01a9bb53de81b1f10580bbd6e3b385293fccdc02de47783dd9ffbb7a5` |
| test | 379 | 379 | 0 | 192 | `5ebfedd8aa58fe988818d76b0669e24f23ff973e7c98b3814896b15ebdf27fcc` |

数据划分严格隔离：仅 train 参与拟合（含槽位词典观测词构建）；dev 仅用于候选模型与逐标签阈值选择；test 仅在模型、词典与阈值冻结后加载并一次性评估。

## 3. 方法与 dev 选参过程

- 意图：当前句字符级 TF-IDF（`analyzer=char`）共享特征，对 8 个冻结意图标签分别拟合独立的二分类逻辑回归（one-vs-rest），逐标签概率与阈值判定；`intent_loss_mask=true` 的样本不参与意图拟合、阈值选择和意图指标。
- 槽位：受控基础领域词表（城市/车站、车型、座席）+ 训练集实体观测词 + 日期正则/训练观测日期词，按最长匹配、不重叠贪心选择，再用局部前后线索判定城市为出发地或目的地；输出原文半开区间 `[start, end)` 并编码为冻结 11 类字符 BIO，缺失或未知实体不臆造，全 O 合法。
- 词典版本 `e0-slot-lexicon-v1`，哈希 `bd29d80f8d0331b3c76643ff74098a10299198af2a30c9363568545e0506989d`；基础词表规模：城市/车站 110、车型 7、座席 12；训练集观测新增：城市 8、日期 15、车型 2、座席 5。
- 候选网格（在 dev 上按主指标 `intent_macro_f1` 选择；综合并列时依次比较 dev 集合完全匹配率、0.5 阈值 dev 宏 F1、候选序号）：

| 候选 | ngram | min_df | C | sublinear | class_weight | dev 宏 F1@0.5 | dev 宏 F1（调阈值） | dev 集合完全匹配 | 选中 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c13_df2_C1_sub | (1, 3) | 2 | 1.0 | 是 | — | 0.9310 | 0.9674 | 0.9016 |  |
| c13_df2_C4_sub | (1, 3) | 2 | 4.0 | 是 | — | 0.9663 | 0.9782 | 0.9213 | 是 |
| c13_df1_C4_sub | (1, 3) | 1 | 4.0 | 是 | — | 0.9652 | 0.9761 | 0.9180 |  |
| c12_df2_C1_sub | (1, 2) | 2 | 1.0 | 是 | — | 0.9389 | 0.9701 | 0.9115 |  |
| c12_df1_C4_sub | (1, 2) | 1 | 4.0 | 是 | — | 0.9665 | 0.9768 | 0.9213 |  |
| c13_df2_C4_plain | (1, 3) | 2 | 4.0 | 否 | — | 0.9663 | 0.9778 | 0.9213 |  |
| c13_df2_C1_balanced | (1, 3) | 2 | 1.0 | 是 | balanced | 0.9476 | 0.9719 | 0.9016 |  |

- 选中候选：`c13_df2_C4_sub`（索引 1）；dev 未屏蔽样本数 305，因 `intent_loss_mask` 排除 0。
- 阈值选择：对每个标签在 dev 上遍历固定阈值网格 0.1～0.9，最大化该标签 F1；并列时按更接近 0.5、再取较低阈值。

| 意图标签 | 选中阈值 | dev 精确率 | dev 召回率 | dev F1 |
| --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 0.50 | 0.9514 | 0.9716 | 0.9614 |
| REQUEST_TRAIN | 0.50 | 0.9468 | 0.9780 | 0.9622 |
| REQUEST_PRICE | 0.50 | 1.0000 | 0.9861 | 0.9930 |
| REQUEST_DEPARTURE_TIME | 0.30 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_ARRIVAL_TIME | 0.50 | 1.0000 | 0.9811 | 0.9905 |
| REQUEST_DURATION | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 0.25 | 0.9412 | 0.9697 | 0.9552 |
| GENERAL | 0.20 | 1.0000 | 0.9286 | 0.9630 |

- dev 选中配置的意图指标（同一指标口径）：宏平均 F1 0.9782，集合完全匹配率 0.9213，严格实体微平均 F1 0.8738（仅作 dev 选参记录，不作为测试成绩）。

## 4. 测试集主指标（冻结后一次性评估）

- 测试样本数：379；意图评估样本数：379；因 `intent_loss_mask` 排除：0。
- 意图宏平均 F1（8 类）：**0.9224**；意图微平均 F1：0.9196；意图集合完全匹配率：**0.8179**（310/379）。
- 严格实体 F1（类别与半开区间同时完全一致）：主口径 micro F1 **0.8462**（精确率 0.7379，召回率 0.9915）；5 类宏平均 F1 0.8482；gold 实体数 355，预测实体数 477，TP=352、FP=125、FN=3；全 O 样本（gold/pred/两者均全 O）：192/124/124。

| 意图标签 | 支持数 | 预测数 | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 203 | 191 | 0.9424 | 0.8867 | 0.9137 |
| REQUEST_TRAIN | 135 | 128 | 0.9375 | 0.8889 | 0.9125 |
| REQUEST_PRICE | 96 | 81 | 1.0000 | 0.8438 | 0.9153 |
| REQUEST_DEPARTURE_TIME | 78 | 71 | 1.0000 | 0.9103 | 0.9530 |
| REQUEST_ARRIVAL_TIME | 85 | 69 | 0.9855 | 0.8000 | 0.8831 |
| REQUEST_DURATION | 28 | 27 | 1.0000 | 0.9643 | 0.9818 |
| GREETING | 38 | 38 | 0.9737 | 0.9737 | 0.9737 |
| GENERAL | 14 | 12 | 0.9167 | 0.7857 | 0.8462 |

| 实体类型 | 支持数 | 预测数 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DEPARTURE | 55 | 68 | 55 | 13 | 0 | 0.8088 | 1.0000 | 0.8943 |
| DESTINATION | 60 | 99 | 57 | 42 | 3 | 0.5758 | 0.9500 | 0.7170 |
| DATE | 69 | 81 | 69 | 12 | 0 | 0.8519 | 1.0000 | 0.9200 |
| TRAIN_TYPE | 82 | 117 | 82 | 35 | 0 | 0.7009 | 1.0000 | 0.8241 |
| SEAT_TYPE | 89 | 112 | 89 | 23 | 0 | 0.7946 | 1.0000 | 0.8856 |

| 延迟指标 | 值 |
| --- | --- |
| 样本数 | 379 |
| 预热调用数 | 20 |
| 总耗时（ms） | 1487.526 |
| 每样本均值（ms） | 3.925 |
| P50（ms） | 3.909 |
| P95（ms） | 4.494 |
| 最小/最大（ms） | 3.023 / 6.132 |
| 计时器 | time.perf_counter |
| 测量边界 | 单样本推理计时包含当前句 TF-IDF 变换、8 个逻辑回归概率计算、阈值判定与词典规则槽位抽取；不含模型加载、语料读取、指标计算与产物写出。 |

## 5. 分组指标

分组依据在运行前固定且可复现，仅在冻结预测完成后的评估报告阶段作为评测元数据计算（读取当前句与评估元数据，其中 `multi_attribute` 读取当前轮原始 `user_actions`），不参与特征、训练、选模、阈值或样本筛选，也不根据测试结果反选样本；同一样本可同时属于多个分组。该口径于 W02 code-review 修复后复跑确认：主指标（意图宏 F1 0.9224、集合完全匹配 0.8179、严格实体 micro F1 0.8462、样本 379）及三组样本数（35/45/152）与原报告一致。

| 分组 | 固定筛选规则 | 样本数 | 意图评估样本数 | 意图宏 F1 | 集合完全匹配率 | 实体严格 micro F1 | 实体严格 macro F1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| short_answer | 去除空白后字符数 ≤ 6（口径：len(utterance with whitespace removed)） | 35 | 35 | 0.7029 | 0.9429 | 0.9565 | 0.4000 |
| multi_attribute | 同轮至少 2 个不同火车 Request 属性（来源：当前轮原始 user_actions 中 act=Request 且 domain=火车 的不同属性数） | 45 | 45 | 0.4394 | 0.4444 | 0.7568 | 0.3600 |
| reference | 当前句含固定线索：这、那、它、他们、她们、它们、该、此、刚才、刚刚、上面、前面、同样、照旧 | 152 | 152 | 0.9001 | 0.8026 | 0.8154 | 0.7967 |

## 6. 错误案例摘要

- 测试样本总数 379；存在任一错误的样本 153（意图错误 69，槽位错误 111）。
- 错误类别计数：`intent_extra_label`=22、`intent_missing_label`=51、`intent_set_error`=69、`slot_spurious_entity`=110、`slot_type_error`=3。

典型意图集合混淆（gold → predicted，按出现次数）：

| 次数 | gold 意图集合 | 预测意图集合 |
| --- | --- | --- |
| 7 | INFORM_CONSTRAINT | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 7 | INFORM_CONSTRAINT、REQUEST_PRICE | REQUEST_PRICE |
| 5 | INFORM_CONSTRAINT、REQUEST_PRICE | INFORM_CONSTRAINT |
| 5 | INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME |
| 5 | REQUEST_PRICE | INFORM_CONSTRAINT、REQUEST_PRICE |

典型槽位错配（类别/边界/漏提/多提，按出现次数）：

| 次数 | 错误类型 | gold | predicted |
| --- | --- | --- | --- |
| 22 | slot_spurious_entity | 无 | TRAIN_TYPE:高铁 |
| 13 | slot_spurious_entity | 无 | SEAT_TYPE:一等座 |
| 13 | slot_spurious_entity | 无 | TRAIN_TYPE:动车 |
| 12 | slot_spurious_entity | 无 | DESTINATION:北京 |
| 10 | slot_spurious_entity | 无 | SEAT_TYPE:二等座 |
| 6 | slot_spurious_entity | 无 | DESTINATION:上海 |
| 6 | slot_spurious_entity | 无 | DESTINATION:厦门 |
| 5 | slot_spurious_entity | 无 | DESTINATION:杭州 |

失败样例节选（完整记录见产物 `error_cases.jsonl`）：

- `test:train_goal_2-30###572:0`：最近在家实在无聊，想去杭州玩玩，请帮我看看下周二下午从上海到杭州的高铁有哪几个车次？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['slot_spurious_entity']；slot_spurious_entity: 无 → DESTINATION[30:32]='杭州'
- `test:train_goal_2-30###572:3`：这个时间倒是可以吃完午餐再出发。如果我想提前一天走，就是下周一上午出发，有哪趟高铁呢？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['slot_spurious_entity']；slot_spurious_entity: 无 → TRAIN_TYPE[39:41]='高铁'
- `test:train_goal_2-30###572:4`：那这趟车什么时候发？什么时候能到杭州呢？；gold 意图 ['REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']；错误类别 ['slot_spurious_entity']；slot_spurious_entity: 无 → DESTINATION[16:18]='杭州'


## 7. 产物结构与实验室读取口径

- 实验产物目录（相对仓库根）：`artifacts/experiments/nlp/e0`（默认 `artifacts/experiments/nlp/e0/`，被 `.gitignore` 排除，不提交大文件）。
- 产物文件：`experiment_run.json`（统一实验记录）、`config.json`、`dev_selection.json`、`model.joblib`、`lexicon.json`、`metrics.json`、`dev_metrics.json`、`predictions_dev.jsonl`、`predictions_test.jsonl`、`error_cases.jsonl`、`error_cases_dev.jsonl`。
- 统一 schema `railmind-experiment-run-v1` 顶层字段：`schema_version`、`experiment_id`、`experiment_group`（本次 `nlp`）、`name`、`config`（含 seed、模型/词典版本、数据版本/哈希、选中超参与阈值、环境信息）、`metrics`（含意图/槽位/分组/延迟/错误摘要）、`artifact_path`（相对路径）、`artifact_files`、`created_at`（带时区 ISO 8601）、`status`；与 `docs/database.md` 的 `experiment_runs` 字段对齐。
- 共享读取与校验接口：`experiments/experiment_artifacts.py` 提供 `build_experiment_run`、`validate_experiment_run`、`write_experiment_run`、`read_experiment_run(path_or_dir)`、`read_experiment_runs(root)`，后续实验室可按统一口径读取与校验；本次未实现实验室 REST/前端。
- 逐样本预测包含 gold/predicted 意图、8 类概率与阈值、gold/predicted 实体半开区间、冻结 11 类 char BIO、分组与 `intent_loss_mask` 标记；错误案例含错误类别与逐条错配详情。

## 8. 与 #7 审计口径的一致性

- 直接复用 #7 冻结的意图/BIO 标签索引与版本（`risawoz-train-intent-v1` / `risawoz-train-bio-v1`）、目标轮样本与原文半开区间，不新增、不改写或复制另一套标签映射。
- 直接读取 `data/processed/risawoz` 官方划分（不修改数据、不重划分）；本次运行前校验 manifest 中文件 SHA-256、行数与标签版本一致。
- 对 `intent_loss_mask=true` 样本屏蔽意图拟合与意图评估（允许全 O 槽位仍参与槽位评估）；多请求 multi-hot、无实体/全 O、未知实体不臆造等口径与 #7 审计保持一致。
- 沿用 #7 披露的跨集文本重叠现实（未按重叠清洗或重划分）；该重叠可能提高同文测试成绩，报告如实保留，不据此篡改测试集。

## 9. 失败、限制与未测项

- 本交付仅实现 E0 当前句基线：不使用历史上下文、不实现 E1 MacBERT、E2/E3、DeepSeek 协同解析、对话状态追踪、任务成功或对话状态完全匹配率；这些未测项不以 E0 结果替代。
- 槽位抽取依赖受控词典/规则，对词表外站名、复杂日期表达、隐式或跨轮继承槽位会漏提或边界错配；训练观测词来自 train，dev 仅用于阈值/候选选择，test 不参与词典或阈值拟合。
- 延迟为本机单进程测量（见第 4 节边界说明），不含模型加载与产物写出；不同机器和负载下数值会变化，因此重复运行的指标/预测可复现，但延迟仅作本机参考。
- 测试标签/文本不参与拟合或选参：自动化用例验证修改 test 文本与标签后冻结模型、阈值、词典、dev 决策与预测结果不变；另有泄漏用例验证仅修改测试集 `user_actions` 分组真值后，冻结模型、阈值、预测结果、dev 指标与分组外主指标不变，仅 `multi_attribute` 分组元数据与分组报告变化；但测试集本身仍沿用官方固定划分，未做去重清洗。
- 本次运行的原始与处理后数据、模型二进制和实验产物均保存在本地被忽略目录，干净环境需先按 `docs/risawoz-data-audit.md` 获取并准备数据后重跑 CLI。
