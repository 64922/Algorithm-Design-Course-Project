#!/usr/bin/env python
"""CLI: run the offline E0 traditional NLP baseline and write artifacts/report."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
NL_DIR = Path(__file__).resolve().parent
for _path in (NL_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from e0.config import DEFAULT_SEED  # noqa: E402
from e0.experiment import run_e0_experiment  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "离线运行 E0 传统 NLP 基线：当前句字符 TF-IDF + 一对多逻辑回归意图分类，"
            "词典/规则槽位抽取转冻结 11 类 BIO；仅 train 拟合、dev 选参、test 冻结后评估。"
        )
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
        default=REPO_ROOT / "artifacts" / "experiments" / "nlp" / "e0",
        help="实验产物输出目录（默认 artifacts/experiments/nlp/e0）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"固定随机种子（默认 {DEFAULT_SEED}）",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=REPO_ROOT,
        help="用于记录 artifact_path 相对路径的项目根（默认仓库根）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="可选：中文结果报告 Markdown 输出路径（如 docs/nlp-e0-baseline.md）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    argv_list = list(sys.argv[1:] if argv is None else argv)
    invocation = "python experiments/nlp/run_e0.py"
    if argv_list:
        invocation += " " + " ".join(argv_list)
    result = run_e0_experiment(
        args.processed_dir,
        args.output_dir,
        seed=args.seed,
        project_root=args.project_root,
        invocation=invocation,
        report_path=args.report,
    )
    metrics = result["metrics"]
    summary = {
        "experiment_id": result["experiment_run"]["experiment_id"],
        "artifact_dir": result["artifact_dir"],
        "artifact_path": result["artifact_path"],
        "artifact_files": result["experiment_run"].get("artifact_files", []),
        "report": str(args.report) if args.report else None,
        "seed": result["config"]["seed"],
        "selected_candidate_id": result["config"]["selected"]["candidate_id"],
        "thresholds": result["config"]["selected"]["thresholds"],
        "sample_counts": {
            split: info.get("processed_count")
            for split, info in result["config"]["data_version"]["splits"].items()
        },
        "metrics": {
            "sample_count": metrics["sample_count"],
            "intent_eval_sample_count": metrics["intent_eval_sample_count"],
            "intent_macro_f1": metrics["intent_macro_f1"],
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
                }
                for group, info in metrics["groups"].items()
            },
            "error_summary": metrics["error_summary"],
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
