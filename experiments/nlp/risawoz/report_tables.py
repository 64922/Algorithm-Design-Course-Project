"""Markdown table helpers shared by the audit report renderer."""

from __future__ import annotations

from typing import Any

from .labels import INTENT_LABELS, SPLIT_ORDER


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(_cell(header) for header in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_cell(value) for value in row) + " |")
    return "\n".join(lines)


def support_table(manifest: dict[str, Any]) -> str:
    rows = []
    for label in INTENT_LABELS:
        rows.append(
            [label]
            + [
                f"{manifest['splits'][s]['intent_support_before'][label]} / "
                f"{manifest['splits'][s]['intent_support_after'][label]}"
                for s in SPLIT_ORDER
            ]
        )
    return table(
        ["意图标签（固定顺序）", "train 清洗前 / 后", "dev 清洗前 / 后", "test 清洗前 / 后"],
        rows,
    )


def duplicate_table(manifest: dict[str, Any]) -> str:
    rows = []
    for split in SPLIT_ORDER:
        for stage, key in (("清洗前", "duplicates_before"), ("清洗后", "duplicates_after")):
            stats = manifest["splits"][split][key]
            for mode in ("exact", "normalized"):
                item = stats[mode]
                rows.append(
                    [
                        split,
                        stage,
                        "原文精确" if mode == "exact" else "去空白小写",
                        item["total"],
                        item["unique"],
                        item["duplicate_extra"],
                        item["distinct_duplicated"],
                    ]
                )
    return table(
        ["划分", "阶段", "口径", "总轮数", "不重复原文", "多出重复条数", "重复文本种数"],
        rows,
    )


def overlap_table(manifest: dict[str, Any]) -> str:
    rows = []
    for stage, key in (("清洗前", "before_cleaning"), ("清洗后", "after_cleaning")):
        for mode in ("exact", "normalized"):
            for pair, item in manifest["cross_split_overlap"][key][mode].items():
                rows.append(
                    [
                        stage,
                        "原文精确" if mode == "exact" else "去空白小写",
                        pair.replace("__", " ↔ "),
                        item["shared_distinct"],
                        item["shared_occurrence_pairs"],
                    ]
                )
    return table(
        ["阶段", "口径", "划分对", "共享不重复文本数", "共享出现对数"],
        rows,
    )


def quarantine_table(manifest: dict[str, Any]) -> str:
    reasons = sorted(
        {
            reason
            for split in SPLIT_ORDER
            for reason in manifest["splits"][split]["quarantine_counts"]
        }
    )
    rows = []
    for reason in reasons:
        rows.append(
            [reason]
            + [manifest["splits"][s]["quarantine_counts"].get(reason, 0) for s in SPLIT_ORDER]
            + [
                sum(
                    manifest["splits"][s]["quarantine_counts"].get(reason, 0)
                    for s in SPLIT_ORDER
                )
            ]
        )
    return table(
        ["隔离原因", "train", "dev", "test", "合计"],
        rows if rows else [["（无）", 0, 0, 0, 0]],
    )
