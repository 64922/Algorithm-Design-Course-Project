"""E2/E3 报告分段：第4节（配置、训练历史与 dev 选模/阈值）"""

from __future__ import annotations

from typing import Any

from e0.report_helpers import fmt_value, md_table
from risawoz.labels import INTENT_LABELS


def _render_training(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    lines.append("## 4. 配置、训练历史与 dev 选模/阈值")
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        ctx = contexts[key]
        config = ctx["config"]
        history = ctx["training_history"]
        selection = ctx["dev_selection"]
        dev_metrics = ctx["dev_metrics"]
        training_cfg = config.get("training", {})
        optimizer = training_cfg.get("optimizer", {})
        lines.append(f"### {label} 训练配置与历史")
        lines.append("")
        lines.append(
            md_table(
                ["配置项", "值"],
                [
                    ["max_length", training_cfg.get("max_length")],
                    [
                        "精度/AMP",
                        f"{training_cfg.get('precision')}（实际启用：{fmt_value(history.get('amp_used'))}）",
                    ],
                    ["micro_batch_size", training_cfg.get("micro_batch_size")],
                    [
                        "gradient_accumulation_steps",
                        training_cfg.get("gradient_accumulation_steps"),
                    ],
                    ["effective_batch_size", training_cfg.get("effective_batch_size")],
                    [
                        "优化器",
                        f"{optimizer.get('type')}（lr={optimizer.get('lr')}, "
                        f"weight_decay={optimizer.get('weight_decay')}, "
                        f"betas={optimizer.get('betas')}, eps={optimizer.get('eps')}）",
                    ],
                    ["scheduler", str(training_cfg.get("scheduler"))],
                    ["epochs", training_cfg.get("epochs")],
                    ["eval_batch_size", training_cfg.get("eval_batch_size")],
                    ["device", history.get("device")],
                    ["损失", training_cfg.get("loss", {}).get("combination")],
                    ["阈值网格", f"{config['selection']['threshold_grid'][0]}～"
                     f"{config['selection']['threshold_grid'][-1]}（步长 0.05）"],
                ],
            )
        )
        lines.append("")
        adjustments = config.get("adjustments") or []
        if adjustments:
            lines.append("- 试跑/调整记录：" + "；".join(str(item) for item in adjustments))
        else:
            lines.append(
                "- 失败/调整记录：无；按规格起点直接运行（max_length=128、fp16 AMP、"
                "micro_batch_size=4、gradient_accumulation=4、AdamW lr=2e-5、epochs=8），"
                "未触发 OOM 或训练超参数调整。"
            )
        lines.append("")
        epoch_rows = []
        for entry in history.get("entries", []):
            dev = entry.get("dev_metrics_tuned", {})
            epoch_rows.append(
                [
                    entry.get("epoch"),
                    fmt_value(entry.get("train_loss_total"), 4),
                    fmt_value(entry.get("train_loss_intent"), 4),
                    fmt_value(entry.get("train_loss_slot"), 4),
                    fmt_value(entry.get("train_seconds"), 2),
                    fmt_value(entry.get("peak_gpu_memory_mb"), 1),
                    entry.get("optimizer_steps"),
                    f"{float(entry.get('learning_rate', 0.0)):.2e}",
                    fmt_value(dev.get("intent_macro_f1")),
                    fmt_value(dev.get("entity_strict_micro_f1")),
                    fmt_value(dev.get("intent_exact_match_rate")),
                    "是" if entry.get("selected") else "",
                ]
            )
        lines.append(
            md_table(
                [
                    "轮次",
                    "train total loss",
                    "train intent loss",
                    "train slot loss",
                    "耗时（秒）",
                    "峰值显存（MB）",
                    "优化步数",
                    "学习率",
                    "dev 意图宏 F1",
                    "dev 实体严格 micro F1",
                    "dev 集合完全匹配率",
                    "选中",
                ],
                epoch_rows,
            )
        )
        lines.append("")
        lines.append(
            f"- {label} 训练总耗时：{fmt_value(history.get('total_train_seconds'), 2)} 秒；"
            f"训练峰值显存最大值：{fmt_value(history.get('peak_gpu_memory_mb_max'), 1)} MB；"
            f"最佳轮次：{history.get('best_epoch')}；选中轮次：{selection.get('selected_epoch')}。"
        )
        lines.append(
            f"- {label} 选模主指标：`{selection.get('primary_metric')}`；并列依次比较："
            + "、".join(selection.get("tie_break", []))
            + f"；冻结顺序：`{selection.get('freeze_order')}`；dev 样本：原始 "
            f"{selection.get('dev_source_sample_count')}，超长隔离 "
            f"{selection.get('dev_quarantined_overlong_count')}，参与评估 "
            f"{selection.get('dev_evaluated_sample_count')}；未屏蔽意图样本 "
            f"{selection.get('dev_unmasked_sample_count')}，屏蔽排除 "
            f"{selection.get('dev_masked_excluded_count')}。"
        )
        lines.append(
            f"- {label} 冻结后 dev 指标（仅作选模记录）：意图宏 F1 "
            f"{fmt_value(dev_metrics.get('intent_macro_f1'))}，意图微 F1 "
            f"{fmt_value(dev_metrics.get('intent_micro_f1'))}，集合完全匹配率 "
            f"{fmt_value(dev_metrics.get('intent_exact_match_rate'))}，严格实体 micro F1 "
            f"{fmt_value(dev_metrics.get('entity_strict_micro_f1'))}，严格实体 macro F1 "
            f"{fmt_value(dev_metrics.get('entity_strict_macro_f1'))}。"
        )
        lines.append("")
        threshold_rows = []
        for intent_label in INTENT_LABELS:
            info = selection.get("final_threshold_selection", {}).get(intent_label, {})
            threshold_rows.append(
                [
                    intent_label,
                    fmt_value(info.get("threshold"), 2),
                    fmt_value(info.get("precision")),
                    fmt_value(info.get("recall")),
                    fmt_value(info.get("f1")),
                ]
            )
        lines.append(
            md_table(
                ["意图标签", f"{label} 选中阈值", "dev 精确率", "dev 召回率", "dev F1"],
                threshold_rows,
            )
        )
        lines.append("")
