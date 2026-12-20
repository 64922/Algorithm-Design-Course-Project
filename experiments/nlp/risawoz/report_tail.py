"""Tail sections (5-8) of the Chinese audit report."""

from __future__ import annotations

from typing import Any

from .labels import SPLIT_ORDER
from .report_tables import (
    duplicate_table,
    overlap_table,
    quarantine_table,
    table,
)


def append_report_tail(manifest: dict[str, Any], lines: list[str]) -> None:
    lines.append("## 5. 划分内重复与跨集重叠")
    lines.append("")
    lines.append(
        "重复与跨集重叠仅统计目标用户轮文本（清洗前为全部目标轮，清洗后为通过隔离的样本）；"
        "原文精确按完整字符串，去空白小写为比较口径。按要求只报告、不擅自重划分，也不因重复删除样本。"
    )
    lines.append("")
    lines.append(duplicate_table(manifest))
    lines.append("")
    lines.append("跨划分文本重叠：")
    lines.append("")
    lines.append(overlap_table(manifest))
    lines.append("")
    normalized_before = manifest["cross_split_overlap"]["before_cleaning"]["normalized"]
    overlap_samples = (
        normalized_before["train__test"]["examples"] if "train__test" in normalized_before else []
    )
    if overlap_samples:
        lines.append(
            "train↔test 归一化共享文本样例："
            + "；".join(f"“{text}”" for text in overlap_samples[:5])
        )
        lines.append("")

    lines.append("## 6. 隔离、清洗统计与输出")
    lines.append("")
    cleaning = manifest["cleaning"]
    lines.append(
        f"目标轮合计 {cleaning['total_target_turns']}，"
        f"通过隔离进入处理集 {cleaning['total_processed']}，"
        f"隔离 {cleaning['total_quarantined']}。隔离原因按轮计数："
        + (
            "、".join(f"`{k}`={v}" for k, v in cleaning["quarantine_by_reason"].items())
            if cleaning["quarantine_by_reason"]
            else "无"
        )
        + "。"
    )
    lines.append("")
    lines.append(quarantine_table(manifest))
    lines.append("")
    quarantine_examples = []
    for split in SPLIT_ORDER:
        quarantine_examples.extend(manifest["splits"][split]["quarantine_examples"])
    if quarantine_examples:
        lines.append("隔离样例（完整记录见 `data/processed/risawoz/quarantine.jsonl`）：")
        lines.append("")
        lines.append(
            table(
                ["划分", "对话", "轮次", "原文", "原因", "说明"],
                [
                    [
                        item["split"],
                        item["dialogue_id"],
                        item["turn_id"],
                        item["utterance"],
                        "、".join(item["reasons"]),
                        item.get("detail") or "",
                    ]
                    for item in quarantine_examples[:10]
                ],
            )
        )
        lines.append("")
    lines.append(
        "输出采用确定性顺序（官方划分与源对话/轮次顺序）和固定种子 "
        f"`{manifest['seed']}`；处理数据与清单位于 `data/processed/risawoz/`"
        "（已被 `.gitignore` 排除，"
        "不提交仓库）。每条样本保留 `dialogue_id`、`turn_id`、`history_ref`、"
        "来源 `user_actions` 与 "
        "NLU `nlu_actions` 原始动作数组副本、冻结标签、"
        "原始动作侧未知/非火车动作清单与对齐索引。"
    )
    lines.append("")

    lines.append("## 7. 模型输入构造与泄漏不变性")
    lines.append("")
    lines.append(
        "样本只向模型暴露 `build_model_input(record)` 返回的当前用户原句 `utterance` 与此前可见消息"
        "列表 `history`（仅 `turn_id < 当前轮` 的用户句和上一轮及更早系统回复）；"
        "`history_ref` 记录同一"
        "引用。当前轮系统回复、未来消息、`belief_state`、目标描述、"
        "原始动作与任何标签均不进入模型输入。"
        "E2/E3 所需历史仅从该前缀读取，预测轮先于状态更新。"
    )
    lines.append("")
    lines.append(
        "自动化用例 `experiments/nlp/tests/test_invariance.py` 验证："
        "修改未来用户/系统回复、修改当前轮"
        "标准状态与当前系统回复、修改当前轮动作标签或直接改动记录标签，"
        "按同一对齐流程重建后该轮模型输入逐字段不变；"
        "并验证历史只含此前可见消息。标签索引冻结、BIO 原文回读、非法边界隔离、"
        "掩码与全 O、跨集重叠及确定性复跑见 `experiments/nlp/tests/`。"
    )
    lines.append("")

    lines.append("## 8. 限制与未测项")
    lines.append("")
    lines.extend(
        [
            (
                "- 本交付仅覆盖数据准备、质量审计与自动化处理测试，未训练或评估任何意图/槽位模型，"
                "因此不报告 F1、延迟或阈值；标签支持度不代表模型性能。"
            ),
            (
                "- 沿用官方原始划分，未按跨集重叠清洗或重划分；重复与跨集重叠数量已如实披露，"
                "后续训练/评估如需去重应另立实验配置并保持测试集不变。"
            ),
            (
                "- 原始 source-data 动作包含部分继承或隐式槽位，而 NLU BIO 只标注当前句显式片段；"
                "二者并非一一对应（数量见第 3 节交叉核对表）。本研究以原始动作为意图语义依据、"
                "NLU BIO 为显式实体边界，不对隐式动作补标，"
                "也不把缺失的显式片段当作 O 篡改其余标签。"
            ),
            (
                "- 仅识别五种冻结实体类型；原始标注中的其他属性标签（如出发时间、舱位档次）"
                "按不支持的监督隔离，未知动作单列，未扩展监督标签。"
            ),
            (
                "- 历史消息保存源对话此前可见的全部轮次，后续 E2/E3 可按实验配置截取；"
                "本报告不构成上下文窗口参数或模型输入长度结论。"
            ),
            (
                "- 原始档案与处理结果依赖官方下载与本地 `data/raw/`、"
                "`data/processed/`（均不入库）；"
                "干净环境需先按第 1 节命令重新获取官方档案，许可证为非商业 CC BY-NC 4.0。"
            ),
            (
                "- 本报告未覆盖 RiSAWOZ 其他任务包（DST、指代消解、生成等），未对在线铁路接口或"
                "人工自建验收语料做评估。"
            ),
        ]
    )
    lines.append("")
