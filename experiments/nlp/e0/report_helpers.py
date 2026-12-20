"""Markdown formatting helpers for the E0 report."""

from __future__ import annotations

from typing import Any


def fmt_value(value: Any, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def entity_brief(entity: dict[str, Any] | None) -> str:
    if entity is None:
        return "无"
    return f"{entity['type']}[{entity['start']}:{entity['end']}]={entity['text']!r}"
