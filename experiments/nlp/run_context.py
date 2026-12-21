#!/usr/bin/env python
"""CLI: train E2/E3 context-enhanced MacBERT joint models and render combined report."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
NL_DIR = Path(__file__).resolve().parent
for _path in (NL_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

os.environ.setdefault("HF_HUB_OFFLINE", "1")

from e1.config import (  # noqa: E402
    DEFAULT_BASE_MODEL,
    DEFAULT_EPOCHS,
    DEFAULT_SEED,
    MAX_EPOCHS,
    MIN_EPOCHS,
)
from e2e3.config import normalize_experiment  # noqa: E402
from e2e3.experiment import run_context_experiment  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "离线训练/评估 E2（上一轮系统回复句对）或 E3（预测历史状态摘要句对）；"
            "复用 E1 固定划分、目标轮、训练条件、选模、阈值、指标与统一产物记录；"
            "全程离线并关闭 DeepSeek。"
        )
    )
    parser.add_argument(
        "--experiment",
        type=str,
        choices=("e2", "e3"),
        default=None,
        help="训练/评估的实验：e2 或 e3（配合 --render-report 时不需要）",
    )
    parser.add_argument(
        "--processed-dir",
        type=Path,
        default=REPO_ROOT / "data" / "processed" / "risawoz",
        help="处理后 RiSAWOZ JSONL 与 manifest.json 目录（默认 data/processed/risawoz）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="实验产物输出目录（默认 artifacts/experiments/nlp/<experiment>）",
    )
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=None,
        help="可加载最佳模型产物目录（默认 artifacts/models/nlp/<experiment>）",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--epochs",
        type=int,
        default=DEFAULT_EPOCHS,
        help=f"训练轮数（允许 {MIN_EPOCHS}～{MAX_EPOCHS}，默认 {DEFAULT_EPOCHS}）",
    )
    parser.add_argument("--model-name", type=str, default=DEFAULT_BASE_MODEL)
    parser.add_argument(
        "--device",
        type=str,
        choices=("auto", "cuda", "cpu"),
        default="auto",
    )
    parser.add_argument("--project-root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--render-report",
        action="store_true",
        help="由 E2/E3 实际产物渲染汇总中文报告（不训练）",
    )
    parser.add_argument("--e2-dir", type=Path, default=None)
    parser.add_argument("--e3-dir", type=Path, default=None)
    parser.add_argument(
        "--e1-dir",
        type=Path,
        default=None,
        help="可选：E1 既有产物目录，用于报告中的 E1 对照行（只读，不重跑）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="报告输出路径（仅与 --render-report 搭配，如 docs/nlp-e2-e3-context.md）",
    )
    return parser


def _training_summary(result: dict) -> dict:
    metrics = result["metrics"]
    config = result["config"]
    return {
        "experiment_id": result["experiment_run"]["experiment_id"],
        "artifact_dir": result["artifact_dir"],
        "artifact_path": result["artifact_path"],
        "artifact_files": result["experiment_run"].get("artifact_files", []),
        "model_dir": result["model_dir"],
        "seed": config["seed"],
        "best_epoch": config["selected"]["best_epoch"],
        "thresholds": config["selected"]["thresholds"],
        "device": result["training_history"]["device"],
        "amp_used": result["training_history"]["amp_used"],
        "deepseek_enabled": config["input_policy"].get("deepseek_enabled"),
        "offline": config["input_policy"].get("offline"),
        "sample_counts": {
            split: info.get("processed_count")
            for split, info in config["data_version"]["splits"].items()
        },
        "overlong_quarantine_counts": config["data_filtering"]["overlong_counts"],
        "alignment_issue_counts": config["data_filtering"]["alignment_issue_counts"],
        "context_trimming": config["data_filtering"].get("context_trimming"),
        "metrics": {
            "sample_count": metrics["sample_count"],
            "source_sample_count": metrics["source_sample_count"],
            "quarantined_sample_count": metrics["quarantined_sample_count"],
            "intent_eval_sample_count": metrics["intent_eval_sample_count"],
            "intent_macro_f1": metrics["intent_macro_f1"],
            "intent_micro_f1": metrics["intent_micro_f1"],
            "intent_exact_match_rate": metrics["intent_exact_match_rate"],
            "entity_strict_micro_f1": metrics["entity_strict_micro_f1"],
            "entity_strict_macro_f1": metrics["entity_strict_macro_f1"],
            "latency": metrics["latency"],
            "groups": {
                group: {
                    "sample_count": info["sample_count"],
                    "intent_macro_f1": info["intent_macro_f1"],
                    "intent_exact_match_rate": info["intent_exact_match_rate"],
                    "entity_strict_micro_f1": info["entity_strict_micro_f1"],
                    "entity_strict_macro_f1": info["entity_strict_macro_f1"],
                }
                for group, info in metrics["groups"].items()
            },
            "error_summary": metrics["error_summary"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.render_report:
        from e2e3.report import write_context_report

        project_root = Path(args.project_root)
        e2_dir = args.e2_dir or (
            project_root / "artifacts" / "experiments" / "nlp" / "e2"
        )
        e3_dir = args.e3_dir or (
            project_root / "artifacts" / "experiments" / "nlp" / "e3"
        )
        e1_dir = args.e1_dir
        if e1_dir is None:
            candidate = project_root / "artifacts" / "experiments" / "nlp" / "e1"
            e1_dir = candidate if candidate.is_dir() else None
        report_path = args.report or (project_root / "docs" / "nlp-e2-e3-context.md")
        written = write_context_report(
            e2_dir, e3_dir, e1_dir=e1_dir, report_path=report_path
        )
        print(
            json.dumps(
                {
                    "report": str(written),
                    "e2_dir": str(e2_dir),
                    "e3_dir": str(e3_dir),
                    "e1_dir": str(e1_dir) if e1_dir else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.experiment is None:
        parser.error("--experiment e2|e3 is required unless --render-report is set")
    if args.report is not None:
        parser.error("--report is only supported together with --render-report")
    if not MIN_EPOCHS <= int(args.epochs) <= MAX_EPOCHS:
        parser.error(
            f"--epochs must be between {MIN_EPOCHS} and {MAX_EPOCHS}, got {args.epochs}"
        )
    experiment = normalize_experiment(args.experiment)
    project_root = Path(args.project_root)
    output_dir = args.output_dir or (
        project_root / "artifacts" / "experiments" / "nlp" / experiment
    )
    model_dir = args.model_dir or (
        project_root / "artifacts" / "models" / "nlp" / experiment
    )
    argv_list = list(sys.argv[1:] if argv is None else argv)
    invocation = f"python experiments/nlp/run_context.py --experiment {experiment}"
    if argv_list:
        invocation = "python experiments/nlp/run_context.py " + " ".join(argv_list)
    result = run_context_experiment(
        experiment,
        args.processed_dir,
        output_dir,
        model_dir=model_dir,
        seed=args.seed,
        model_name=args.model_name,
        epochs=args.epochs,
        device=args.device,
        project_root=project_root,
        invocation=invocation,
    )
    summary = _training_summary(result)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
