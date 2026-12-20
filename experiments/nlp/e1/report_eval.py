"""Report sections: test metrics, errors, verification, artifacts and limits."""

from __future__ import annotations

from typing import Any

from e0.config import GROUP_ORDER
from e0.report_helpers import entity_brief, fmt_value, md_table
from risawoz.labels import INTENT_LABELS


def _render_test_metrics(lines: list[str], context: dict[str, Any]) -> None:
    metrics = context["metrics"]
    intent = metrics.get("intent", {})
    slot = metrics.get("slot", {})
    latency = metrics.get("latency", {})
    lines.append("## 5. 测试集主指标（冻结后一次性评估）")
    lines.append("")
    lines.append(
        f"- 测试样本：原始 {metrics.get('source_sample_count')}，超长隔离 "
        f"{metrics.get('quarantined_sample_count')}，"
        f"参与评估 {metrics.get('evaluated_sample_count')}；"
        f"意图评估样本 {metrics.get('intent_eval_sample_count')}，因 `intent_loss_mask` 排除 "
        f"{metrics.get('intent_excluded_masked_count')}。"
    )
    lines.append(
        f"- 意图宏平均 F1（8 类）：**{fmt_value(metrics.get('intent_macro_f1'))}**；"
        f"意图微平均 F1：{fmt_value(metrics.get('intent_micro_f1'))}；"
        f"意图集合完全匹配率：**{fmt_value(metrics.get('intent_exact_match_rate'))}**"
        f"（{metrics.get('intent_exact_match_count')}/{metrics.get('intent_eval_sample_count')}）。"
    )
    lines.append(
        f"- 严格实体 F1（类别与半开区间同时完全一致）：micro F1 "
        f"**{fmt_value(metrics.get('entity_strict_micro_f1'))}**（精确率 "
        f"{fmt_value(metrics.get('entity_strict_micro_precision'))}，召回率 "
        f"{fmt_value(metrics.get('entity_strict_micro_recall'))}）；5 类 macro F1 "
        f"{fmt_value(metrics.get('entity_strict_macro_f1'))}；gold 实体数 "
        f"{slot.get('gold_entity_count')}，预测实体数 {slot.get('pred_entity_count')}，"
        f"TP={slot.get('tp')}、FP={slot.get('fp')}、FN={slot.get('fn')}；全 O 样本"
        f"（gold/pred/均全 O）：{slot.get('all_o_gold_count')}/{slot.get('all_o_pred_count')}/"
        f"{slot.get('all_o_both_count')}。"
    )
    lines.append("")
    label_rows = []
    for label in INTENT_LABELS:
        info = intent.get("labels", {}).get(label, {})
        label_rows.append(
            [
                label,
                info.get("support"),
                info.get("predicted"),
                fmt_value(info.get("precision")),
                fmt_value(info.get("recall")),
                fmt_value(info.get("f1")),
            ]
        )
    lines.append(md_table(["意图标签", "支持数", "预测数", "精确率", "召回率", "F1"], label_rows))
    lines.append("")
    entity_rows = []
    for entity_type, info in slot.get("by_type", {}).items():
        entity_rows.append(
            [
                entity_type,
                info.get("support"),
                info.get("predicted"),
                info.get("tp"),
                info.get("fp"),
                info.get("fn"),
                fmt_value(info.get("precision")),
                fmt_value(info.get("recall")),
                fmt_value(info.get("f1")),
            ]
        )
    lines.append(
        md_table(
            ["实体类型", "支持数", "预测数", "TP", "FP", "FN", "精确率", "召回率", "F1"],
            entity_rows,
        )
    )
    lines.append("")
    latency_rows = [
        ["设备", latency.get("device")],
        ["是否 GPU", fmt_value(latency.get("gpu_used"))],
        ["样本数", latency.get("sample_count")],
        ["预热调用数", latency.get("warmup_calls")],
        ["总耗时（ms）", fmt_value(latency.get("total_ms"), 3)],
        ["每样本均值（ms）", fmt_value(latency.get("mean_ms"), 3)],
        ["P50（ms）", fmt_value(latency.get("p50_ms"), 3)],
        ["P95（ms）", fmt_value(latency.get("p95_ms"), 3)],
        [
            "最小/最大（ms）",
            f"{fmt_value(latency.get('min_ms'), 3)} / "
            f"{fmt_value(latency.get('max_ms'), 3)}",
        ],
        ["计时器", latency.get("timer")],
        ["测量边界", latency.get("boundary")],
        ["说明", latency.get("note")],
    ]
    lines.append(md_table(["延迟指标", "值"], latency_rows))
    lines.append("")
    lines.append("### 分组指标")
    lines.append("")
    lines.append(
        "分组规则运行前固定且可复现，仅在冻结预测完成后作为评测元数据计算，不参与训练、选模、"
        "阈值或样本筛选；同一样本可属于多个分组。"
    )
    lines.append("")
    group_rows = []
    for group_name in GROUP_ORDER:
        group = metrics.get("groups", {}).get(group_name, {})
        rule = group.get("rule", {})
        if group_name == "short_answer":
            rule_text = f"去除空白后字符数 ≤ {rule.get('max_chars')}"
        elif group_name == "multi_attribute":
            rule_text = (
                f"同轮至少 {rule.get('min_distinct_request_attrs')} 个不同火车 Request 属性"
                "（仅评估阶段读取 user_actions 分组元数据）"
            )
        else:
            rule_text = f"当前句含固定线索：{'、'.join(rule.get('cues', []))}"
        group_rows.append(
            [
                group_name,
                rule_text,
                group.get("sample_count"),
                group.get("intent_eval_sample_count"),
                fmt_value(group.get("intent_macro_f1")),
                fmt_value(group.get("intent_exact_match_rate")),
                fmt_value(group.get("entity_strict_micro_f1")),
                fmt_value(group.get("entity_strict_macro_f1")),
            ]
        )
    lines.append(
        md_table(
            [
                "分组",
                "固定筛选规则",
                "样本数",
                "意图评估样本数",
                "意图宏 F1",
                "集合完全匹配率",
                "实体严格 micro F1",
                "实体严格 macro F1",
            ],
            group_rows,
        )
    )
    lines.append("")


def _render_errors(lines: list[str], context: dict[str, Any]) -> None:
    metrics = context["metrics"]
    summary = metrics.get("error_summary", {})
    error_cases = context["error_cases"]
    lines.append("## 6. 错误案例摘要与典型失败样例")
    lines.append("")
    lines.append(
        f"- 测试样本总数 {summary.get('total_samples')}；存在任一错误的样本 "
        f"{summary.get('error_case_count')}（意图错误 {summary.get('intent_error_sample_count')}，"
        f"槽位错误 {summary.get('slot_error_sample_count')}）。"
    )
    category_counts = summary.get("category_counts", {})
    if category_counts:
        lines.append(
            "- 错误类别计数："
            + "、".join(f"`{key}`={value}" for key, value in category_counts.items())
            + "。"
        )
    else:
        lines.append("- 本次测试集未记录到错误类别。")
    dev_summary = context["dev_metrics"].get("error_summary", {})
    lines.append(
        f"- dev 错误样本 {dev_summary.get('error_case_count')} 条"
        f"（完整见 `error_cases_dev.jsonl`）。"
    )
    confusion = summary.get("top_intent_confusions", [])
    if confusion:
        lines.append("")
        lines.append("典型意图集合混淆（gold → predicted，按出现次数）：")
        lines.append("")
        lines.append(
            md_table(
                ["次数", "gold 意图集合", "预测意图集合"],
                [
                    [
                        item["count"],
                        "、".join(item["gold"]) or "（空）",
                        "、".join(item["predicted"]) or "（空）",
                    ]
                    for item in confusion[:5]
                ],
            )
        )
    mismatches = summary.get("top_slot_mismatches", [])
    if mismatches:
        lines.append("")
        lines.append("典型槽位错配（类别/边界/漏提/多提，按出现次数）：")
        lines.append("")
        lines.append(
            md_table(
                ["次数", "错误类型", "gold", "predicted"],
                [
                    [
                        item["count"],
                        item["kind"],
                        f"{item['gold_type']}:{item['gold_text']}"
                        if item["gold_type"]
                        else "无",
                        f"{item['pred_type']}:{item['pred_text']}"
                        if item["pred_type"]
                        else "无",
                    ]
                    for item in mismatches[:8]
                ],
            )
        )
    if error_cases:
        lines.append("")
        lines.append("失败样例节选（完整记录见产物 `error_cases.jsonl`）：")
        lines.append("")
        for case in error_cases[:3]:
            detail_brief = "；".join(
                f"{detail['kind']}: {entity_brief(detail.get('gold'))} → "
                f"{entity_brief(detail.get('pred'))}"
                for detail in case["error_details"][:4]
            )
            lines.append(
                f"- `{case['sample_id']}`：{case['utterance']}；gold 意图 "
                f"{case['gold_intent_labels']}，预测 {case['predicted_intent_labels']}；"
                f"错误类别 {case['error_categories']}"
                + (f"；{detail_brief}" if detail_brief else "")
            )
    else:
        lines.append("")
        lines.append("- 本次测试集没有失败样例。")
    lines.append("")


def _render_verification(lines: list[str], context: dict[str, Any]) -> None:
    config = context["config"]
    alignment = context["alignment_issues"] or {}
    filtering = config.get("data_filtering", {})
    lines.append("## 7. 对齐/超长隔离与加载复现验证")
    lines.append("")
    lines.append(
        f"- 超长隔离计数：{filtering.get('overlong_counts')}；"
        f"策略：{filtering.get('quarantine_policy')}。"
    )
    lines.append(
        f"- 子词对齐异常计数：{filtering.get('alignment_issue_counts')}；原因计数："
        f"{alignment.get('by_reason', {})}；策略：{filtering.get('alignment_masking_policy')}。"
    )
    verification = context["verification"]
    lines.append("")
    lines.append("### 加载复现验证结果")
    lines.append("")
    if not verification:
        lines.append(
            "- 尚未运行 verify-only 加载复现验证（`verification.json` 不存在）；"
            "训练完成后需运行 `python experiments/nlp/run_e1.py --verify-only "
            "--model-dir artifacts/models/nlp/e1 --output-dir artifacts/experiments/nlp/e1 "
            "--processed-dir data/processed/risawoz --report docs/nlp-e1-macbert.md` 复核。"
        )
        lines.append("")
        return
    splits = verification.get("splits", {})
    lines.append(
        f"- 验证命令：`{verification.get('command') or '（直接调用验证函数）'}`；"
        f"验证时间：`{verification.get('verified_at')}`。"
    )
    lines.append(
        f"- 加载/推理设备：`{verification.get('device')}`；GPU："
        f"{verification.get('gpu_name') or '未使用'}；torch={verification.get('torch_version')}。"
    )
    lines.append(
        f"- 恢复阈值：{verification.get('restored_thresholds')}；与配置选中阈值一致："
        f"{fmt_value(verification.get('saved_thresholds_match_config'))}；标签映射校验通过："
        f"{fmt_value(verification.get('labels_verified'))}。"
    )
    conclusion = (
        "复现一致（预测标签/实体/阈值/指标/隔离一致，概率在记录容差内）"
        if verification.get("fully_reproduced")
        else "复现不一致"
    )
    lines.append(
        f"- 结论：{conclusion}"
        f"（fully_reproduced={fmt_value(verification.get('fully_reproduced'))}；"
        f"all_predictions_match={fmt_value(verification.get('all_predictions_match'))}；"
        f"all_metrics_match={fmt_value(verification.get('all_metrics_match'))}；"
        f"all_quarantine_match={fmt_value(verification.get('all_quarantine_match'))}；"
        f"最大概率绝对差={verification.get('max_probability_abs_diff')}；"
        f"概率按容差 {verification.get('probability_tolerance')} 比较；"
        f"概率逐位完全相等={fmt_value(verification.get('probability_bitexact_match'))}；"
        f"最大指标绝对差={verification.get('max_metric_abs_diff')}）。"
    )
    lines.append("")
    rows = []
    for split in ("dev", "test"):
        info = splits.get(split, {})
        rows.append(
            [
                split,
                info.get("source_sample_count"),
                info.get("evaluated_sample_count"),
                info.get("quarantined_sample_count"),
                info.get("saved_prediction_count"),
                info.get("reproduced_prediction_count"),
                fmt_value(info.get("predictions_match")),
                fmt_value(info.get("metrics_match")),
                fmt_value(info.get("quarantine_match")),
                info.get("max_probability_abs_diff"),
                info.get("max_metric_abs_diff"),
            ]
        )
    lines.append(
        md_table(
            [
                "划分",
                "原始样本",
                "评测样本",
                "隔离样本",
                "已保存预测数",
                "复现预测数",
                "预测一致",
                "指标一致",
                "隔离一致",
                "最大概率差",
                "最大指标差",
            ],
            rows,
        )
    )
    lines.append("")


def _render_artifacts_and_limits(lines: list[str], context: dict[str, Any]) -> None:
    config = context["config"]
    run = context.get("experiment_run") or {}
    lines.append("## 8. 产物结构与实验室读取口径")
    lines.append("")
    lines.append(
        f"- 实验产物目录（相对仓库根）：`{run.get('artifact_path') or context.get('output_dir')}`"
        "（默认 `artifacts/experiments/nlp/e1/`，被 `.gitignore` 排除，不提交大文件）。"
    )
    lines.append(f"- 产物文件：`{', '.join(run.get('artifact_files', []))}`。")
    lines.append(
        "- `experiment_run.json` 使用统一 schema `railmind-experiment-run-v1` "
        f"（experiment_id=`{run.get('experiment_id')}`，experiment_group=`{run.get('experiment_group')}`），"
        "与 `docs/database.md` 的 `experiment_runs` 对齐，含 config、metrics、artifact_path、"
        "created_at、artifact_files 等字段；可由 `experiments/experiment_artifacts.py` 读取校验。"
    )
    lines.append(
        f"- 可加载最佳产物目录：`{config.get('selected', {}).get('model_dir')}`（默认 "
        "`artifacts/models/nlp/e1/`，被忽略不提交）；包含 `config.json`、`model.safetensors`、"
        "`heads.safetensors`、tokenizer 文件（`vocab.txt`、`tokenizer.json` 等）、`labels.json`、"
        "`thresholds.json`、`metadata.json`。加载函数 `e1.model.load_artifact_model` 使用 "
        "`local_files_only=True`，禁止加载时联网，并校验冻结标签版本/顺序一致。"
    )
    lines.append(
        "- 逐样本预测含 gold/predicted 意图、8 类概率与阈值、gold/predicted 实体半开区间、"
        "冻结 11 类 char BIO、分组与 `intent_loss_mask`；错误案例含错误类别与逐条错配详情；"
        "`quarantine.jsonl` 记录超长隔离，`alignment_issues.json` 记录子词对齐异常。"
    )
    lines.append("")
    lines.append("## 9. 失败、限制与未测项")
    lines.append("")
    lines.append(
        "- 本交付仅实现 E1 当前句 MacBERT 共享编码器联合模型；不实现上下文增强的 E2/E3，"
        "不实现 DeepSeek 协同解析（全程关闭，未调用外部 API）、对话状态追踪、对话状态完全匹配率、"
        "系统任务成功率或误执行次数。这些项目未测，不以 E1 结果替代或推断其性能。"
    )
    lines.append(
        "- 指标仅来自官方 RiSAWOZ 火车领域固定划分的本次实际运行；未做跨集去重，"
        "官方划分跨集文本重叠现实保留并在 `docs/risawoz-data-audit.md` 披露。"
    )
    lines.append(
        "- 延迟为本机单进程单样本 fp32 推理测得（含 tokenizer+模型前向+解码，不含加载/指标/"
        "写盘；CUDA 同步），仅作本机参考，不同机器与负载下数值会变化，不作为跨机性能结论。"
    )
    lines.append(
        "- 超长句不静默截断，而是隔离并计数；对齐异常子词目标标 -100 并记录原因；冻结标签"
        "版本与顺序不可更改。GPU 混合精度训练结果仅来自本机环境（详见第 1 节），CPU 仅作"
        "可运行回退能力，不将 CPU 结果冒充 GPU 结果。"
    )
    lines.append(
        "- 原始/处理后数据、模型权重、逐样本预测与报告之外的实验产物均保存在本地被忽略目录；"
        "干净环境需先按 `docs/risawoz-data-audit.md` 获取并准备数据，再按本报告第 1 节命令重跑。"
    )
    lines.append("")


