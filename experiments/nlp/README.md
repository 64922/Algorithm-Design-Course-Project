# RailMind NLP 离线数据准备（RiSAWOZ 火车领域）

本目录实现 Issue #7（[T06] RiSAWOZ 数据处理与质量审计）。它从作者仓库的官方
`RiSAWOZ-data/source-data.zip` 与 `RiSAWOZ-data/task1-data-NLU.zip` 只读解析数据，
按 `docs/adr/0004-risawoz-train-domain.md`、`docs/nlp-proposal.md` 与 `docs/dataset-review.md`
生成可复现的火车领域用户轮样本、隔离记录和中文审计报告。

## 数据与许可

- 上游仓库：<https://github.com/terryqj0107/RiSAWOZ>
- 固定提交：`1e2d3be2b25a0540519db1664a172d85ddd62b29`
- 数据许可：CC BY-NC 4.0（仅非商业课程用途，注明来源与改动）
- 原始档案与处理结果写入已被 `.gitignore` 排除的 `data/raw/` 与 `data/processed/`，
  **不提交仓库**。审计报告 `docs/risawoz-data-audit.md` 记录本次实际下载档案的 SHA-256、
  获取日期、计数与质量统计。

## 复现命令

```powershell
# 先在干净环境准备 railmind Conda 环境（由项目 environment.yml 管理），再运行：
python experiments/nlp/prepare_risawoz.py `
  --source-zip data/raw/source-data.zip `
  --nlu-zip data/raw/task1-data-NLU.zip `
  --output-dir data/processed/risawoz `
  --report docs/risawoz-data-audit.md `
  --seed 20261220
```

不传 `--report` 时只写处理数据与 `manifest.json`，不覆盖文档报告。

## 自动化测试

```powershell
python -m pytest experiments/nlp/tests -q
```

测试全部使用 `experiments/nlp/tests/fixtures.py` 构造的合成夹具，不依赖真实档案，也不需要
GPU 或外部网络；覆盖标签索引冻结、动作映射、未知动作单列、掩码与全 O、WordPiece 解码与
原文半开区间回读、非法边界隔离、内容对齐/错位隔离、重复与跨集重叠、确定性复跑，以及未来消息/
当前标准状态/标签变化不改变模型输入的不变性。

## 模块与接口

| 路径 | 职责 |
| --- | --- |
| `prepare_risawoz.py` | CLI 入口：参数解析并输出处理结果与审计报告 |
| `risawoz/labels.py` | 冻结标签与映射版本、动作映射、WordPiece 解码、BIO/字符区间编码、`build_model_input` |
| `risawoz/align.py` | 按 NLU 历史重置点分组，并以文本、角色历史与动作证据做保序对齐与错位回收 |
| `risawoz/pipeline.py` | 读取官方档案、逐划分处理、统计与清单、确定性输出 |
| `risawoz/audit.py` | 重复、跨集重叠、标签支持度、GREETING/GENERAL 与隔离统计 |
| `risawoz/report.py` | 由清单渲染中文 Markdown 审计报告 |

## 冻结标签

意图标签按以下顺序生成多热向量，版本 `risawoz-train-intent-v1`：

1. `INFORM_CONSTRAINT`
2. `REQUEST_TRAIN`
3. `REQUEST_PRICE`
4. `REQUEST_DEPARTURE_TIME`
5. `REQUEST_ARRIVAL_TIME`
6. `REQUEST_DURATION`
7. `GREETING`（训练集审计后保留）
8. `GENERAL`（训练集审计后保留）

规则：

- 仅当前轮 `user_actions` 中领域为 `火车` 的动作参与映射；不同领域动作忽略并记录。
- 未知火车领域动作单列在 `unknown_actions`，不归入 `GENERAL`。
- 若本轮没有任何受支持标签，`intent_loss_mask=true`，但仍保留槽位监督（可为全 O）。

槽位标签版本 `risawoz-train-bio-v1`，共 11 项：
`O`、`B/I-DEPARTURE`、`B/I-DESTINATION`、`B/I-DATE`、`B/I-TRAIN_TYPE`、`B/I-SEAT_TYPE`。
实体以原文半开字符区间 `[start, end)` 与 `text` 保存，`char_labels` 给出原文逐字符 BIO。
日期保留原始标注文本与时段，不按规则改写边界。非法 BIO、无法回溯原文、区间不可回读、
不支持的实体标签全部进入隔离而不是当作 `O`。

## 处理输出

`data/processed/risawoz/` 下生成：

- `train.jsonl`、`dev.jsonl`、`test.jsonl`：确定性顺序的样本；
- `quarantine.jsonl`：按原因隔离的目标轮；
- `manifest.json`：来源与档案哈希、冻结标签、对齐/动作/重复/重叠/标签支持/隔离/文件哈希。

样本字段（`schema_version = risawoz-train-sample-v1`）：

```json
{
  "sample_id": "train:dialogue_id:turn_id",
  "split": "train",
  "dialogue_id": "...",
  "turn_id": 0,
  "role": "user",
  "utterance": "当前用户原句",
  "user_actions": [["Inform", "火车", "出发地", "杭州"]],
  "nlu_actions": [["Inform", "火车", "出发地", "杭州"]],
  "history": [{"turn_id": 0, "role": "user", "text": "此前消息"}, {"turn_id": 0, "role": "system", "text": "此前回复"}],
  "history_ref": {"split": "train", "dialogue_id": "...", "before_turn_id": 0, "message_count": 0},
  "intent_labels": ["INFORM_CONSTRAINT"],
  "intent_multi_hot": [1, 0, 0, 0, 0, 0, 0, 0],
  "intent_loss_mask": false,
  "unknown_actions": [],
  "non_train_actions": [],
  "entities": [{"type": "DATE", "start": 4, "end": 7, "text": "下周六"}],
  "char_labels": ["O", "O", "O", "O", "B-DATE", "I-DATE", "I-DATE"],
  "slot_all_o": false,
  "nlu_entry_index": 1234
}
```

每条样本以 `user_actions` 与 `nlu_actions` 保留来源与 NLU 的原始动作数组深拷贝副本，
字段形状与原始档案一致（不规范化空白或顺序）。

模型输入只通过 `build_model_input(record)` 取当前 `utterance` 与此前可见 `history`；
不包含当前轮系统回复、未来消息、`belief_state`、目标描述、原始动作或任何标签。

## E0 传统 NLP 基线（Issue #8）

E0 仅使用当前句 `utterance`（通过 `build_model_input(record)["utterance"]`）：意图采用
字符级 TF-IDF + 8 个独立二分类逻辑回归（one-vs-rest，逐标签概率与阈值）；槽位采用受控
基础领域词表 + 训练集实体观测词 + 日期正则的词典/规则抽取（最长匹配、不重叠、原文半开
区间 `[start, end)`），再编码为冻结 11 类字符 BIO。仅 train 拟合，dev 选择候选与阈值，
test 在模型/词典/阈值冻结后加载并一次性评估；全程离线，不调用 DeepSeek 或外部 API。

### E0 运行命令

```powershell
# 先准备 railmind 环境与 data/processed/risawoz（见上文 #7 复现命令），再在仓库根运行：
python experiments/nlp/run_e0.py `
  --processed-dir data/processed/risawoz `
  --output-dir artifacts/experiments/nlp/e0 `
  --seed 20261220 `
  --report docs/nlp-e0-baseline.md
```

不传 `--report` 时只写产物；`--project-root` 用于计算统一记录中的相对 `artifact_path`
（默认仓库根）。真实结果报告见 `docs/nlp-e0-baseline.md`。

### E0 产物结构（默认 `artifacts/experiments/nlp/e0/`，已被 `.gitignore` 忽略）

| 文件 | 内容 |
| --- | --- |
| `experiment_run.json` | 统一实验记录，字段与 `docs/database.md` 的 `experiment_runs` 对齐：`experiment_group`、`config`、`metrics`、`artifact_path`（相对路径）、`created_at`，以及 `experiment_id`、`name`、`schema_version`、`artifact_files`、`status` |
| `config.json` | 完整配置：固定种子、模型/词典版本、候选网格、选中超参与阈值、输入纪律、分组规则、延迟口径、数据版本/哈希、环境信息 |
| `dev_selection.json` | dev 候选比较、每标签阈值选择过程与依据（不读取 test） |
| `model.joblib` | 冻结的意图模型（TF-IDF + 逐标签逻辑回归 + 阈值）与槽位抽取器/词典 |
| `lexicon.json` | 槽位词典版本、基础词表、训练集观测词、编译词表、日期正则与哈希 |
| `metrics.json` | 测试集主指标（意图宏 F1、集合完全匹配率、严格实体 micro/macro F1、延迟、样本数、分组、错误摘要） |
| `dev_metrics.json` | dev 指标与 dev 错误摘要（辅助复核选参依据） |
| `predictions_dev.jsonl` / `predictions_test.jsonl` | 逐样本 gold/predicted 意图、8 类概率与阈值、实体半开区间、BIO 序列、分组、`intent_loss_mask` 标记 |
| `error_cases.jsonl` / `error_cases_dev.jsonl` | 逐样本失败案例：意图漏标/多标、槽位类别/边界/漏提/多提及配对详情 |

统一读取/校验接口在 `experiments/experiment_artifacts.py`：
`validate_experiment_run(record)`、`read_experiment_run(path_or_dir)`、
`read_experiment_runs(root)`、`write_experiment_run(directory, record)`；
后续实验室（#32）可按该 schema 读取产物，不启动训练。

### E0 错误指标口径要点

- 意图：只评估未屏蔽样本（`intent_loss_mask=false`）；宏平均 F1 对冻结 8 类取均值，集合
  完全匹配要求 8 维预测与 gold 全等。报告单列因屏蔽排除的样本数。
- 槽位：类别与原文半开区间 `[start, end)` 同时完全一致才算命中；主口径为 micro F1，
  同时给出 5 类 macro F1、逐类型与 TP/FP/FN 分解；全 O 为合法序列。
- 分组：`short_answer`（去空白后字符数 ≤ 6）、`multi_attribute`（同轮至少两个不同火车
  Request 属性，来源为当前轮原始 `user_actions`）、`reference`（当前句命中固定指示/代词
  线索列表）；规则固定且可复现，不根据测试结果反选样本。预测路径只接收当前句文本
  （`predict_utterances`），不读取标签、用户动作或分组元数据；分组仅在冻结预测完成后的
  评估元数据装配与报告阶段计算，不参与特征、训练、选模、阈值或样本筛选，也不删选样本。
  自动化测试验证修改测试标签或分组真值后模型、阈值、预测与分组外指标不变。
- 延迟：预热后单样本推理计时（TF-IDF 变换 + 8 个逻辑回归 + 阈值 + 槽位抽取），不含模型
  加载、数据读取、指标计算与产物写出；报告给出均值/P50/P95/总耗时及测量边界。

## E1 MacBERT 当前句联合模型（Issue #9）

E1 使用共享编码器 `hfl/chinese-macbert-base`（`AutoModel`/`BertModel`，
`add_pooling_layer=False`）联合学习 8 类多标签意图与 11 类 BIO 槽位填充：

- 模型：句首第 0 个 token（`[CLS]`）向量接线性头输出 8 类意图 logits，token 隐状态接线性头
  输出 11 类 BIO logits；训练与推理共用同一模型定义、fast tokenizer、冻结标签映射与解码代码。
- 损失：`L = L_intent + L_slot`。意图为 `BCEWithLogitsLoss`，仅 `intent_loss_mask=false` 样本
  逐元素平均；槽位为 11 类交叉熵，屏蔽特殊符号、padding（`ignore_index=-100`）与无法对齐的
  异常监督，有效 token 取平均；无有效项时该项跳过为 0（保留计算图零值）。
- 分词与对齐：仅用 `risawoz.labels.build_model_input(record)["utterance"]` 经 fast tokenizer
  `return_offsets_mapping=True, truncation=False` 得到 offset；实体首个覆盖子词标 `B-类型`、
  后续标 `I-类型`，`O` 为 `O`。跨 O/实体边界、跨不同实体或无法对齐的子词目标标 `-100` 并
  记录到 `alignment_issues.json`，不静默当 O。`token_length > max_length` 的句子不截断，标记
  `overlong` 隔离并计入 `quarantine.jsonl`，不送入训练/评测。
- 解码：token BIO 预测严格按 offsets 映射回原文字符 BIO 与实体半开区间 `[start, end)`，实体
  文本从原文回读；预测路径只接收当前句文本/utterance，不读取标签、分组或历史。
- 训练配置起点：`max_length=128`、CUDA fp16 AMP、`micro_batch_size=4`、
  `gradient_accumulation_steps=4`、AdamW `lr=2e-5`、`weight_decay=0.01`、无 scheduler、
  `epochs=8`（允许 3～8）、固定种子 `20261220`（random/numpy/torch/cuda，cuDNN 确定性，
  DataLoader 独立 seeded generator）。仅 train 训练；dev 每轮调阈值选模；test 在模型/阈值
  冻结并保存后一次性评估，test 标签不参与训练、选模或阈值。
- 选模与阈值：dev 主指标 `dev_intent_macro_f1_tuned`，并列依次比较
  `dev_entity_strict_micro_f1`、`dev_intent_exact_match_rate_tuned`、较小 epoch；最佳
  checkpoint 的 dev 概率上逐标签在 `0.10～0.90`（步长 0.05）最大化 F1，并列更接近 0.5、
  再较低阈值（与 E0 一致）。

### E1 运行与复现命令

```powershell
# 依赖见 environment.yml / backend/requirements.txt（PyTorch CUDA 12.8 wheel）；
# 准备好 data/processed/risawoz 与本地缓存的 MacBERT 基座权重后，离线运行：
$env:HF_HUB_OFFLINE = "1"
python experiments/nlp/run_e1.py `
  --processed-dir data/processed/risawoz `
  --output-dir artifacts/experiments/nlp/e1 `
  --model-dir artifacts/models/nlp/e1 `
  --seed 20261220 `
  --report docs/nlp-e1-macbert.md

# 仅离线加载已保存最佳产物，对 dev/test 复现推理并写 verification.json：
python experiments/nlp/run_e1.py --verify-only `
  --processed-dir data/processed/risawoz `
  --output-dir artifacts/experiments/nlp/e1 `
  --model-dir artifacts/models/nlp/e1 `
  --report docs/nlp-e1-macbert.md
```

可选参数：`--epochs`（3～8，默认 8）、`--model-name`（默认 `hfl/chinese-macbert-base`，
测试可注入本地 tiny 模型目录）、`--device auto|cuda|cpu`、`--project-root`。`--report`
不传时只写产物。真实完整结果见 `docs/nlp-e1-macbert.md`。

### E1 产物结构（默认被 `.gitignore` 忽略）

| 位置 | 内容 |
| --- | --- |
| `artifacts/experiments/nlp/e1/experiment_run.json` | 统一实验记录（`railmind-experiment-run-v1` 同 E0 schema） |
| `config.json` | 完整配置、环境/GPU/CUDA、种子、数据版本/哈希、过滤隔离计数、选中轮次与阈值 |
| `dev_selection.json` | 每轮 dev trial 指标与阈值选择、最佳轮次与冻结阈值搜索 |
| `training_history.json` | 每轮 train loss（total/intent/slot）、耗时秒、峰值显存 MB、优化步数、学习率、dev 指标、是否选中 |
| `metrics.json` / `dev_metrics.json` | 测试/dev 指标，复用 E0 的意图/严格实体/分组/延迟/错误摘要口径（`schema_version=e1-metrics-v1`） |
| `predictions_dev.jsonl` / `predictions_test.jsonl` | 逐样本 gold/predicted 意图概率与阈值、实体半开区间、冻结 char BIO、分组与 `intent_loss_mask` |
| `error_cases.jsonl` / `error_cases_dev.jsonl` | 失败案例与错配详情 |
| `quarantine.jsonl` / `alignment_issues.json` | 超长隔离记录与子词对齐异常记录（sample_id、token 索引/offset/原因） |
| `verification.json` | `--verify-only` 离线加载复现推理结果，对比已保存 dev/test 预测与指标 |
| `artifacts/models/nlp/e1/` | 可离线加载最佳产物：`config.json`、`model.safetensors`、`heads.safetensors`、tokenizer 文件（`vocab.txt`、`tokenizer.json` 等）、`labels.json`、`thresholds.json`、`metadata.json` |

加载入口 `e1.model.load_artifact_model(model_dir, device=...)` 使用 `local_files_only=True`
禁止联网，并校验标签版本/顺序与冻结映射一致。默认测试离线、不下载模型、不依赖 GPU（CPU 使用
`BertConfig` tiny 模型/tiny tokenizer）；真实训练/验证不进默认 pytest。E1 仅当前句，不包含
E2/E3、DeepSeek 协同或对话状态完全匹配/任务成功率，这些未测项不报告结论。

## E2/E3 上下文增强联合模型（Issue #10）

E2/E3 复用 E1 的模型定义、MacBERT 共享编码器联合损失、fast tokenizer/offset 对齐与解码、
训练/选模/阈值/指标/产物记录及统一 `experiment_run.json`，保持固定划分、目标轮、训练
超参数与指标口径一致；只替换上下文输入策略，全程离线并关闭 DeepSeek。上下文 token、特殊
符号与 padding 的槽位目标为 `-100`，历史不提供实体监督，实体只从当前句 offsets 回读原文
半开区间。超长时只从右端裁剪上下文前缀并保留当前句；当前句自身 `token_length > max_length`
仍标记 `overlong` 隔离，不静默截断；首轮/无上一轮上下文时仅当前句。

- **E2（上一轮系统回复句对）**：只从 `build_model_input(record)["history"]` 取
  `role=system` 且 `turn_id=当前轮-1` 的上一轮系统回复与当前句组成句对；未来消息、当前轮
  系统回复、状态/目标/动作/标签不进入输入。
- **E3（精简预测历史状态摘要句对）**：固定字段顺序为
  `已知条件：出发地/目的地/日期/车型/坐席；最近预测实体；待补充；已回放轮数`
  （`STATE_FIELDS` 固定为 `DEPARTURE/DESTINATION/DATE/TRAIN_TYPE/SEAT_TYPE`，
  摘要版本 `e3-state-summary-v1`）。按 `dialogue_id` 分组、`turn_id` 升序回放：本轮先由
  `state_before` 渲染摘要预测本轮（意图+实体），再用本轮 `predicted_entities` 更新已知条件并
  重算待补充字段与轮数；每个对话重置为空状态。状态更新只用预测实体（argmax，与意图阈值
  无关）与轮数，避免与 dev 阈值选择循环依赖。首个目标轮无此前预测历史仅当前句。
  dev/test 主结果摘要只来自此前模型预测状态（预测历史），不读原始 history 或任何真值标签；
  训练句对摘要使用同对话 train 划分此前目标轮真值实体的 teacher forcing，来源与状态快照
  逐样本写入 `training_context_sources.jsonl` 可追溯；本次不混报历史真值诊断。

### E2/E3 运行与复现命令

```powershell
# 准备 data/processed/risawoz 与本地缓存的 MacBERT 基座权重后，在仓库根串行离线运行：
$env:HF_HUB_OFFLINE = "1"

# 1) E2（上一轮系统回复句对）
python experiments/nlp/run_context.py `
  --experiment e2 `
  --processed-dir data/processed/risawoz `
  --output-dir artifacts/experiments/nlp/e2 `
  --model-dir artifacts/models/nlp/e2 `
  --seed 20261220

# 2) E3（预测历史状态摘要句对）
python experiments/nlp/run_context.py `
  --experiment e3 `
  --processed-dir data/processed/risawoz `
  --output-dir artifacts/experiments/nlp/e3 `
  --model-dir artifacts/models/nlp/e3 `
  --seed 20261220

# 3) 读取 E2/E3 实际产物渲染中文汇总报告（可选 --e1-dir 只读既有 E1 对照）
python experiments/nlp/run_context.py `
  --render-report `
  --e2-dir artifacts/experiments/nlp/e2 `
  --e3-dir artifacts/experiments/nlp/e3 `
  --e1-dir artifacts/experiments/nlp/e1 `
  --report docs/nlp-e2-e3-context.md
```

可选参数：`--epochs`（3～8）、`--model-name`（默认 `hfl/chinese-macbert-base`，测试可注入
本地 tiny 模型目录）、`--device auto|cuda|cpu`、`--project-root`。`--report` 仅与
`--render-report` 搭配；训练命令不传 `--report`。真实结果报告见
`docs/nlp-e2-e3-context.md`。

### E2/E3 产物结构（默认被 `.gitignore` 忽略）

| 位置 | 内容 |
| --- | --- |
| `artifacts/experiments/nlp/{e2,e3}/experiment_run.json` | 统一实验记录（`railmind-experiment-run-v1`，`experiment_id` 为 `nlp-e2`/`nlp-e3`） |
| `artifacts/experiments/nlp/{e2,e3}/config.json` | 完整配置：环境/GPU/CUDA、种子、数据哈希、输入/上下文策略、上下文裁剪统计、选中轮次与阈值 |
| `dev_selection.json` / `training_history.json` | 每轮 dev 选模与阈值选择；训练 loss/耗时/峰值显存/优化步 |
| `metrics.json` / `dev_metrics.json` | 与 E1 同结构的意图/严格实体/三类分组/延迟/错误摘要指标（`e1-metrics-v1` 口径共用） |
| `predictions_{dev,test}.jsonl` | E1 字段外加 `context_source`、`context_text`/`context_used`、`context_trimmed`、`used_pair`、`context_info`、`input_token_count`；E3 另附 `state_before`/`state_after` |
| `error_cases.jsonl` / `error_cases_dev.jsonl` | 失败案例与错配详情，附上下文来源/裁剪/状态信息 |
| `quarantine.jsonl` / `alignment_issues.json` | 当前句超长隔离与当前句子词对齐异常记录 |
| `artifacts/experiments/nlp/e3/training_context_sources.jsonl` | E3 训练摘要来源追溯：`sample_id`、`source_turn_sample_ids`（更早轮次）、`state_before`、`summary`、来源类型与摘要版本 |
| `artifacts/models/nlp/{e2,e3}/` | 可离线加载最佳产物（`config.json`、`model.safetensors`、`heads.safetensors`、tokenizer、`labels.json`、`thresholds.json`、`metadata.json`），与 E1 共用 `e1.model.load_artifact_model` |

### E2/E3 自动化测试

默认测试全部离线、不依赖 GPU/真实权重：`experiments/nlp/tests/test_e23_context.py` 验证 E2/E3
输入来源、固定摘要字段、先预测后更新顺序、每对话重置、训练摘要来源可追溯与当前/未来标签
不变性；`test_e23_encoding.py` 验证句对分词、历史槽位 `-100` 屏蔽、当前句实体解码、上下文
裁剪、首轮句对单句与当前句超长隔离；`test_e23_replay.py` 使用可控替身在 tiny tokenizer 上
验证指代、短答、上下文裁剪与跨对话隔离回放；`test_e23_leakage.py` 验证分组元数据仅作评测、
无上一轮系统回复/首个目标轮回退单句与原始 history 不影响 E3 预测历史摘要；
`test_e23_experiment.py` 用 tiny 模型离线跑通 E2/E3 端到端产物、跨对话回放、确定性复跑、
测试标签变异不变性、产物离线加载回放与汇总报告渲染。真实 E2/E3 训练/汇总报告见
`docs/nlp-e2-e3-context.md`。
