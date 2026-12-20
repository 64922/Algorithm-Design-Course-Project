"""Chinese Markdown report renderer generated from actual E1 artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from e1.report_data import (
    _render_data,
    _render_dev_selection,
    _render_environment,
    _render_training,
)
from e1.report_eval import (
    _render_artifacts_and_limits,
    _render_errors,
    _render_test_metrics,
    _render_verification,
)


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
        "config": _read_json(directory / "config.json"),
        "dev_selection": _read_json(directory / "dev_selection.json"),
        "metrics": _read_json(directory / "metrics.json"),
        "dev_metrics": _read_json(directory / "dev_metrics.json"),
        "training_history": _read_json(directory / "training_history.json"),
        "experiment_run": _read_json(directory / "experiment_run.json"),
        "quarantine": _read_jsonl(directory / "quarantine.jsonl"),
        "alignment_issues": _read_json(directory / "alignment_issues.json"),
        "error_cases": _read_jsonl(directory / "error_cases.jsonl"),
        "dev_error_cases": _read_jsonl(directory / "error_cases_dev.jsonl"),
        "verification": _read_json(directory / "verification.json"),
    }



def render_e1_report(context: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# E1 MacBERT 共享编码器意图与槽位联合模型实验报告")
    lines.append("")
    lines.append(
        "本报告由 `experiments/nlp/run_e1.py` 根据本次实际运行产物自动生成；所有数字均来自"
        "本次实际训练、dev 选模与冻结后 test 评估，未伪造或手填结果。"
    )
    lines.append("")
    _render_environment(lines, context["config"])
    _render_data(lines, context)
    _render_training(lines, context)
    _render_dev_selection(lines, context)
    _render_test_metrics(lines, context)
    _render_errors(lines, context)
    _render_verification(lines, context)
    _render_artifacts_and_limits(lines, context)
    return "\n".join(lines)


def write_e1_report(output_dir: str | Path, report_path: str | Path) -> Path:
    context = load_report_context(output_dir)
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_e1_report(context), encoding="utf-8", newline="\n")
    return report_path
