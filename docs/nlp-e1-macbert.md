# E1 MacBERT 共享编码器意图与槽位联合模型实验报告

本报告由 `experiments/nlp/run_e1.py` 根据本次实际运行产物自动生成；所有数字均来自本次实际训练、dev 选模与冻结后 test 评估，未伪造或手填结果。

## 1. 实际运行命令、环境、种子与模型

- 实际运行命令：`python experiments/nlp/run_e1.py --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e1 --model-dir artifacts/models/nlp/e1 --seed 20261220 --report docs/nlp-e1-macbert.md`
- 运行时间（ISO 8601）：`2026-12-20T11:15:03+00:00`
- Python：3.11.18（CPython）；平台：Windows-10-10.0.26300-SP0（AMD64）
- 关键依赖版本：`huggingface-hub==2.8.0`、`joblib==1.6.0`、`numpy==2.4.6`、`safetensors==0.8.0`、`scikit-learn==1.9.1`、`scipy==1.17.1`、`tokenizers==0.23.3`、`torch==2.11.0+cu128`、`transformers==5.27.1`
- 训练设备：`cuda`；GPU：NVIDIA GeForce RTX 4060 Laptop GPU；GPU 显存（MB）：8187.5000；CUDA：12.8；cuDNN：91900；NVIDIA 驱动：610.88；AMP(fp16)：是
- 固定随机种子：`20261220`（random / numpy / torch / cuda 全部设置；cudnn.deterministic=True、cudnn.benchmark=False；DataLoader 打乱使用独立 seeded torch.Generator 且 num_workers=0）。
- 基座模型：`hfl/chinese-macbert-base`（`local_files_only=True`，严格离线）；类型 `bert`，hidden_size=768，层数=12，注意力头=12，词表=21128，最大位置=512；`add_pooling_layer=False`。
- 模型改动说明：共享编码器使用 MacBERT（`BertModel`/`AutoModel`，`add_pooling_layer=False`）微调；句首第 0 个 token（`[CLS]`）向量接线性多标签头输出 8 类意图 logits，token 隐状态接线性头输出 11 类 BIO logits；训练与推理共用同一模型定义、fast tokenizer（offset 映射）、冻结标签映射与解码代码。未更改 RiSAWOZ 冻结标签/映射版本，不将业务意图当监督标签。
- 输入与离线纪律：仅通过 `risawoz.labels.build_model_input` 读取当前句 `utterance` （可见字段 ['utterance']），不使用历史、当前轮系统回复、未来消息、状态/目标/原始动作或标签；预测路径只接收当前句文本，不读取标签、分组或历史。离线=是，DeepSeek 全程关闭（deepseek_enabled=否）。

## 2. 数据版本、哈希、样本数与过滤隔离

- 处理后数据目录：`data/processed/risawoz`
- `manifest.json` SHA-256：`be9478c605a6c50c017b8a19e723e0b2b84faf0203cadf529bf2daa6a617195d`
- 上游数据：`https://github.com/terryqj0107/RiSAWOZ` @ `1e2d3be2b25a0540519db1664a172d85ddd62b29`，许可 `CC BY-NC 4.0`
- 冻结标签版本：意图 `risawoz-train-intent-v1`（8 类多热：INFORM_CONSTRAINT、REQUEST_TRAIN、REQUEST_PRICE、REQUEST_DEPARTURE_TIME、REQUEST_ARRIVAL_TIME、REQUEST_DURATION、GREETING、GENERAL）；BIO `risawoz-train-bio-v1`（11 类：O、B-DEPARTURE、I-DEPARTURE、B-DESTINATION、I-DESTINATION、B-DATE、I-DATE、B-TRAIN_TYPE、I-TRAIN_TYPE、B-SEAT_TYPE、I-SEAT_TYPE）。
| 划分 | 处理样本数 | 评测/训练输入样本数（隔离后） | 超长隔离数 | 屏蔽意图监督（#7 审计） | 全 O 槽位样本（#7 审计） | 文件 SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| train | 5071 | 5071 | 0 | 3 | 2750 | `864363a868aae3d0919759e40f442d676b11e47191a663bd906b924e2755e15b` |
| dev | 305 | 305 | 0 | 0 | 165 | `ad5f4fd01a9bb53de81b1f10580bbd6e3b385293fccdc02de47783dd9ffbb7a5` |
| test | 379 | 379 | 0 | 0 | 192 | `5ebfedd8aa58fe988818d76b0669e24f23ff973e7c98b3814896b15ebdf27fcc` |

- 超长隔离：`token_length > max_length` 的样本不截断，记录后标记为 overlong 隔离，不送入训练/评测；本次 max_length=128，各划分计数 {'dev': 0, 'test': 0, 'train': 0}。

- 本次运行超长隔离 0 条（`quarantine.jsonl` 为空）。
- 子词对齐异常隔离：跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录（不静默当 O）；各划分计数 {'dev': 0, 'test': 0, 'train': 0}，原因计数 {}。
- 本次运行对齐异常子词 0 条。

数据划分严格隔离：仅 train 参与训练；dev 仅用于每轮评估、选模与逐标签阈值选择；test 仅在最佳模型、阈值冻结并保存产物后加载并一次性评估，test 标签不参与训练、选模或阈值。

## 3. 配置与训练历史（含调整依据）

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

- 超参数/显存调整：无。本次按规格起点直接运行（max_length=128、fp16 AMP、micro_batch_size=4、gradient_accumulation=4、AdamW lr=2e-5、epochs=8），训练正常完成，未触发 OOM 或训练超参数调整。
- 离线环境说明：transformers==5.27.1 默认 use_kernels=True，在 CUDA 首次 model.train() 时会经 kernels 库尝试解析 kernels-community/activation；离线环境首次试跑因此报错，已在 AutoModel.from_pretrained 显式 use_kernels=False 关闭，不改变训练超参数，也不发起网络请求。

| 轮次 | train total loss | train intent loss | train slot loss | 耗时（秒） | 峰值显存（MB） | 优化步数 | 学习率 | dev 意图宏 F1（调阈值） | dev 实体严格 micro F1 | dev 集合完全匹配率 | 选中 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 0.3702 | 0.1956 | 0.1746 | 124.04 | 1964.6 | 317 | 2.00e-05 | 0.9164 | 0.9323 | 0.8689 |  |
| 2 | 0.1403 | 0.0834 | 0.0568 | 123.42 | 1964.0 | 317 | 2.00e-05 | 0.9766 | 0.9530 | 0.9246 |  |
| 3 | 0.1126 | 0.0658 | 0.0469 | 121.73 | 1964.0 | 317 | 2.00e-05 | 0.9796 | 0.9611 | 0.9344 |  |
| 4 | 0.0981 | 0.0577 | 0.0404 | 118.25 | 1964.0 | 317 | 2.00e-05 | 0.9803 | 0.9615 | 0.9410 |  |
| 5 | 0.0804 | 0.0466 | 0.0338 | 124.88 | 1964.0 | 317 | 2.00e-05 | 0.9776 | 0.9610 | 0.9311 |  |
| 6 | 0.0700 | 0.0407 | 0.0293 | 125.25 | 1964.0 | 317 | 2.00e-05 | 0.9825 | 0.9615 | 0.9410 |  |
| 7 | 0.0628 | 0.0362 | 0.0266 | 123.61 | 1964.0 | 317 | 2.00e-05 | 0.9842 | 0.9600 | 0.9377 | 是 |
| 8 | 0.0560 | 0.0317 | 0.0243 | 126.09 | 1964.0 | 317 | 2.00e-05 | 0.9812 | 0.9576 | 0.9311 |  |

- 训练总耗时：987.27 秒；训练峰值显存最大值：1964.6 MB；最佳轮次：7。推理阶段使用 fp32 权重前向，保证加载复现一致。

## 4. dev 选模与阈值表

- 选模主指标：`dev_intent_macro_f1_tuned`；并列依次比较：dev_intent_macro_f1_tuned、dev_entity_strict_micro_f1、dev_intent_exact_match_rate_tuned、smaller_epoch（目标：maximize (dev_intent_macro_f1_tuned, dev_entity_strict_micro_f1, dev_intent_exact_match_rate_tuned, -epoch)）。
- 阈值选择：对每个标签在 dev 上遍历固定网格 0.1～0.9（步长 0.05），最大化该标签 F1；并列依次按更高 F1、更接近 0.5、再较低阈值（与 E0 口径一致）。
- 冻结顺序：`train_fit -> dev_select_best_epoch_and_thresholds -> freeze_model_and_thresholds -> test_evaluate_once`；屏蔽口径：intent_loss_mask=true 的样本不参与意图损失、意图阈值选择与意图指标；槽位监督与槽位评估保留；test 使用纪律：test 仅在模型与阈值冻结后加载并一次性评估，不参与训练、选模或阈值。
- dev 样本：原始 305，超长隔离 0，参与评估 305；未屏蔽意图样本 305，因 `intent_loss_mask` 排除 0。
- 选中轮次：第 7 轮（试验索引 6）；阈值由最佳 checkpoint 的 dev 概率重新搜索并冻结。

| 意图标签 | 选中阈值 | dev 精确率 | dev 召回率 | dev F1 |
| --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 0.65 | 0.9448 | 0.9716 | 0.9580 |
| REQUEST_TRAIN | 0.65 | 0.9474 | 0.9890 | 0.9677 |
| REQUEST_PRICE | 0.85 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DEPARTURE_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_ARRIVAL_TIME | 0.50 | 1.0000 | 1.0000 | 1.0000 |
| REQUEST_DURATION | 0.20 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 0.50 | 1.0000 | 0.9697 | 0.9846 |
| GENERAL | 0.25 | 1.0000 | 0.9286 | 0.9630 |

- 冻结后 dev 指标（仅作选模记录）：意图宏 F1 0.9842，意图微 F1 0.9796，集合完全匹配率 0.9377，严格实体 micro F1 0.9600，严格实体 macro F1 0.9603。

## 5. 测试集主指标（冻结后一次性评估）

- 测试样本：原始 379，超长隔离 0，参与评估 379；意图评估样本 379，因 `intent_loss_mask` 排除 0。
- 意图宏平均 F1（8 类）：**0.9402**；意图微平均 F1：0.9456；意图集合完全匹配率：**0.8575**（325/379）。
- 严格实体 F1（类别与半开区间同时完全一致）：micro F1 **0.9328**（精确率 0.8920，召回率 0.9775）；5 类 macro F1 0.9347；gold 实体数 355，预测实体数 389，TP=347、FP=42、FN=8；全 O 样本（gold/pred/均全 O）：192/174/170。

| 意图标签 | 支持数 | 预测数 | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- |
| INFORM_CONSTRAINT | 203 | 202 | 0.9406 | 0.9360 | 0.9383 |
| REQUEST_TRAIN | 135 | 134 | 0.9254 | 0.9185 | 0.9219 |
| REQUEST_PRICE | 96 | 89 | 1.0000 | 0.9271 | 0.9622 |
| REQUEST_DEPARTURE_TIME | 78 | 76 | 0.9737 | 0.9487 | 0.9610 |
| REQUEST_ARRIVAL_TIME | 85 | 83 | 0.9639 | 0.9412 | 0.9524 |
| REQUEST_DURATION | 28 | 28 | 1.0000 | 1.0000 | 1.0000 |
| GREETING | 38 | 38 | 1.0000 | 1.0000 | 1.0000 |
| GENERAL | 14 | 14 | 0.7857 | 0.7857 | 0.7857 |

| 实体类型 | 支持数 | 预测数 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DATE | 69 | 79 | 69 | 10 | 0 | 0.8734 | 1.0000 | 0.9324 |
| DEPARTURE | 55 | 60 | 54 | 6 | 1 | 0.9000 | 0.9818 | 0.9391 |
| DESTINATION | 60 | 64 | 59 | 5 | 1 | 0.9219 | 0.9833 | 0.9516 |
| SEAT_TYPE | 89 | 98 | 85 | 13 | 4 | 0.8673 | 0.9551 | 0.9091 |
| TRAIN_TYPE | 82 | 88 | 80 | 8 | 2 | 0.9091 | 0.9756 | 0.9412 |

| 延迟指标 | 值 |
| --- | --- |
| 设备 | cuda |
| 是否 GPU | 是 |
| 样本数 | 379 |
| 预热调用数 | 20 |
| 总耗时（ms） | 10334.638 |
| 每样本均值（ms） | 27.268 |
| P50（ms） | 27.104 |
| P95（ms） | 30.410 |
| 最小/最大（ms） | 21.135 / 34.204 |
| 计时器 | time.perf_counter |
| 测量边界 | 单样本推理计时包含 tokenizer 分词（含 offset 映射）、模型前向与 BIO 解码（意图逐类 sigmoid 阈值判定与槽位实体回读）；不含模型加载、语料读取、指标计算与产物写出；CUDA 上计时前后同步。 |
| 说明 | 仅本机单进程参考，不同机器与负载下延迟会变化 |

### 分组指标

分组规则运行前固定且可复现，仅在冻结预测完成后作为评测元数据计算，不参与训练、选模、阈值或样本筛选；同一样本可属于多个分组。

| 分组 | 固定筛选规则 | 样本数 | 意图评估样本数 | 意图宏 F1 | 集合完全匹配率 | 实体严格 micro F1 | 实体严格 macro F1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| short_answer | 去除空白后字符数 ≤ 6 | 35 | 35 | 0.7033 | 0.9429 | 0.9091 | 0.3778 |
| multi_attribute | 同轮至少 2 个不同火车 Request 属性（仅评估阶段读取 user_actions 分组元数据） | 45 | 45 | 0.6470 | 0.6444 | 0.9286 | 0.3667 |
| reference | 当前句含固定线索：这、那、它、他们、她们、它们、该、此、刚才、刚刚、上面、前面、同样、照旧 | 152 | 152 | 0.9182 | 0.8487 | 0.9386 | 0.9528 |

## 6. 错误案例摘要与典型失败样例

- 测试样本总数 379；存在任一错误的样本 71（意图错误 54，槽位错误 36）。
- 错误类别计数：`intent_extra_label`=28、`intent_missing_label`=32、`intent_set_error`=54、`slot_boundary_error`=3、`slot_missing_entity`=5、`slot_spurious_entity`=29。
- dev 错误样本 28 条（完整见 `error_cases_dev.jsonl`）。

典型意图集合混淆（gold → predicted，按出现次数）：

| 次数 | gold 意图集合 | 预测意图集合 |
| --- | --- | --- |
| 8 | INFORM_CONSTRAINT | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 5 | INFORM_CONSTRAINT、REQUEST_PRICE | REQUEST_PRICE |
| 5 | REQUEST_PRICE | INFORM_CONSTRAINT、REQUEST_PRICE |
| 4 | REQUEST_TRAIN | INFORM_CONSTRAINT、REQUEST_TRAIN |
| 3 | INFORM_CONSTRAINT、REQUEST_PRICE | INFORM_CONSTRAINT |

典型槽位错配（类别/边界/漏提/多提，按出现次数）：

| 次数 | 错误类型 | gold | predicted |
| --- | --- | --- | --- |
| 4 | slot_spurious_entity | 无 | SEAT_TYPE:一等座 |
| 4 | slot_spurious_entity | 无 | TRAIN_TYPE:动车 |
| 3 | slot_spurious_entity | 无 | DEPARTURE:杭州 |
| 3 | slot_spurious_entity | 无 | TRAIN_TYPE:高铁 |
| 2 | slot_missing_entity | TRAIN_TYPE:高铁 | 无 |
| 2 | slot_spurious_entity | 无 | DATE:下 |
| 2 | slot_spurious_entity | 无 | DEPARTURE:成都 |
| 2 | slot_spurious_entity | 无 | DESTINATION:上海 |

失败样例节选（完整记录见产物 `error_cases.jsonl`）：

- `test:train_goal_3-16_v2###3228:3`：那一等座的票价呢？；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_PRICE']，预测 ['REQUEST_PRICE']；错误类别 ['intent_set_error', 'intent_missing_label', 'slot_missing_entity']；slot_missing_entity: SEAT_TYPE[1:4]='一等座' → 无
- `test:train_goal_1-33###837:5`：那我想买的二等座票价多少？；gold 意图 ['REQUEST_PRICE']，预测 ['INFORM_CONSTRAINT', 'REQUEST_PRICE']；错误类别 ['intent_set_error', 'intent_extra_label', 'slot_spurious_entity']；slot_spurious_entity: 无 → SEAT_TYPE[5:8]='二等座'
- `test:train_goal_2-53###784:2`：高铁二等座吧，经济又实惠。；gold 意图 ['INFORM_CONSTRAINT', 'REQUEST_PRICE']，预测 ['INFORM_CONSTRAINT', 'REQUEST_TRAIN']；错误类别 ['intent_set_error', 'intent_missing_label', 'intent_extra_label']

## 7. 对齐/超长隔离与加载复现验证

- 超长隔离计数：{'dev': 0, 'test': 0, 'train': 0}；策略：token_length > max_length 不截断，标记 overlong 隔离，不送入训练/评测。
- 子词对齐异常计数：{'dev': 0, 'test': 0, 'train': 0}；原因计数：{}；策略：跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录原因，不静默当 O。

### 加载复现验证结果

- 验证命令：`python experiments/nlp/run_e1.py --verify-only --processed-dir data/processed/risawoz --output-dir artifacts/experiments/nlp/e1 --model-dir artifacts/models/nlp/e1 --report docs/nlp-e1-macbert.md`；验证时间：`2026-12-20T11:33:47+00:00`。
- 加载/推理设备：`cuda`；GPU：NVIDIA GeForce RTX 4060 Laptop GPU；torch=2.11.0+cu128。
- 恢复阈值：{'GENERAL': 0.25, 'GREETING': 0.5, 'INFORM_CONSTRAINT': 0.65, 'REQUEST_ARRIVAL_TIME': 0.5, 'REQUEST_DEPARTURE_TIME': 0.5, 'REQUEST_DURATION': 0.2, 'REQUEST_PRICE': 0.85, 'REQUEST_TRAIN': 0.65}；与配置选中阈值一致：是；标签映射校验通过：是。
- 结论：复现一致（预测标签/实体/阈值/指标/隔离一致，概率在记录容差内）（fully_reproduced=是；all_predictions_match=是；all_metrics_match=是；all_quarantine_match=是；最大概率绝对差=1.1622905731201172e-06；概率按容差 1e-05 比较；概率逐位完全相等=否；最大指标绝对差=0.0）。

| 划分 | 原始样本 | 评测样本 | 隔离样本 | 已保存预测数 | 复现预测数 | 预测一致 | 指标一致 | 隔离一致 | 最大概率差 | 最大指标差 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dev | 305 | 305 | 0 | 305 | 305 | 是 | 是 | 是 | 8.940696716308594e-07 | 0.0 |
| test | 379 | 379 | 0 | 379 | 379 | 是 | 是 | 是 | 1.1622905731201172e-06 | 0.0 |

## 8. 产物结构与实验室读取口径

- 实验产物目录（相对仓库根）：`artifacts/experiments/nlp/e1`（默认 `artifacts/experiments/nlp/e1/`，被 `.gitignore` 排除，不提交大文件）。
- 产物文件：`config.json, dev_selection.json, training_history.json, metrics.json, dev_metrics.json, predictions_dev.jsonl, predictions_test.jsonl, error_cases.jsonl, error_cases_dev.jsonl, quarantine.jsonl, alignment_issues.json, verification.json, experiment_run.json`。
- `experiment_run.json` 使用统一 schema `railmind-experiment-run-v1` （experiment_id=`nlp-e1`，experiment_group=`nlp`），与 `docs/database.md` 的 `experiment_runs` 对齐，含 config、metrics、artifact_path、created_at、artifact_files 等字段；可由 `experiments/experiment_artifacts.py` 读取校验。
- 可加载最佳产物目录：`artifacts/models/nlp/e1`（默认 `artifacts/models/nlp/e1/`，被忽略不提交）；包含 `config.json`、`model.safetensors`、`heads.safetensors`、tokenizer 文件（`vocab.txt`、`tokenizer.json` 等）、`labels.json`、`thresholds.json`、`metadata.json`。加载函数 `e1.model.load_artifact_model` 使用 `local_files_only=True`，禁止加载时联网，并校验冻结标签版本/顺序一致。
- 逐样本预测含 gold/predicted 意图、8 类概率与阈值、gold/predicted 实体半开区间、冻结 11 类 char BIO、分组与 `intent_loss_mask`；错误案例含错误类别与逐条错配详情；`quarantine.jsonl` 记录超长隔离，`alignment_issues.json` 记录子词对齐异常。

## 9. 失败、限制与未测项

- 本交付仅实现 E1 当前句 MacBERT 共享编码器联合模型；不实现上下文增强的 E2/E3，不实现 DeepSeek 协同解析（全程关闭，未调用外部 API）、对话状态追踪、对话状态完全匹配率、系统任务成功率或误执行次数。这些项目未测，不以 E1 结果替代或推断其性能。
- 指标仅来自官方 RiSAWOZ 火车领域固定划分的本次实际运行；未做跨集去重，官方划分跨集文本重叠现实保留并在 `docs/risawoz-data-audit.md` 披露。
- 延迟为本机单进程单样本 fp32 推理测得（含 tokenizer+模型前向+解码，不含加载/指标/写盘；CUDA 同步），仅作本机参考，不同机器与负载下数值会变化，不作为跨机性能结论。
- 超长句不静默截断，而是隔离并计数；对齐异常子词目标标 -100 并记录原因；冻结标签版本与顺序不可更改。GPU 混合精度训练结果仅来自本机环境（详见第 1 节），CPU 仅作可运行回退能力，不将 CPU 结果冒充 GPU 结果。
- 原始/处理后数据、模型权重、逐样本预测与报告之外的实验产物均保存在本地被忽略目录；干净环境需先按 `docs/risawoz-data-audit.md` 获取并准备数据，再按本报告第 1 节命令重跑。
