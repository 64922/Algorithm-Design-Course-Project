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
