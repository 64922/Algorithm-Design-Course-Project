"""Error-case section renderer for the E0 Markdown report."""

from __future__ import annotations

from typing import Any

from .report_helpers import entity_brief as _entity_brief
from .report_helpers import md_table as _md_table


def render_error_section(result: dict[str, Any]) -> str:
    metrics = result["metrics"]
    lines: list[str] = []
    lines.append("## 6. 错误案例摘要")
    lines.append("")
    error_summary = metrics.get("error_summary", {})
    lines.append(
        f"- 测试样本总数 {error_summary.get('total_samples')}；存在任一错误的样本 "
        f"{error_summary.get('error_case_count')}"
        f"（意图错误 {error_summary.get('intent_error_sample_count')}，"
        f"槽位错误 {error_summary.get('slot_error_sample_count')}）。"
    )
    category_counts = error_summary.get("category_counts", {})
    if category_counts:
        lines.append(
            "- 错误类别计数："
            + "、".join(f"`{key}`={value}" for key, value in category_counts.items())
            + "。"
        )
    else:
        lines.append("- 本次测试集未记录到错误类别。")
    confusion = error_summary.get("top_intent_confusions", [])
    if confusion:
        lines.append("")
        lines.append("典型意图集合混淆（gold → predicted，按出现次数）：")
        lines.append("")
        confusion_rows = [
            [
                item["count"],
                "、".join(item["gold"]) or "（空）",
                "、".join(item["predicted"]) or "（空）",
            ]
            for item in confusion[:5]
        ]
        lines.append(_md_table(["次数", "gold 意图集合", "预测意图集合"], confusion_rows))
    mismatches = error_summary.get("top_slot_mismatches", [])
    if mismatches:
        lines.append("")
        lines.append("典型槽位错配（类别/边界/漏提/多提，按出现次数）：")
        lines.append("")
        mismatch_rows = [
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
        ]
        lines.append(_md_table(["次数", "错误类型", "gold", "predicted"], mismatch_rows))
    error_cases = result.get("error_cases", [])
    if error_cases:
        lines.append("")
        lines.append("失败样例节选（完整记录见产物 `error_cases.jsonl`）：")
        lines.append("")
        for case in error_cases[:3]:
            detail_brief = "；".join(
                f"{detail['kind']}: {_entity_brief(detail.get('gold'))} → "
                f"{_entity_brief(detail.get('pred'))}"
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
    return "\n".join(lines)
