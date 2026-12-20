#!/usr/bin/env python
"""CLI: train/verify E1 MacBERT joint intent+slot model and write artifacts/report."""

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
from e1.experiment import run_e1_experiment  # noqa: E402
from e1.verify import verify_saved_artifacts  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "离线训练/验证 E1：仅当前句 MacBERT 共享编码器，联合 8 类多标签意图（BCE）"
            "与 11 类 BIO 槽位（交叉熵）；train 训练、dev 选模与阈值、test 冻结后一次性评估。"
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
        default=REPO_ROOT / "artifacts" / "experiments" / "nlp" / "e1",
        help="实验产物输出目录（默认 artifacts/experiments/nlp/e1）",
    )
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=REPO_ROOT / "artifacts" / "models" / "nlp" / "e1",
        help="可加载最佳模型产物目录（默认 artifacts/models/nlp/e1）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"固定随机种子（默认 {DEFAULT_SEED}）",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=DEFAULT_EPOCHS,
        help=f"训练轮数（允许 {MIN_EPOCHS}～{MAX_EPOCHS}，默认 {DEFAULT_EPOCHS}）",
    )
    parser.add_argument(
        "--model-name",
        type=str,
        default=DEFAULT_BASE_MODEL,
        help=f"基座模型名或本地目录（默认 {DEFAULT_BASE_MODEL}，离线加载）",
    )
    parser.add_argument(
        "--device",
        type=str,
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="计算设备：auto（有 CUDA 用 CUDA，否则 CPU）/cuda/cpu",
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
        help="可选：中文结果报告 Markdown 输出路径（如 docs/nlp-e1-macbert.md）",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="仅离线加载 --model-dir 已保存最佳产物，对 dev/test 复现推理并写 verification.json",
    )
    return parser


def _training_summary(result: dict) -> dict:
    metrics = result["metrics"]
    return {
        "experiment_id": result["experiment_run"]["experiment_id"],
        "artifact_dir": result["artifact_dir"],
        "artifact_path": result["artifact_path"],
        "artifact_files": result["experiment_run"].get("artifact_files", []),
        "model_dir": result["model_dir"],
        "report": None,
        "seed": result["config"]["seed"],
        "best_epoch": result["config"]["selected"]["best_epoch"],
        "thresholds": result["config"]["selected"]["thresholds"],
        "device": result["training_history"]["device"],
        "amp_used": result["training_history"]["amp_used"],
        "sample_counts": {
            split: info.get("processed_count")
            for split, info in result["config"]["data_version"]["splits"].items()
        },
        "overlong_quarantine_counts": result["config"]["data_filtering"][
            "overlong_counts"
        ],
        "alignment_issue_counts": result["config"]["data_filtering"][
            "alignment_issue_counts"
        ],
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
                }
                for group, info in metrics["groups"].items()
            },
            "error_summary": metrics["error_summary"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    argv_list = list(sys.argv[1:] if argv is None else argv)
    invocation = "python experiments/nlp/run_e1.py"
    if argv_list:
        invocation += " " + " ".join(argv_list)

    if args.verify_only:
        verification = verify_saved_artifacts(
            args.processed_dir,
            args.output_dir,
            model_dir=args.model_dir,
            device=args.device,
            project_root=args.project_root,
            invocation=invocation,
            report_path=args.report,
        )
        print(
            json.dumps(
                {"verification": verification, "report": str(args.report) if args.report else None},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if bool(verification.get("fully_reproduced")) else 1

    if not MIN_EPOCHS <= int(args.epochs) <= MAX_EPOCHS:
        parser.error(
            f"--epochs must be between {MIN_EPOCHS} and {MAX_EPOCHS}, got {args.epochs}"
        )
    result = run_e1_experiment(
        args.processed_dir,
        args.output_dir,
        model_dir=args.model_dir,
        seed=args.seed,
        model_name=args.model_name,
        epochs=args.epochs,
        device=args.device,
        project_root=args.project_root,
        invocation=invocation,
        report_path=args.report,
    )
    summary = _training_summary(result)
    summary["report"] = str(args.report) if args.report else None
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
