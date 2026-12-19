# Q25 中文铁路对话数据调研

已确认[方案 A](adr/0004-risawoz-train-domain.md)。以 RiSAWOZ 火车领域为唯一训练语料来源，保留原划分，不自建训练集。未训练模型，未将原始数据写入仓库。

## 核查依据

- [作者仓库](https://github.com/terryqj0107/RiSAWOZ#data-license)的数据专用说明为 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。按非商业课程用途使用，注明作者、论文、来源、许可和处理改动。仓库代码许可及第三方镜像标签不替代数据许可。
- [论文表 2 和表 3](https://aclanthology.org/2020.emnlp-main.67.pdf)区分数据库实体与对话槽位。火车领域可提供出发地、目的地、日期、车型、坐席，可询问车次、时长、发车时间、到达时间、票价。
- 从[作者数据目录](https://github.com/terryqj0107/RiSAWOZ/tree/master/RiSAWOZ-data)只读获取 source-data.zip 和 task1-data-NLU.zip，在内存中解析。另有 DST、指代消解等任务包，未对其计数。

## 实测统计与复核口径

| source-data 文件 | 含火车的对话 | 火车用户轮 | 不重复的原文 | 多属性请求轮 | 非首轮 |
| --- | ---: | ---: | ---: | ---: | ---: |
| all_train10000.json | 1000 | 5073 | 4144 | 361 | 4325 |
| all_dev600.json | 60 | 305 | 292 | 15 | 263 |
| all_test600_new.json | 78 | 379 | 349 | 45 | 329 |

对话按 domains 包含火车计。用户轮按 user_actions 中至少一项领域为火车计，不含系统发言。多属性指同轮至少两个不同的火车 Request 槽位。非首轮按 turn_id 大于零计，不代表一定依赖上下文。不重复原文在各划分内按完整字符串计。

按对话顺序将原始用户轮与 NLU 包 train_data.json、val_data.json、test_data.json_all 的偶数索引项配对，从零开始。忽略空白及大小写后，火车用户轮文本分别匹配 5070、305、379 条。训练中有 3 条需要隔离核查。原始动作数组与 NLU 包动作数组逐项严格相等的训练轮为 3105，未判定其余差异的成因，不能当成标注错误率。正式处理需按文本、角色、动作语义和实体边界复核，保留对话 ID，记录剔除数量。没有显式实体的提问仍可用于意图学习。

## 适用边界

使用原始用户动作作为语义依据、NLU 包提供 BIO 边界。输入只取当前话语及此前可见历史，禁用当前轮标准状态、目标描述和后续客服回复。原标注能验证多属性查询，不能证明模型掌握跨任务组合。训练轮中未发现退票、改签、往返的字面命中，也没有专门的对应动作标签。日期标注可包含时段，按人按段的交易语义没有现成监督。

由 DeepSeek 辅助解析、对话状态与业务规则覆盖缺口，使用已有验收用例单独验证，不将其算入公开测试集成绩。

## 其他候选

- [MultiWOZ 中文翻译版](https://github.com/ConvLab/ConvLab-3/blob/master/data/multiwoz_zh/README.md)有铁路场景，但训练文本为英译中，人工校正仅覆盖部分验证对话，暂不混合。
- [CrossWOZ](https://github.com/thu-coai/CrossWOZ)含地铁与出租车，不含城际铁路票务。[MASSIVE](https://huggingface.co/datasets/AmazonScience/massive)有中文意图和槽位，不提供本任务的连续铁路对话。[CRSA](https://github.com/GrsXsA/CRSA)针对机票预订。
