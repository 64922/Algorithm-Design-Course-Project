"""Report sections: environment, data, training history, and dev selection."""

from __future__ import annotations

from typing import Any

from e0.report_helpers import fmt_value, md_table
from risawoz.labels import BIO_LABELS, INTENT_LABELS


def _render_environment(lines: list[str], config: dict[str, Any]) -> None:
    env = config.get("environment", {})
    execution = config.get("execution", {})
    packages = env.get("packages", {})
    lines.append("## 1. 实际运行命令、环境、种子与模型")
    lines.append("")
    lines.append(f"- 实际运行命令：`{execution.get('command') or '（未通过 CLI 记录）'}`")
    lines.append(f"- 运行时间（ISO 8601）：`{execution.get('created_at')}`")
    lines.append(
        f"- Python：{env.get('python')}（{env.get('python_implementation')}）；"
        f"平台：{env.get('platform')}（{env.get('machine')}）"
    )
    lines.append(
        "- 关键依赖版本："
        + "、".join(
            f"`{name}=={version}`" for name, version in packages.items() if version
        )
    )
    lines.append(
        f"- 训练设备：`{env.get('device')}`；GPU：{env.get('gpu_name') or '未使用'}；"
        f"GPU 显存（MB）：{fmt_value(env.get('gpu_total_memory_mb'))}；"
        f"CUDA：{env.get('cuda_version') or '—'}；cuDNN：{env.get('cudnn_version') or '—'}；"
        f"NVIDIA 驱动：{env.get('nvidia_driver_version') or '—'}；"
        f"AMP(fp16)：{fmt_value(env.get('amp_used'))}"
    )
    lines.append(
        f"- 固定随机种子：`{config['seed']}`（random / numpy / torch / cuda 全部设置；"
        "cudnn.deterministic=True、cudnn.benchmark=False；DataLoader 打乱使用独立 seeded "
        "torch.Generator 且 num_workers=0）。"
    )
    base_model = config.get("base_model", {})
    info = base_model.get("info", {})
    lines.append(
        f"- 基座模型：`{base_model.get('name')}`（`local_files_only=True`，严格离线）；"
        f"类型 `{info.get('model_type')}`，hidden_size={info.get('hidden_size')}，"
        f"层数={info.get('num_hidden_layers')}，注意力头={info.get('num_attention_heads')}，"
        f"词表={info.get('vocab_size')}，最大位置={info.get('max_position_embeddings')}；"
        f"`add_pooling_layer={info.get('add_pooling_layer')}`。"
    )
    lines.append(
        "- 模型改动说明：共享编码器使用 MacBERT（`BertModel`/`AutoModel`，"
        "`add_pooling_layer=False`）微调；句首第 0 个 token（`[CLS]`）向量接线性多标签头输出 "
        "8 类意图 logits，token 隐状态接线性头输出 11 类 BIO logits；训练与推理共用同一模型"
        "定义、fast tokenizer（offset 映射）、冻结标签映射与解码代码。未更改 RiSAWOZ 冻结"
        "标签/映射版本，不将业务意图当监督标签。"
    )
    policy = config.get("input_policy", {})
    lines.append(
        f"- 输入与离线纪律：仅通过 `{policy.get('builder')}` 读取当前句 `utterance` "
        f"（可见字段 {policy.get('visible_fields')}），不使用历史、当前轮系统回复、未来消息、"
        "状态/目标/原始动作或标签；预测路径只接收当前句文本，不读取标签、分组或历史。"
        f"离线={fmt_value(policy.get('offline'))}，DeepSeek 全程关闭"
        f"（deepseek_enabled={fmt_value(policy.get('deepseek_enabled'))}）。"
    )
    lines.append("")


def _render_data(lines: list[str], context: dict[str, Any]) -> None:
    config = context["config"]
    data_version = config.get("data_version", {})
    filtering = config.get("data_filtering", {})
    overlong_counts = filtering.get("overlong_counts", {})
    lines.append("## 2. 数据版本、哈希、样本数与过滤隔离")
    lines.append("")
    lines.append(f"- 处理后数据目录：`{data_version.get('processed_dir')}`")
    lines.append(f"- `manifest.json` SHA-256：`{data_version.get('manifest_sha256')}`")
    lines.append(
        f"- 上游数据：`{data_version.get('upstream_repository')}` @ "
        f"`{data_version.get('upstream_commit')}`，许可 `{data_version.get('license')}`"
    )
    lines.append(
        "- 冻结标签版本：意图 `"
        + str(data_version.get("label_versions", {}).get("intent"))
        + "`（8 类多热："
        + "、".join(INTENT_LABELS)
        + "）；BIO `"
        + str(data_version.get("label_versions", {}).get("bio"))
        + "`（11 类："
        + "、".join(BIO_LABELS)
        + "）。"
    )
    rows = []
    for split in ("train", "dev", "test"):
        info = data_version.get("splits", {}).get(split, {})
        processed = info.get("processed_count")
        overlong = int(overlong_counts.get(split, 0))
        evaluated = (
            int(processed) - overlong if processed is not None else None
        )
        rows.append(
            [
                split,
                processed,
                evaluated,
                overlong,
                info.get("masked_intent_loss_after"),
                info.get("slot_all_o_after"),
                f"`{info.get('sha256')}`",
            ]
        )
    lines.append(
        md_table(
            [
                "划分",
                "处理样本数",
                "评测/训练输入样本数（隔离后）",
                "超长隔离数",
                "屏蔽意图监督（#7 审计）",
                "全 O 槽位样本（#7 审计）",
                "文件 SHA-256",
            ],
            rows,
        )
    )
    lines.append("")
    lines.append(
        "- 超长隔离：`token_length > max_length` 的样本不截断，记录后标记为 overlong 隔离，"
        f"不送入训练/评测；本次 max_length={filtering.get('max_length')}，"
        f"各划分计数 {overlong_counts}。"
    )
    quarantine = context["quarantine"]
    if quarantine:
        lines.append("")
        lines.append(f"隔离记录（{len(quarantine)} 条，完整见 `quarantine.jsonl`）：")
        lines.append("")
        lines.append(
            md_table(
                ["划分", "sample_id", "token_length", "max_length", "原因"],
                [
                    [
                        row.get("split"),
                        row.get("sample_id"),
                        row.get("token_length"),
                        row.get("max_length"),
                        row.get("reason"),
                    ]
                    for row in quarantine
                ],
            )
        )
    else:
        lines.append("")
        lines.append("- 本次运行超长隔离 0 条（`quarantine.jsonl` 为空）。")
    alignment = context["alignment_issues"] or {}
    issue_counts = filtering.get("alignment_issue_counts", {})
    lines.append(
        "- 子词对齐异常隔离：跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录"
        f"（不静默当 O）；各划分计数 {issue_counts}，原因计数 {alignment.get('by_reason', {})}。"
    )
    issues = alignment.get("issues", [])
    if issues:
        lines.append("")
        lines.append(
            md_table(
                ["划分", "sample_id", "token_index", "token_offsets", "原因"],
                [
                    [
                        issue.get("split"),
                        issue.get("sample_id"),
                        issue.get("token_index"),
                        issue.get("token_offsets"),
                        issue.get("reason"),
                    ]
                    for issue in issues[:20]
                ],
            )
        )
        if len(issues) > 20:
            lines.append(
                f"\n（仅展示前 20 条，共 {len(issues)} 条，完整见 `alignment_issues.json`）"
            )
    else:
        lines.append("- 本次运行对齐异常子词 0 条。")
    lines.append("")
    lines.append(
        "数据划分严格隔离：仅 train 参与训练；dev 仅用于每轮评估、选模与逐标签阈值选择；"
        "test 仅在最佳模型、阈值冻结并保存产物后加载并一次性评估，test 标签不参与训练、选模或阈值。"
    )
    lines.append("")


def _render_training(lines: list[str], context: dict[str, Any]) -> None:
    config = context["config"]
    history = context["training_history"]
    training_cfg = config.get("training", {})
    optimizer = training_cfg.get("optimizer", {})
    lines.append("## 3. 配置与训练历史（含调整依据）")
    lines.append("")
    lines.append(
        md_table(
            ["配置项", "值"],
            [
                ["max_length", training_cfg.get("max_length")],
                [
                    "精度/AMP",
                    f"{training_cfg.get('precision')}"
                    f"（实际启用：{fmt_value(history.get('amp_used'))}）",
                ],
                ["micro_batch_size", training_cfg.get("micro_batch_size")],
                ["gradient_accumulation_steps", training_cfg.get("gradient_accumulation_steps")],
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
                [
                    "阈值网格",
                    f"{config['selection']['threshold_grid'][0]}～"
                    f"{config['selection']['threshold_grid'][-1]}（步长 0.05）",
                ],
            ],
        )
    )
    lines.append("")
    adjustments = config.get("adjustments") or []
    if adjustments:
        lines.append("- 试跑/调整记录：" + "；".join(str(item) for item in adjustments))
    else:
        lines.append(
            "- 超参数/显存调整：无。本次按规格起点直接运行（max_length=128、fp16 AMP、"
            "micro_batch_size=4、gradient_accumulation=4、AdamW lr=2e-5、epochs=8），"
            "训练正常完成，未触发 OOM 或训练超参数调整。"
        )
    for note in config.get("environment_notes", []):
        lines.append(f"- 离线环境说明：{note}")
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
                "dev 意图宏 F1（调阈值）",
                "dev 实体严格 micro F1",
                "dev 集合完全匹配率",
                "选中",
            ],
            epoch_rows,
        )
    )
    lines.append("")
    lines.append(
        f"- 训练总耗时：{fmt_value(history.get('total_train_seconds'), 2)} 秒；"
        f"训练峰值显存最大值：{fmt_value(history.get('peak_gpu_memory_mb_max'), 1)} MB；"
        f"最佳轮次：{history.get('best_epoch')}。推理阶段使用 fp32 权重前向，保证加载复现一致。"
    )
    lines.append("")


def _render_dev_selection(lines: list[str], context: dict[str, Any]) -> None:
    selection = context["dev_selection"]
    dev_metrics = context["dev_metrics"]
    lines.append("## 4. dev 选模与阈值表")
    lines.append("")
    lines.append(
        f"- 选模主指标：`{selection.get('primary_metric')}`；并列依次比较："
        + "、".join(selection.get("tie_break", []))
        + f"（目标：{selection.get('epoch_objective')}）。"
    )
    lines.append(
        f"- 阈值选择：对每个标签在 dev 上遍历固定网格 "
        f"{selection['threshold_grid'][0]}～{selection['threshold_grid'][-1]}（步长 0.05），"
        "最大化该标签 F1；并列依次按更高 F1、更接近 0.5、再较低阈值（与 E0 口径一致）。"
    )
    lines.append(
        f"- 冻结顺序：`{selection.get('freeze_order')}`；"
        f"屏蔽口径：{selection.get('masked_policy')}；"
        f"test 使用纪律：{selection.get('test_usage')}。"
    )
    lines.append(
        f"- dev 样本：原始 {selection.get('dev_source_sample_count')}，"
        f"超长隔离 {selection.get('dev_quarantined_overlong_count')}，"
        f"参与评估 {selection.get('dev_evaluated_sample_count')}；"
        f"未屏蔽意图样本 {selection.get('dev_unmasked_sample_count')}，"
        f"因 `intent_loss_mask` 排除 {selection.get('dev_masked_excluded_count')}。"
    )
    lines.append(
        f"- 选中轮次：第 {selection.get('selected_epoch')} 轮（试验索引 "
        f"{selection.get('selected_trial_index')}）；"
        "阈值由最佳 checkpoint 的 dev 概率重新搜索并冻结。"
    )
    lines.append("")
    threshold_rows = []
    for label in INTENT_LABELS:
        info = selection.get("final_threshold_selection", {}).get(label, {})
        threshold_rows.append(
            [
                label,
                fmt_value(info.get("threshold"), 2),
                fmt_value(info.get("precision")),
                fmt_value(info.get("recall")),
                fmt_value(info.get("f1")),
            ]
        )
    lines.append(
        md_table(["意图标签", "选中阈值", "dev 精确率", "dev 召回率", "dev F1"], threshold_rows)
    )
    lines.append("")
    lines.append(
        f"- 冻结后 dev 指标（仅作选模记录）：意图宏 F1 "
        f"{fmt_value(dev_metrics.get('intent_macro_f1'))}，意图微 F1 "
        f"{fmt_value(dev_metrics.get('intent_micro_f1'))}，集合完全匹配率 "
        f"{fmt_value(dev_metrics.get('intent_exact_match_rate'))}，严格实体 micro F1 "
        f"{fmt_value(dev_metrics.get('entity_strict_micro_f1'))}，严格实体 macro F1 "
        f"{fmt_value(dev_metrics.get('entity_strict_macro_f1'))}。"
    )
    lines.append("")


