# E2/E3 上下文增强 MacBERT 联合模型实验报告

本报告由 `experiments/nlp/run_context.py --render-report` 根据 E2/E3 实际产物生成，E2/E3 真实训练串行运行；所有数字均来自实际训练、dev 选模与冻结后 test 评估产物，未伪造或手填结果。

## 1. 实际运行命令、环境、种子与模型

本报告由 `experiments/nlp/run_context.py --render-report` 根据 E2/E3 实际训练、dev 选模与冻结后 test 评估产物生成；所有数字均来自本次实际产物，未伪造或手填结果。

- E2 实际运行命令：`python experiments/nlp/run_context.py --experiment e2 --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e2 --model-dir artifacts/models/nlp/e2 --seed 20261220`；运行时间（ISO 8601）：`2026-12-21T04:33:35+00:00`。
- E3 实际运行命令：`python experiments/nlp/run_context.py --experiment e3 --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e3 --model-dir artifacts/models/nlp/e3 --seed 20261220`；运行时间（ISO 8601）：`2026-12-21T04:51:45+00:00`。
- Python：3.11.18（CPython）；平台：Windows-10-10.0.26300-SP0（AMD64）。
- 关键依赖版本：`huggingface-hub==2.8.0`、`joblib==1.6.0`、`numpy==2.4.6`、`safetensors==0.8.0`、`scikit-learn==1.9.1`、`scipy==1.17.1`、`tokenizers==0.23.3`、`torch==2.11.0+cu128`、`transformers==5.27.1`。
- 训练设备：`cuda`；GPU：NVIDIA GeForce RTX 4060 Laptop GPU；GPU 显存（MB）：8187.5000；CUDA：12.8；cuDNN：91900；NVIDIA 驱动：610.88；AMP(fp16)：是。
- E2 基座模型：`hfl/chinese-macbert-base`（`local_files_only=True`，严格离线）；hidden_size=768，层数=12，注意力头=12，词表=21128，max_position=512；种子 `20261220`。
- E3 基座模型：`hfl/chinese-macbert-base`（`local_files_only=True`，严格离线）；hidden_size=768，层数=12，注意力头=12，词表=21128，max_position=512；种子 `20261220`。
- 模型与训练条件：E2/E3 复用 E1 的同一 MacBERT 共享编码器联合模型定义（[CLS] 线性多标签意图头 + token 线性 BIO 头）、损失、优化器、固定种子、train/dev/test 划分、目标轮、dev 选模与逐标签阈值网格、严格实体/意图/分组/延迟指标口径；E1/E2/E3 仅输入策略不同。推理阶段使用 fp32 权重前向。
- E2 离线环境说明：transformers==5.27.1 默认 use_kernels=True，在 CUDA 首次 model.train() 时会经 kernels 库尝试解析 kernels-community/activation；离线环境首次试跑因此报错，已在 AutoModel.from_pretrained 显式 use_kernels=False 关闭，不改变训练超参数，也不发起网络请求。
- E3 离线环境说明：transformers==5.27.1 默认 use_kernels=True，在 CUDA 首次 model.train() 时会经 kernels 库尝试解析 kernels-community/activation；离线环境首次试跑因此报错，已在 AutoModel.from_pretrained 显式 use_kernels=False 关闭，不改变训练超参数，也不发起网络请求。
- 离线与外部服务纪律：E2/E3 全程离线（`offline=True`），DeepSeek 全程关闭（`deepseek_enabled=False`），未调用任何外部 API 或网络。

## 2. 输入策略、E3 状态摘要与防泄漏设计

### E2（上一轮系统回复与当前句句对）

- 输入构造：`pair(previous_system_reply, current_utterance)`；首轮/无上一轮系统回复：`current_utterance_only`（仅当前句）。
- 历史选择：仅可见模型输入 history 中 role=system 且 turn_id=当前轮-1 的最后一条；未来消息（turn_id>=当前轮）、当前轮系统回复、状态/目标/动作/标签不读取。
- 上下文裁剪与隔离：token_length > max_length 时仅从右端裁剪上下文（保留靠前前缀），当前句完整保留且不截断；当前句自身 token_length > max_length 时标记 overlong 隔离并记录 token_length，不静默截断。首轮/无历史时仅当前句。
- 实体监督范围：仅当前句原文 token 提供意图与 BIO 槽位监督；上下文 token、特殊符号与 padding 的槽位目标为 -100，历史不提供实体监督；实体只从当前句 offsets 回读半开区间。

### E3（精简预测历史状态摘要与当前句句对）

- 输入构造：`pair(predicted_state_summary, current_utterance)`；首轮/无此前预测历史：仅当前句。
- 固定摘要字段（顺序固定）：`DEPARTURE`=出发地、`DESTINATION`=目的地、`DATE`=日期、`TRAIN_TYPE`=车型、`SEAT_TYPE`=坐席；摘要版本 `e3-state-summary-v1`。
- 摘要格式：已知条件：<出发地=...；目的地=...；日期=...；车型=...；坐席=...>。最近预测实体：<出发地=...、... 或 无>。待补充：<缺失固定字段或 无>。已回放轮数：<N>。
- 回放与更新顺序：按 dialogue_id 分组、turn_id 升序回放；本轮先由 state_before 生成摘要预测本轮（意图+实体），再用本轮 predicted_entities 更新已知条件并重算待补充字段与轮数；每个 dialogue_id 重置为空状态。
- 状态更新信号：`predicted_entities(argmax, threshold-independent)`、`turn_count`；待补充字段规则：按固定 STATE_FIELDS 顺序保留 known_conditions 为空（未提及）的字段。状态摘要不读取意图阈值，因此 dev 阈值选择与 E1 同口径且不存在阈值-状态循环依赖。
- 训练摘要来源（可追溯）：训练句对摘要仅用同对话 train 划分此前目标轮的样本真值 entities（teacher forcing）构造；不读取当前轮真值、未来消息、dev/test 标签；每个样本的来源轮次 sample_id 与 state_before 记录在 training_context_sources.jsonl 中可追溯。 产物文件：`training_context_sources.jsonl`。
- dev/test 主结果来源：`predicted_history_summary`；按对话顺序先预测本轮，再用本轮预测实体更新状态；每个对话独立重置。dev/test 主结果不使用历史真值，不混报任何历史真值诊断结果（本次未另做历史真值诊断）。
- 上下文裁剪与隔离：token_length > max_length 时仅从右端裁剪上下文（保留靠前前缀），当前句完整保留且不截断；当前句自身 token_length > max_length 时标记 overlong 隔离并记录 token_length，不静默截断。首轮/无历史时仅当前句。
- 实体监督范围：仅当前句原文 token 提供意图与 BIO 槽位监督；上下文 token、特殊符号与 padding 的槽位目标为 -100，历史不提供实体监督；实体只从当前句 offsets 回读半开区间。

### 泄漏防护与可复现检查

- 输入只通过 `risawoz.labels.build_model_input` 读取当前句与此前可见前缀；E2 只取 `turn_id=当前轮-1` 且 `role=system` 的上一轮系统回复；E3 推理只读此前预测状态，不读原始 history 或真值；未来回复、完整目标（goal）、当前轮标准状态（belief_state）、当前轮系统回复、当前轮真值标签与测试标签均不进入输入。
- 句对中上下文 token、特殊符号与 padding 的槽位目标为 -100，历史不提供实体监督；实体与字符 BIO 只从当前句 offsets 回读，输出区间相对当前句原文。
- 默认离线测试（`python -m pytest experiments/nlp/tests -q`）使用 tiny 模型/可控替身，覆盖：指代与短答回放（E3 预测历史驱动后续摘要）、上下文裁剪、跨对话隔离、首轮仅当前句、修改未来回复/当前标准答案/测试标签不改变输入与回放、E3 训练摘要来源只引用此前目标轮、E2/E3 tiny 端到端产物与确定性复跑。

## 3. 数据版本、固定划分、样本数与上下文裁剪统计

- 处理后数据目录：`data/processed/risawoz`
- `manifest.json` SHA-256：`be9478c605a6c50c017b8a19e723e0b2b84faf0203cadf529bf2daa6a617195d`
- 上游数据：`https://github.com/terryqj0107/RiSAWOZ` @ `1e2d3be2b25a0540519db1664a172d85ddd62b29`，许可 `CC BY-NC 4.0`
- 冻结标签版本：意图 `risawoz-train-intent-v1`（8 类：INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_PRICE、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME、REQUEST_DURATION、GREETING、GENERAL）；BIO `risawoz-train-bio-v1`（11 类：O、B-DEPARTURE、I-DEPARTURE、B-DESTINATION、I-DESTINATION、B-DATE、I-DATE、B-TRAIN_TYPE、I-TRAIN_TYPE、B-SEAT_TYPE、I-SEAT_TYPE）。
| 划分 | 处理样本数 | 训练/评测样本数（隔离后） | 超长隔离数 | 屏蔽意图监督 | 全 O 槽位样本 | 文件 SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| train | 5071 | 5071 | 0 | 3 | 2750 | `864363a868aae3d0919759e40f442d676b11e47191a663bd906b924e2755e15b` |
| dev | 305 | 305 | 0 | 0 | 165 | `ad5f4fd01a9bb53de81b1f10580bbd6e3b385293fccdc02de47783dd9ffbb7a5` |
| test | 379 | 379 | 0 | 0 | 192 | `5ebfedd8aa58fe988818d76b0669e24f23ff973e7c98b3814896b15ebdf27fcc` |

- E2 数据隔离：超长计数 {'dev': 0, 'test': 0, 'train': 0}（策略：token_length > max_length 不截断，标记 overlong 隔离，不送入训练/评测）；对齐异常计数 {'dev': 0, 'test': 0, 'train': 0}，原因 {}（策略：跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录原因，不静默当 O）。
- E3 数据隔离：超长计数 {'dev': 0, 'test': 0, 'train': 0}（策略：token_length > max_length 不截断，标记 overlong 隔离，不送入训练/评测）；对齐异常计数 {'dev': 0, 'test': 0, 'train': 0}，原因 {}（策略：跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录原因，不静默当 O）。

上下文裁剪统计（基于实际参与训练/评测的输入；E3 train 为训练摘要，dev/test 为回放预测输入）：

| 实验 | 划分 | 参与样本数 | 句对样本数 | 仅当前句样本数 | 上下文被裁剪样本数 | 原上下文 token 最大值 | 保留上下文 token 最小值 | 预算最小值 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E2 | train | 5071 | 4324 | 747 | 0 | 56 | 0 | 56 |
| E2 | dev | 305 | 263 | 42 | 0 | 36 | 0 | 77 |
| E2 | test | 379 | 329 | 50 | 0 | 66 | 0 | 75 |
| E3 | train | 5071 | 4068 | 1003 | 17 | 98 | 0 | 56 |
| E3 | dev | 305 | 245 | 60 | 0 | 98 | 0 | 77 |
| E3 | test | 379 | 301 | 78 | 0 | 98 | 0 | 75 |

E3 训练摘要来源追溯（完整见 `training_context_sources.jsonl`）：

| 指标 | 值 |
| --- | --- |
| 训练摘要来源记录数 | 5071 |
| 含摘要的训练样本数（非首个目标轮） | 4068 |
| 仅当前句的训练样本数（首个目标轮） | 1003 |
| 来源类型 | training_teacher_forcing_gold_prior_target_turns |
| 摘要版本 | e3-state-summary-v1 |

数据划分严格隔离：仅 train 参与训练；dev 仅用于每轮评估、选模与逐标签阈值选择；test 仅在模型与阈值冻结并保存模型产物后加载并一次性评估，test 标签不参与训练、选模、阈值或回放摘要构造。

## 4. 配置、训练历史与 dev 选模/阈值

### E2 训练配置与历史

| 配置项 | 值 |
| --- | --- |
| max_length | 128 |
| 精度/AMP | fp16_amp_cuda（实际启用：是） |
| micro_batch_size | 4 |
| gradient_accumulation_steps | 4 |
| effective_batch_size | 16 |
| 优化器 | AdamW（lr=2e-05, weight_decay=0.01, betas=[0.9, 0.999], eps=1e-08） |
| scheduler | {'note': '固定学习率，无 scheduler', 'type': 'none'} |
| epochs | 8 |
| eval_batch_size | 32 |
| device | cuda |
| 损失 | intent + slot（两项分别按有效监督取均值后相加） |
| 阈值网格 | 0.1～0.9（步长 0.05） |

- 失败/调整记录：无；按规格起点直接运行（max_length=128、fp16 AMP、micro_batch_size=4、gradient_accumulation=4、AdamW lr=2e-5、epochs=8），未触发 OOM 或训练超参数调整。

| 轮次 | train total loss | train intent loss | train slot loss | 耗时（秒） | 峰值显存（MB） | 优化步数 | 学习率 | dev 意图宏 F1 | dev 实体严格 micro F1 | dev 集合完全匹配率 | 选中 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 0.3786 | 0.2055 | 0.1731 | 123.93 | 1964.9 | 317 | 2.00e-05 | 0.9221 | 0.9235 | 0.8820 |  |
| 2 | 0.1355 | 0.0818 | 0.0537 | 129.02 | 1965.1 | 317 | 2.00e-05 | 0.9578 | 0.9439 | 0.9115 |  |
| 3 | 0.1011 | 0.0620 | 0.0391 | 124.15 | 1964.0 | 317 | 2.00e-05 | 0.9805 | 0.9689 | 0.9410 |  |
| 4 | 0.0823 | 0.0517 | 0.0306 | 124.83 | 1965.1 | 317 | 2.00e-05 | 0.9792 | 0.9600 | 0.9410 |  |
| 5 | 0.0674 | 0.0412 | 0.0262 | 124.47 | 1965.1 | 317 | 2.00e-05 | 0.9785 | 0.9540 | 0.9377 |  |
| 6 | 0.0534 | 0.0335 | 0.0199 | 123.18 | 1964.9 | 317 | 2.00e-05 | 0.9854 | 0.9609 | 0.9475 |  |
| 7 | 0.0424 | 0.0273 | 0.0151 | 122.93 | 1964.0 | 317 | 2.00e-05 | 0.9858 | 0.9704 | 0.9475 | 是 |
| 8 | 0.0357 | 0.0233 | 0.0124 | 123.19 | 1965.0 | 317 | 2.00e-05 | 0.9796 | 0.9688 | 0.9377 |  |

- E2 训练总耗时：995.69 秒；训练峰值显存最大值：1965.1 MB；最佳轮次：7；选中轮次：7。
- E2 选模主指标：`dev_intent_macro_f1_tuned`；并列依次比较：dev_intent_macro_f1_tuned、dev_entity_strict_micro_f1、dev_intent_exact_match_rate_tuned、smaller_epoch；冻结顺序：`train_fit -> dev_select_best_epoch_and_thresholds -> freeze_model_and_thresholds -> test_evaluate_once`；dev 样本：原始 305，超长隔离 0，参与评估 305；未屏蔽意图样本 305，屏蔽排除 0。
- E2 冻结后 dev 指标（仅作选模记录）：意图宏 F1 0.9858，意图微 F1 0.9836，集合完全匹配率 0.9475，严格实体 micro F1 0.9704，严格实体 macro F1 0.9704。

| 意图标签 | E2 选中阈值 | dev 精确率 | dev 召回率 | dev F1 |
| --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 0.90 | 0.9784 | 0.9645 | 0.9714 |
| REQUEST_TRAIN | 0.40 | 0.9474 | 0.9890 | 0.9677 |
| REQUEST_PRICE | 0.20 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DEPARTURE_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_ARRIVAL_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DURATION | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 0.50 | 1.0000 | 0.9697 | 0.9846 |
| GENERAL | 0.50 | 1.0000 | 0.9286 | 0.9630 |

### E3 训练配置与历史

| 配置项 | 值 |
| --- | --- |
| max_length | 128 |
| 精度/AMP | fp16_amp_cuda（实际启用：是） |
| micro_batch_size | 4 |
| gradient_accumulation_steps | 4 |
| effective_batch_size | 16 |
| 优化器 | AdamW（lr=2e-05, weight_decay=0.01, betas=[0.9, 0.999], eps=1e-08） |
| scheduler | {'note': '固定学习率，无 scheduler', 'type': 'none'} |
| epochs | 8 |
| eval_batch_size | 32 |
| device | cuda |
| 损失 | intent + slot（两项分别按有效监督取均值后相加） |
| 阈值网格 | 0.1～0.9（步长 0.05） |

- 失败/调整记录：无；按规格起点直接运行（max_length=128、fp16 AMP、micro_batch_size=4、gradient_accumulation=4、AdamW lr=2e-5、epochs=8），未触发 OOM 或训练超参数调整。

| 轮次 | train total loss | train intent loss | train slot loss | 耗时（秒） | 峰值显存（MB） | 优化步数 | 学习率 | dev 意图宏 F1 | dev 实体严格 micro F1 | dev 集合完全匹配率 | 选中 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 0.3792 | 0.2201 | 0.1591 | 125.20 | 1993.2 | 317 | 2.00e-05 | 0.9044 | 0.9693 | 0.8557 |  |
| 2 | 0.1266 | 0.0839 | 0.0427 | 125.02 | 1992.6 | 317 | 2.00e-05 | 0.9551 | 0.9738 | 0.9148 |  |
| 3 | 0.0965 | 0.0644 | 0.0321 | 127.70 | 1992.3 | 317 | 2.00e-05 | 0.9822 | 0.9750 | 0.9541 |  |
| 4 | 0.0825 | 0.0540 | 0.0285 | 125.51 | 1993.2 | 317 | 2.00e-05 | 0.9827 | 0.9812 | 0.9574 |  |
| 5 | 0.0683 | 0.0444 | 0.0239 | 124.60 | 1993.2 | 317 | 2.00e-05 | 0.9835 | 0.9890 | 0.9639 | 是 |
| 6 | 0.0587 | 0.0378 | 0.0209 | 127.45 | 1992.2 | 317 | 2.00e-05 | 0.9806 | 0.9766 | 0.9607 |  |
| 7 | 0.0480 | 0.0315 | 0.0165 | 122.33 | 1993.2 | 317 | 2.00e-05 | 0.9835 | 0.9797 | 0.9639 |  |
| 8 | 0.0439 | 0.0280 | 0.0159 | 122.75 | 1992.3 | 317 | 2.00e-05 | 0.9833 | 0.9828 | 0.9639 |  |

- E3 训练总耗时：1000.55 秒；训练峰值显存最大值：1993.2 MB；最佳轮次：5；选中轮次：5。
- E3 选模主指标：`dev_intent_macro_f1_tuned`；并列依次比较：dev_intent_macro_f1_tuned、dev_entity_strict_micro_f1、dev_intent_exact_match_rate_tuned、smaller_epoch；冻结顺序：`train_fit -> dev_select_best_epoch_and_thresholds -> freeze_model_and_thresholds -> test_evaluate_once`；dev 样本：原始 305，超长隔离 0，参与评估 305；未屏蔽意图样本 305，屏蔽排除 0。
- E3 冻结后 dev 指标（仅作选模记录）：意图宏 F1 0.9835，意图微 F1 0.9887，集合完全匹配率 0.9639，严格实体 micro F1 0.9890，严格实体 macro F1 0.9882。

| 意图标签 | E3 选中阈值 | dev 精确率 | dev 召回率 | dev F1 |
| --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 0.60 | 0.9929 | 0.9929 | 0.9929 |
| REQUEST_TRAIN | 0.30 | 0.9474 | 0.9890 | 0.9677 |
| REQUEST_PRICE | 0.75 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DEPARTURE_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_ARRIVAL_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DURATION | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 0.50 | 1.0000 | 0.9697 | 0.9846 |
| GENERAL | 0.80 | 1.0000 | 0.8571 | 0.9231 |

## 5. 测试集主指标（冻结后一次性评估）

五项主指标明确为：① 意图宏平均 F1（8 类）；② 意图集合完全匹配率；③ 严格实体 micro F1（类别与半开区间同时完全一致）；④ 严格实体 macro F1（5 类）；⑤ 单样本推理延迟均值（ms，本机参考）；样本数单列并给出意图评估样本数。

| 实验组 | 意图宏 F1 | 意图集合完全匹配率 | 严格实体 micro F1 | 严格实体 macro F1 | 单样本延迟均值（ms） | 样本数 | 意图评估样本数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E1（既有产物只读对照） | 0.9402 | 0.8575 | 0.9328 | 0.9347 | 27.268 | 379 | 379 |
| E2 | 0.9449 | 0.8364 | 0.9140 | 0.9204 | 27.323 | 379 | 379 |
| E3 | 0.9526 | 0.8839 | 0.9723 | 0.9740 | 26.660 | 379 | 379 |

- E1 行仅从既有产物只读读取作为对照，本次未重跑或修改 E1 结果/报告。

相对 E1 与组间实际差值（正值为提升、负值为退化；不预设上下文增强必然更优）：

| 对照 | 意图宏 F1 差 | 集合完全匹配率差 | 严格实体 micro F1 差 | 严格实体 macro F1 差 | 延迟均值变化 |
| --- | --- | --- | --- | --- | --- |
| E2 - E1 | +0.0047 | -0.0211 | -0.0188 | -0.0143 | 27.323 vs 27.268 ms |
| E3 - E1 | +0.0124 | +0.0264 | +0.0395 | +0.0393 | 26.660 vs 27.268 ms |
| E3 - E2 | +0.0077 | +0.0475 | +0.0583 | +0.0536 | 26.660 vs 27.323 ms |

差值按产物四舍五入展示；若某组指标低于对照即为退化，报告如实保留，不调整样本或改口径。

### E2 详细指标

- 测试样本：原始 379，超长隔离 0，参与评估 379；意图评估样本 379，因 `intent_loss_mask` 排除 0。
- 意图：微平均 F1 0.9346，集合完全匹配 317/379；严格实体：精确率 0.9300，召回率 0.8986，gold 实体 355，预测实体 343，TP=319、FP=24、FN=36；全 O 样本（gold/pred/均全 O）：192/206/181。
- 资源：训练总耗时 995.69 秒，训练峰值显存最大值 1965.1 MB。

| 意图标签 | 支持数 | 预测数 | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 203 | 181 | 0.9613 | 0.8571 | 0.9062 |
| REQUEST_TRAIN | 135 | 128 | 0.9219 | 0.8741 | 0.8973 |
| REQUEST_PRICE | 96 | 89 | 1.0000 | 0.9271 | 0.9622 |
| REQUEST_DEPARTURE_TIME | 78 | 77 | 0.9740 | 0.9615 | 0.9677 |
| REQUEST_ARRIVAL_TIME | 85 | 84 | 0.9643 | 0.9529 | 0.9586 |
| REQUEST_DURATION | 28 | 28 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 38 | 39 | 0.9744 | 1.0000 | 0.9870 |
| GENERAL | 14 | 11 | 1.0000 | 0.7857 | 0.8800 |

| 实体类型 | 支持数 | 预测数 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DATE | 69 | 77 | 69 | 8 | 0 | 0.8961 | 1.0000 | 0.9452 |
| DEPARTURE | 55 | 56 | 54 | 2 | 1 | 0.9643 | 0.9818 | 0.9730 |
| DESTINATION | 60 | 58 | 56 | 2 | 4 | 0.9655 | 0.9333 | 0.9492 |
| SEAT_TYPE | 89 | 85 | 75 | 10 | 14 | 0.8824 | 0.8427 | 0.8621 |
| TRAIN_TYPE | 82 | 67 | 65 | 2 | 17 | 0.9701 | 0.7927 | 0.8725 |

| 延迟指标 | 值 |
| --- | --- |
| 设备 | cuda |
| 是否 GPU | 是 |
| 样本数 | 379 |
| 预热调用数 | 20 |
| 总耗时（ms） | 10355.594 |
| 每样本均值（ms） | 27.323 |
| P50（ms） | 26.777 |
| P95（ms） | 30.944 |
| 最小/最大（ms） | 19.152 / 92.432 |
| 计时器 | time.perf_counter |
| 测量边界 | 单样本推理计时包含上一轮系统回复读取/上下文裁剪、tokenizer 句对分词（含 offset 映射）、模型前向与 BIO 解码（意图逐类 sigmoid 阈值判定与当前句实体回读）；不含模型加载、语料读取、指标计算与产物写出；CUDA 上计时前后同步。 |
| 说明 | 仅本机单进程参考，不同机器与负载下延迟会变化 |

#### E2 三类子集指标

分组规则运行前固定且可复现，仅在冻结预测完成后作为评测元数据计算，不参与训练、选模、阈值或样本筛选；同一样本可属于多个分组。

| 分组 | 固定筛选规则 | 样本数 | 意图评估样本数 | 意图宏 F1 | 集合完全匹配率 | 实体严格 micro F1 | 实体严格 macro F1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| short_answer | 去除空白后字符数 ≤ 6 | 35 | 35 | 0.6875 | 0.9429 | 1.0000 | 0.4000 |
| multi_attribute | 同轮至少 2 个不同火车 Request 属性（仅评估阶段读取 user_actions 分组元数据） | 45 | 45 | 0.5539 | 0.5111 | 0.4211 | 0.1571 |
| reference | 当前句含固定线索：这、那、它、他们、她们、它们、该、此、刚才、刚刚、上面、前面、同样、照旧 | 152 | 152 | 0.9304 | 0.8026 | 0.8241 | 0.8554 |

### E3 详细指标

- 测试样本：原始 379，超长隔离 0，参与评估 379；意图评估样本 379，因 `intent_loss_mask` 排除 0。
- 意图：微平均 F1 0.9581，集合完全匹配 335/379；严格实体：精确率 0.9564，召回率 0.9887，gold 实体 355，预测实体 367，TP=351、FP=16、FN=4；全 O 样本（gold/pred/均全 O）：192/184/181。
- 资源：训练总耗时 1000.55 秒，训练峰值显存最大值 1993.2 MB。

| 意图标签 | 支持数 | 预测数 | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 203 | 204 | 0.9608 | 0.9655 | 0.9631 |
| REQUEST_TRAIN | 135 | 137 | 0.9197 | 0.9333 | 0.9265 |
| REQUEST_PRICE | 96 | 91 | 1.0000 | 0.9479 | 0.9733 |
| REQUEST_DEPARTURE_TIME | 78 | 73 | 1.0000 | 0.9359 | 0.9669 |
| REQUEST_ARRIVAL_TIME | 85 | 80 | 0.9875 | 0.9294 | 0.9576 |
| REQUEST_DURATION | 28 | 28 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 38 | 38 | 1.0000 | 1.0000 | 1.0000 |
| GENERAL | 14 | 10 | 1.0000 | 0.7143 | 0.8333 |

| 实体类型 | 支持数 | 预测数 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DATE | 69 | 75 | 68 | 7 | 1 | 0.9067 | 0.9855 | 0.9444 |
| DEPARTURE | 55 | 56 | 55 | 1 | 0 | 0.9821 | 1.0000 | 0.9910 |
| DESTINATION | 60 | 61 | 60 | 1 | 0 | 0.9836 | 1.0000 | 0.9917 |
| SEAT_TYPE | 89 | 95 | 89 | 6 | 0 | 0.9368 | 1.0000 | 0.9674 |
| TRAIN_TYPE | 82 | 80 | 79 | 1 | 3 | 0.9875 | 0.9634 | 0.9753 |

| 延迟指标 | 值 |
| --- | --- |
| 设备 | cuda |
| 是否 GPU | 是 |
| 样本数 | 379 |
| 预热调用数 | 20 |
| 总耗时（ms） | 10104.092 |
| 每样本均值（ms） | 26.660 |
| P50（ms） | 26.429 |
| P95（ms） | 29.616 |
| 最小/最大（ms） | 23.717 / 32.011 |
| 计时器 | time.perf_counter |
| 测量边界 | 单样本推理计时包含此前预测状态摘要渲染/上下文裁剪、tokenizer 句对分词（含 offset 映射）、模型前向与 BIO 解码（意图逐类 sigmoid 阈值判定与当前句实体回读）及本轮预测后状态更新；不含模型加载、语料读取、指标计算与产物写出；CUDA 上计时前后同步。 |
| 说明 | 仅本机单进程参考，不同机器与负载下延迟会变化 |

#### E3 三类子集指标

分组规则运行前固定且可复现，仅在冻结预测完成后作为评测元数据计算，不参与训练、选模、阈值或样本筛选；同一样本可属于多个分组。

| 分组 | 固定筛选规则 | 样本数 | 意图评估样本数 | 意图宏 F1 | 集合完全匹配率 | 实体严格 micro F1 | 实体严格 macro F1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| short_answer | 去除空白后字符数 ≤ 6 | 35 | 35 | 0.6875 | 0.9429 | 1.0000 | 0.4000 |
| multi_attribute | 同轮至少 2 个不同火车 Request 属性（仅评估阶段读取 user_actions 分组元数据） | 45 | 45 | 0.6520 | 0.6000 | 0.9630 | 0.3818 |
| reference | 当前句含固定线索：这、那、它、他们、她们、它们、该、此、刚才、刚刚、上面、前面、同样、照旧 | 152 | 152 | 0.9437 | 0.8750 | 0.9727 | 0.9798 |

## 6. 误差样例

### E2 错误摘要与失败样例

- 测试样本总数 379；存在任一错误的样本 76（意图错误 62，槽位错误 45）；dev 错误样本 22 条（完整见 `error_cases_dev.jsonl`）。
- 错误类别计数：`intent_extra_label`=21、`intent_missing_label`=47、`intent_set_error`=62、`slot_boundary_error`=2、`slot_missing_entity`=29、`slot_spurious_entity`=18。

| 次数 | gold 意图集合 | 预测意图集合 |
| --- | --- | --- |
| 11 | INFORM_CONSTRAINT、REQUEST_PRICE | REQUEST_PRICE |
| 8 | INFORM_CONSTRAINT | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 6 | INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME |
| 4 | INFORM_CONSTRAINT、REQUEST_PRICE、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | REQUEST_PRICE、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME |
| 3 | INFORM_CONSTRAINT、REQUEST_TRAIN | INFORM_CONSTRAINT |

| 次数 | 错误类型 | gold | predicted |
| --- | --- | --- | --- |
| 12 | slot_missing_entity | TRAIN_TYPE:高铁 | 无 |
| 8 | slot_missing_entity | SEAT_TYPE:二等座 | 无 |
| 5 | slot_missing_entity | TRAIN_TYPE:动车 | 无 |
| 4 | slot_missing_entity | SEAT_TYPE:一等座 | 无 |
| 3 | slot_spurious_entity | 无 | SEAT_TYPE:一等座 |
| 2 | slot_boundary_error | SEAT_TYPE:二等座 | SEAT_TYPE:二等 |

E2 失败样例节选（完整记录见 `error_cases.jsonl`；优先展示句对/预测历史样例）：

- `test:train_flight_weather_goal_1-10:6`：风大一点也不错。那有下周四回回北京的高铁吗？？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['slot_missing_entity']；上下文来源=previous_system_reply，context_text=「下周四的厦门也是晴天，紫外线还是很强，风比较大，东北风4-5级。」，context_used=「下周四的厦门也是晴天，紫外线还是很强，风比较大，东北风4-5级。」，trimmed=否；slot_missing_entity: DESTINATION[15:17]='北京' → 无；slot_missing_entity: TRAIN_TYPE[18:20]='高铁' → 无
- `test:train_flight_weather_goal_1-10:7`：先帮我看看上午的，几点出发，几点到。一等座的票是多少元啊？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN', 'REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']；错误类别 ['intent_set_error', 'intent_missing_label', 'slot_missing_entity']；上下文来源=previous_system_reply，context_text=「有的，请问您要上午的还是下午的呢？」，context_used=「有的，请问您要上午的还是下午的呢？」，trimmed=否；slot_missing_entity: SEAT_TYPE[18:21]='一等座' → 无
- `test:train_flight_weather_goal_1-10:8`：这票价还是贵。二等座呢？便宜多少啊；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_PRICE']，预测 ['REQUEST_PRICE']；错误类别 ['intent_set_error', 'intent_missing_label', 'slot_boundary_error']；上下文来源=previous_system_reply，context_text=「好的。我们给您找到的是高铁G322，厦门北-北京南。出发时间是当天 06:56，到达时间是当天 18:38，一等座的票价是1375.5元。」，context_used=「好的。我们给您找到的是高铁G322，厦门北-北京南。出发时间是当天 06:56，到达时间是当天 18:38，一等座的票价是1375.5元。」，trimmed=否；slot_boundary_error: SEAT_TYPE[7:10]='二等座' → SEAT_TYPE[7:9]='二等'
- `test:train_flight_weather_goal_1-10:9`：再看看下午的吧。上午的出发时间有点早。；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN', 'REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['INFORM_CONSTRAINT', 'REQUEST_DEPARTURE_TIME']；错误类别 ['intent_set_error', 'intent_missing_label']；上下文来源=previous_system_reply，context_text=「帮您查到二等座的票价是824.0元。便宜不少呢。」，context_used=「帮您查到二等座的票价是824.0元。便宜不少呢。」，trimmed=否
- `test:train_flight_weather_goal_1-11:10`：上午的吧。；gold 意图 ['INFORM_CONSTRAINT']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['intent_set_error', 'intent_extra_label']；上下文来源=previous_system_reply，context_text=「有啊，请问你是要上午还是下午呢？」，context_used=「有啊，请问你是要上午还是下午呢？」，trimmed=否

### E3 错误摘要与失败样例

- 测试样本总数 379；存在任一错误的样本 53（意图错误 44，槽位错误 17）；dev 错误样本 14 条（完整见 `error_cases_dev.jsonl`）。
- 错误类别计数：`intent_extra_label`=20、`intent_missing_label`=28、`intent_set_error`=44、`slot_boundary_error`=1、`slot_missing_entity`=3、`slot_spurious_entity`=13。

| 次数 | gold 意图集合 | 预测意图集合 |
| --- | --- | --- |
| 9 | INFORM_CONSTRAINT | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 5 | REQUEST_TRAIN | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 3 | INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 3 | INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME |
| 2 | INFORM_CONSTRAINT、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME | REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME |

| 次数 | 错误类型 | gold | predicted |
| --- | --- | --- | --- |
| 3 | slot_missing_entity | TRAIN_TYPE:高铁 | 无 |
| 2 | slot_spurious_entity | 无 | SEAT_TYPE:一等 |
| 2 | slot_spurious_entity | 无 | SEAT_TYPE:一等座 |
| 1 | slot_boundary_error | DATE:下周六下午 | DATE:下周六下 |
| 1 | slot_spurious_entity | 无 | DATE:下周一上午 |
| 1 | slot_spurious_entity | 无 | DATE:下周三上午 |

E3 失败样例节选（完整记录见 `error_cases.jsonl`；优先展示句对/预测历史样例）：

- `test:train_flight_weather_goal_1-10:7`：先帮我看看上午的，几点出发，几点到。一等座的票是多少元啊？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN', 'REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['INFORM_CONSTRAINT', 'REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']；错误类别 ['intent_set_error', 'intent_missing_label']；上下文来源=predicted_history_summary，context_text=「已知条件：出发地=未提及；目的地=北京；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：目的地=北京、车型=高铁。待补充：出发地、日期、坐席。已回放轮数：1。」，context_used=「已知条件：出发地=未提及；目的地=北京；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：目的地=北京、车型=高铁。待补充：出发地、日期、坐席。已回放轮数：1。」，trimmed=否
- `test:train_flight_weather_goal_1-10:9`：再看看下午的吧。上午的出发时间有点早。；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN', 'REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['INFORM_CONSTRAINT', 'REQUEST_DEPARTURE_TIME']；错误类别 ['intent_set_error', 'intent_missing_label']；上下文来源=predicted_history_summary，context_text=「已知条件：出发地=未提及；目的地=北京；日期=未提及；车型=高铁；坐席=二等座。最近预测实体：坐席=二等座。待补充：出发地、日期。已回放轮数：3。」，context_used=「已知条件：出发地=未提及；目的地=北京；日期=未提及；车型=高铁；坐席=二等座。最近预测实体：坐席=二等座。待补充：出发地、日期。已回放轮数：3。」，trimmed=否
- `test:train_flight_weather_goal_1-11:10`：上午的吧。；gold 意图 ['INFORM_CONSTRAINT']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['intent_set_error', 'intent_extra_label']；上下文来源=predicted_history_summary，context_text=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：车型=高铁。待补充：出发地、目的地、日期、坐席。已回放轮数：1。」，context_used=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：车型=高铁。待补充：出发地、目的地、日期、坐席。已回放轮数：1。」，trimmed=否
- `test:train_flight_weather_goal_1-11:14`：票价和出发时间，到达时间呢？；gold 意图 ['REQUEST_PRICE', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']；错误类别 ['intent_set_error', 'intent_missing_label']；上下文来源=predicted_history_summary，context_text=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=二等座。最近预测实体：坐席=二等座。待补充：出发地、目的地、日期。已回放轮数：5。」，context_used=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=二等座。最近预测实体：坐席=二等座。待补充：出发地、目的地、日期。已回放轮数：5。」，trimmed=否
- `test:train_flight_weather_goal_1-13:11`：那下午的高铁有吗？出发时间到达时间分别多少啊；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']，预测 ['REQUEST_DEPARTURE_TIME', 'REQUEST_ARRIVAL_TIME']；错误类别 ['intent_set_error', 'intent_missing_label']；上下文来源=predicted_history_summary，context_text=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：无。待补充：出发地、目的地、日期、坐席。已回放轮数：2。」，context_used=「已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=高铁；坐席=未提及。最近预测实体：无。待补充：出发地、目的地、日期、坐席。已回放轮数：2。」，trimmed=否

## 7. 失败、限制与未测项

- 训练失败原因：本次 E2/E3 均正常完成 train 训练、dev 选模/阈值冻结与 test 一次性评估，无 OOM、无训练失败、无超参数调整；若后续重跑出现失败，以对应产物与日志为准。
- 上下文增强效果结论：不预设 E2/E3 必然优于 E1；第 5 节给出实际五项指标与相对 E1/组间差值（含退化），退化如实保留；上下文裁剪会截断过长上下文尾部，可能丢失信息。
- E3 训练/推理差异：训练句对摘要使用同对话 train 划分此前目标轮真值实体的 teacher forcing（来源可追溯至 `training_context_sources.jsonl`），dev/test 主结果只使用此前模型预测状态回放；二者存在训练-推理分布差异，未用历史真值诊断混报主结果。
- E3 状态覆盖范围：仅回放划分内目标用户轮（RiSAWOZ 火车领域目标轮）的此前预测实体；非目标用户轮没有监督标签，未纳入 E3 摘要回放；E3 摘要不含意图阈值状态，以避免与 dev 阈值选择循环依赖。
- 未测项：未实现或评估 DeepSeek 协同解析（全程关闭）、对话状态追踪完全匹配率、系统任务成功率、误执行次数、在线铁路接口与人工自建跨业务验收语料；未对跨集文本重叠去重或重划分；未修改已验收前端/交互/截图基准。
- 延迟为本机单进程 fp32 单样本推理测得（E2 含上一轮回复/裁剪+分词+前向+解码；E3 另含摘要渲染+预测后状态更新；不含模型加载/指标计算/写盘；CUDA 计时同步），仅作本机参考，不同机器与负载下会变化。E1 对照行来自既有产物，未在本次重跑。
- E2/E3 未单独提供 `--verify-only` CLI；已保存模型产物的离线加载与回放一致性由默认离线测试覆盖（见 `experiments/nlp/tests/test_e23_experiment.py`），真实运行产物位于被 `.gitignore` 忽略的 `artifacts/` 目录，不提交权重与大产物。

## 8. 产物结构与实验室读取口径

- E2 实验产物目录：`artifacts/experiments/nlp/e2`（默认 `artifacts/experiments/nlp/e2/`，被 `.gitignore` 排除）；产物文件：`config.json, dev_selection.json, training_history.json, metrics.json, dev_metrics.json, predictions_dev.jsonl, predictions_test.jsonl, error_cases.jsonl, error_cases_dev.jsonl, quarantine.jsonl, alignment_issues.json, verification.json, experiment_run.json`。
- E2 模型产物目录：`artifacts/models/nlp/e2`（默认 `artifacts/models/nlp/e2/`，被忽略）；加载函数 `e1.model.load_artifact_model`（`local_files_only=True`，标签版本/顺序校验），E2/E3 共用同一模型定义与加载口径。
- E3 实验产物目录：`artifacts/experiments/nlp/e3`（默认 `artifacts/experiments/nlp/e3/`，被 `.gitignore` 排除）；产物文件：`config.json, dev_selection.json, training_history.json, metrics.json, dev_metrics.json, predictions_dev.jsonl, predictions_test.jsonl, error_cases.jsonl, error_cases_dev.jsonl, quarantine.jsonl, alignment_issues.json, training_context_sources.jsonl, verification.json, experiment_run.json`。
- E3 模型产物目录：`artifacts/models/nlp/e3`（默认 `artifacts/models/nlp/e3/`，被忽略）；加载函数 `e1.model.load_artifact_model`（`local_files_only=True`，标签版本/顺序校验），E2/E3 共用同一模型定义与加载口径。
- `experiment_run.json` 使用统一 schema `railmind-experiment-run-v1`（与 E1/E0 同结构），含 config、metrics、artifact_path、created_at、artifact_files；E2/E3 的逐样本预测在E1 字段外附加上下文来源、context_text/context_used、裁剪标记、token 计数与上下文统计，E3 另附 `state_before`/`state_after`；错误案例同样附带上下文信息；E3 的 `training_context_sources.jsonl` 记录每个训练样本摘要的来源轮次与状态快照。
- Verbatim 复现命令：训练 E2/E3（串行）与报告渲染见 `experiments/nlp/README.md` 的 E2/E3 章节与本报告第 1 节实际运行命令。
