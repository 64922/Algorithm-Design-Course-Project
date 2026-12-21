"""E2/E3 报告分段：上下文读取与主指标/差值辅助"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_report_context(output_dir: str | Path) -> dict[str, Any]:
    directory = Path(output_dir)
    return {
        "output_dir": directory.as_posix(),
        "config": _read_json(directory / "config.json") or {},
        "dev_selection": _read_json(directory / "dev_selection.json") or {},
        "metrics": _read_json(directory / "metrics.json") or {},
        "dev_metrics": _read_json(directory / "dev_metrics.json") or {},
        "training_history": _read_json(directory / "training_history.json") or {},
        "experiment_run": _read_json(directory / "experiment_run.json") or {},
        "quarantine": _read_jsonl(directory / "quarantine.jsonl"),
        "alignment_issues": _read_json(directory / "alignment_issues.json") or {},
        "error_cases": _read_jsonl(directory / "error_cases.jsonl"),
        "dev_error_cases": _read_jsonl(directory / "error_cases_dev.jsonl"),
        "training_context_sources": _read_jsonl(
            directory / "training_context_sources.jsonl"
        ),
    }


def _short(text: Any, limit: int = 120) -> str:
    if text is None:
        return "无"
    value = str(text).replace("\n", " ")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _main_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    latency = metrics.get("latency", {})
    return {
        "intent_macro_f1": metrics.get("intent_macro_f1"),
        "intent_exact_match_rate": metrics.get("intent_exact_match_rate"),
        "entity_strict_micro_f1": metrics.get("entity_strict_micro_f1"),
        "entity_strict_macro_f1": metrics.get("entity_strict_macro_f1"),
        "latency_mean_ms": latency.get("mean_ms"),
        "sample_count": metrics.get("sample_count"),
        "intent_eval_sample_count": metrics.get("intent_eval_sample_count"),
        "intent_micro_f1": metrics.get("intent_micro_f1"),
    }


def _signed(value: Any, reference: Any) -> str:
    if value is None or reference is None:
        return "—"
    diff = float(value) - float(reference)
    return f"{diff:+.4f}"


def _latency_delta(value: Any, reference: Any) -> str:
    if value is None or reference is None:
        return "—"
    return f"{float(value):.3f} vs {float(reference):.3f} ms"
