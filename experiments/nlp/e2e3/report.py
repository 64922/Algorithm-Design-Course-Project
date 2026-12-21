"""由 E2/E3 实际产物生成中文汇总报告（不伪造或手填任何结果）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from e2e3.report_common import (
    _latency_delta,
    _main_metrics,
    _read_json,
    _read_jsonl,
    _short,
    _signed,
    load_report_context,
)
from e2e3.report_context import (
    _render_commands_and_env,
    _render_data,
    _render_design,
)
from e2e3.report_metrics import _render_test_metrics
from e2e3.report_tail import _render_artifacts, _render_errors, _render_limits
from e2e3.report_training import _render_training

__all__ = [
    "load_report_context",
    "render_context_report",
    "write_context_report",
    "_main_metrics",
    "_read_json",
    "_read_jsonl",
    "_short",
    "_signed",
    "_latency_delta",
]


def render_context_report(
    e2_context: dict[str, Any],
    e3_context: dict[str, Any],
    e1_context: dict[str, Any] | None = None,
) -> str:
    contexts = {"e2": e2_context, "e3": e3_context}
    lines: list[str] = []
    lines.append("# E2/E3 上下文增强 MacBERT 联合模型实验报告")
    lines.append("")
    lines.append(
        "本报告由 `experiments/nlp/run_context.py --render-report` 根据 E2/E3 实际产物生成，"
        "E2/E3 真实训练串行运行；所有数字均来自实际训练、dev 选模与冻结后 test 评估产物，"
        "未伪造或手填结果。"
    )
    lines.append("")
    _render_commands_and_env(lines, contexts)
    _render_design(lines, contexts)
    _render_data(lines, contexts)
    _render_training(lines, contexts)
    _render_test_metrics(lines, contexts, e1_context)
    _render_errors(lines, contexts)
    _render_limits(lines, contexts)
    _render_artifacts(lines, contexts)
    return "\n".join(lines)


def write_context_report(
    e2_dir: str | Path,
    e3_dir: str | Path,
    *,
    e1_dir: str | Path | None = None,
    report_path: str | Path,
) -> Path:
    e2_context = load_report_context(e2_dir)
    e3_context = load_report_context(e3_dir)
    e1_context = None
    if e1_dir is not None and Path(e1_dir).is_dir():
        e1_context = load_report_context(e1_dir)
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        render_context_report(e2_context, e3_context, e1_context),
        encoding="utf-8",
        newline="\n",
    )
    return report_path
