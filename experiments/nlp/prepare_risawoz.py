#!/usr/bin/env python
"""CLI: prepare RiSAWOZ train-domain samples and run the quality audit."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from risawoz.pipeline import DEFAULT_SEED, prepare_dataset

REPO_ROOT = Path(__file__).resolve().parents[2]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "从官方 RiSAWOZ source-data.zip 与 task1-data-NLU.zip 生成火车领域样本、"
            "隔离记录、审计清单与中文 Markdown 报告。"
        )
    )
    parser.add_argument(
        "--source-zip",
        type=Path,
        default=REPO_ROOT / "data" / "raw" / "source-data.zip",
        help="官方 source-data.zip 路径（默认 data/raw/source-data.zip）",
    )
    parser.add_argument(
        "--nlu-zip",
        type=Path,
        default=REPO_ROOT / "data" / "raw" / "task1-data-NLU.zip",
        help="官方 task1-data-NLU.zip 路径（默认 data/raw/task1-data-NLU.zip）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "data" / "processed" / "risawoz",
        help="处理后 JSONL 与 manifest.json 输出目录",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="可选：中文审计报告 Markdown 输出路径",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"记录到清单的固定随机种子（默认 {DEFAULT_SEED}；准备流程本身不随机打乱）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest = prepare_dataset(
        args.source_zip,
        args.nlu_zip,
        args.output_dir,
        report_path=args.report,
        seed=args.seed,
    )
    summary = {
        "output_dir": str(args.output_dir),
        "report": str(args.report) if args.report else None,
        "seed": manifest["seed"],
        "splits": {
            split: {
                "pre_clean_target_turns": stats["pre_clean_target_turns"],
                "matches_reference_counts": stats["matches_reference_counts"],
                "processed_count": stats["processed_count"],
                "quarantine_counts": stats["quarantine_counts"],
            }
            for split, stats in manifest["splits"].items()
        },
        "cleaning": manifest["cleaning"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
