#!/usr/bin/env python
"""运行并输出 P0/P1/P2 规划组合搜索固定实验 JSON（Issue #16）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from experiments.planning.experiment import (  # noqa: E402
    DEFAULT_TIMING_REPEATS,
    run_experiment,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "离线运行 RailMind 规划组合搜索 P0/P1/P2 对照实验；固定模拟候选树，"
            "不触网、不调用模型生成。"
        )
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="可选：将 JSON 结果写入指定文件（默认输出到 stdout）",
    )
    parser.add_argument(
        "--no-timing",
        action="store_true",
        help="跳过计时循环，输出除耗时（null）外完全确定的结构结果",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=DEFAULT_TIMING_REPEATS,
        help=f"每个场景/算法重复计时次数（默认 {DEFAULT_TIMING_REPEATS}）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    result = run_experiment(
        measure_timing=not args.no_timing,
        timing_repeats=args.repeats,
    )
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
