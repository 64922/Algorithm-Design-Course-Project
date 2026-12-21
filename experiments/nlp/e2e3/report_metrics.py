"""E2/E3 报告分段：第5节（测试主指标、差值、详细指标、分组）"""

from __future__ import annotations

from typing import Any

from e0.config import GROUP_ORDER
from e0.report_helpers import fmt_value, md_table
from risawoz.labels import INTENT_LABELS

from e2e3.report_common import _latency_delta, _main_metrics, _signed


def _render_test_metrics(
    lines: list[str], contexts: dict[str, dict[str, Any]], e1_ctx: dict[str, Any] | None
) -> None:
    lines.append("## 5. 测试集主指标（冻结后一次性评估）")
    lines.append("")
    lines.append(
        "五项主指标明确为：① 意图宏平均 F1（8 类）；② 意图集合完全匹配率；"
        "③ 严格实体 micro F1（类别与半开区间同时完全一致）；④ 严格实体 macro F1（5 类）；"
        "⑤ 单样本推理延迟均值（ms，本机参考）；样本数单列并给出意图评估样本数。"
    )
    lines.append("")
    rows = []
    if e1_ctx is not None:
        main = _main_metrics(e1_ctx["metrics"])
        rows.append(
            [
                "E1（既有产物只读对照）",
                fmt_value(main["intent_macro_f1"]),
                fmt_value(main["intent_exact_match_rate"]),
                fmt_value(main["entity_strict_micro_f1"]),
                fmt_value(main["entity_strict_macro_f1"]),
                fmt_value(main["latency_mean_ms"], 3),
                main["sample_count"],
                main["intent_eval_sample_count"],
            ]
        )
    for key, label in (("e2", "E2"), ("e3", "E3")):
        main = _main_metrics(contexts[key]["metrics"])
        rows.append(
            [
                label,
                fmt_value(main["intent_macro_f1"]),
                fmt_value(main["intent_exact_match_rate"]),
                fmt_value(main["entity_strict_micro_f1"]),
                fmt_value(main["entity_strict_macro_f1"]),
                fmt_value(main["latency_mean_ms"], 3),
                main["sample_count"],
                main["intent_eval_sample_count"],
            ]
        )
    lines.append(
        md_table(
            [
                "实验组",
                "意图宏 F1",
                "意图集合完全匹配率",
                "严格实体 micro F1",
                "严格实体 macro F1",
                "单样本延迟均值（ms）",
                "样本数",
                "意图评估样本数",
            ],
            rows,
        )
    )
    lines.append("")
    if e1_ctx is None:
        lines.append(
            "- 未提供 E1 既有产物目录，本表不含 E1 行；E2/E3 对比见下表与误差分析，"
            "不推断 E1 数值。"
        )
    else:
        lines.append(
            "- E1 行仅从既有产物只读读取作为对照，本次未重跑或修改 E1 结果/报告。"
        )
    lines.append("")
    lines.append("相对 E1 与组间实际差值（正值为提升、负值为退化；不预设上下文增强必然更优）：")
    lines.append("")
    delta_rows = []
    if e1_ctx is not None:
        e1_main = _main_metrics(e1_ctx["metrics"])
        for key, label in (("e2", "E2"), ("e3", "E3")):
            main = _main_metrics(contexts[key]["metrics"])
            delta_rows.append(
                [
                    f"{label} - E1",
                    _signed(main["intent_macro_f1"], e1_main["intent_macro_f1"]),
                    _signed(main["intent_exact_match_rate"], e1_main["intent_exact_match_rate"]),
                    _signed(
                        main["entity_strict_micro_f1"], e1_main["entity_strict_micro_f1"]
                    ),
                    _signed(
                        main["entity_strict_macro_f1"], e1_main["entity_strict_macro_f1"]
                    ),
                    _latency_delta(main["latency_mean_ms"], e1_main["latency_mean_ms"]),
                ]
            )
    e2_main = _main_metrics(contexts["e2"]["metrics"])
    e3_main = _main_metrics(contexts["e3"]["metrics"])
    delta_rows.append(
        [
            "E3 - E2",
            _signed(e3_main["intent_macro_f1"], e2_main["intent_macro_f1"]),
            _signed(e3_main["intent_exact_match_rate"], e2_main["intent_exact_match_rate"]),
            _signed(e3_main["entity_strict_micro_f1"], e2_main["entity_strict_micro_f1"]),
            _signed(e3_main["entity_strict_macro_f1"], e2_main["entity_strict_macro_f1"]),
            _latency_delta(e3_main["latency_mean_ms"], e2_main["latency_mean_ms"]),
        ]
    )
    lines.append(
        md_table(
            [
                "对照",
                "意图宏 F1 差",
                "集合完全匹配率差",
                "严格实体 micro F1 差",
                "严格实体 macro F1 差",
                "延迟均值变化",
            ],
            delta_rows,
        )
    )
    lines.append("")
    lines.append(
        "差值按产物四舍五入展示；若某组指标低于对照即为退化，报告如实保留，不调整样本或改口径。"
    )
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        ctx = contexts[key]
        metrics = ctx["metrics"]
        intent = metrics.get("intent", {})
        slot = metrics.get("slot", {})
        latency = metrics.get("latency", {})
        history = ctx["training_history"]
        lines.append(f"### {label} 详细指标")
        lines.append("")
        lines.append(
            f"- 测试样本：原始 {metrics.get('source_sample_count')}，超长隔离 "
            f"{metrics.get('quarantined_sample_count')}，参与评估 "
            f"{metrics.get('evaluated_sample_count')}；意图评估样本 "
            f"{metrics.get('intent_eval_sample_count')}，因 `intent_loss_mask` 排除 "
            f"{metrics.get('intent_excluded_masked_count')}。"
        )
        lines.append(
            f"- 意图：微平均 F1 {fmt_value(metrics.get('intent_micro_f1'))}，"
            f"集合完全匹配 {metrics.get('intent_exact_match_count')}/"
            f"{metrics.get('intent_eval_sample_count')}；严格实体：精确率 "
            f"{fmt_value(metrics.get('entity_strict_micro_precision'))}，召回率 "
            f"{fmt_value(metrics.get('entity_strict_micro_recall'))}，gold 实体 "
            f"{slot.get('gold_entity_count')}，预测实体 {slot.get('pred_entity_count')}，"
            f"TP={slot.get('tp')}、FP={slot.get('fp')}、FN={slot.get('fn')}；全 O 样本"
            f"（gold/pred/均全 O）：{slot.get('all_o_gold_count')}/"
            f"{slot.get('all_o_pred_count')}/{slot.get('all_o_both_count')}。"
        )
        lines.append(
            f"- 资源：训练总耗时 {fmt_value(history.get('total_train_seconds'), 2)} 秒，"
            f"训练峰值显存最大值 {fmt_value(history.get('peak_gpu_memory_mb_max'), 1)} MB。"
        )
        lines.append("")
        label_rows = []
        for intent_label in INTENT_LABELS:
            info = intent.get("labels", {}).get(intent_label, {})
            label_rows.append(
                [
                    intent_label,
                    info.get("support"),
                    info.get("predicted"),
                    fmt_value(info.get("precision")),
                    fmt_value(info.get("recall")),
                    fmt_value(info.get("f1")),
                ]
            )
        lines.append(
            md_table(
                ["意图标签", "支持数", "预测数", "精确率", "召回率", "F1"], label_rows
            )
        )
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
                [
                    "实体类型",
                    "支持数",
                    "预测数",
                    "TP",
                    "FP",
                    "FN",
                    "精确率",
                    "召回率",
                    "F1",
                ],
                entity_rows,
            )
        )
        lines.append("")
        lines.append(
            md_table(
                ["延迟指标", "值"],
                [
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
                ],
            )
        )
        lines.append("")
        lines.append(f"#### {label} 三类子集指标")
        lines.append("")
        lines.append(
            "分组规则运行前固定且可复现，仅在冻结预测完成后作为评测元数据计算，"
            "不参与训练、选模、阈值或样本筛选；同一样本可属于多个分组。"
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
