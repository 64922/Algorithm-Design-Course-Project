#!/usr/bin/env python
"""运行 R0～R3 铁路知识检索对照实验并写出实验室可只读加载的产物。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
for path in (REPO_ROOT, BACKEND_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.rag.errors import KnowledgeIndexError  # noqa: E402
from app.rag.model_runtime import BgeEncoder, BgeReranker  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from experiments.retrieval.artifacts import write_retrieval_artifacts  # noqa: E402
from experiments.retrieval.metrics import GROUPS  # noqa: E402
from experiments.retrieval.questions import (  # noqa: E402
    DEFAULT_QUESTIONS_PATH,
    QuestionValidationError,
    load_questions,
)
from experiments.retrieval.runner import (  # noqa: E402
    RetrievalExperimentError,
    run_retrieval_experiment,
)

DEFAULT_OUTPUT_DIR = REPO_ROOT / "artifacts" / "experiments" / "retrieval" / "r0-r3"
DEFAULT_ARTIFACT_PATH = "artifacts/experiments/retrieval/r0-r3"


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _is_valid_relative_path(value: str) -> bool:
    if not value or value.strip() != value:
        return False
    if value.startswith(("/", "\\")) or ":" in value:
        return False
    if "\\" in value:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "在隔离临时 SQLite 与索引上导入官方 data/knowledge，真实加载本地 BGE "
            "编码器与重排器运行固定 30 题 R0～R3 检索对照实验；不联网、不调用模型生成。"
        )
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="实验产物输出目录（默认 artifacts/experiments/retrieval/r0-r3）",
    )
    parser.add_argument(
        "--artifact-path",
        default=DEFAULT_ARTIFACT_PATH,
        help="experiment_run.json 中记录的相对产物目录（POSIX 相对路径）",
    )
    parser.add_argument(
        "--embedding-model-dir",
        type=Path,
        default=None,
        help="本地 bge-small-zh-v1.5 权重目录（默认取 Settings 配置）",
    )
    parser.add_argument(
        "--reranker-model-dir",
        type=Path,
        default=None,
        help="本地 bge-reranker-base 权重目录（默认取 Settings 配置）",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=DEFAULT_QUESTIONS_PATH,
        help="固定题集 JSON 路径",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="预热后每道题重复计时次数（默认 3，仅 measure_timing 开启时生效）",
    )
    parser.add_argument(
        "--no-timing",
        action="store_true",
        help="跳过预热与计时，输出不含耗时的确定性结构结果",
    )
    return parser


def _sanitized_failure(error: BaseException) -> str:
    """仅输出脱敏中文原因与错误码/异常类名，不暴露路径、堆栈或密钥。"""
    if isinstance(error, QuestionValidationError):
        return "检索实验失败：题集文件校验失败（QUESTION_VALIDATION_FAILED）"
    if isinstance(error, KnowledgeIndexError):
        return "检索实验失败：知识索引不可用或校验失败（KNOWLEDGE_INDEX_ERROR）"
    if isinstance(error, RetrievalExperimentError):
        return "检索实验失败：检索实验运行失败（RETRIEVAL_EXPERIMENT_ERROR）"
    if isinstance(error, SQLAlchemyError):
        return "检索实验失败：数据库访问失败（DATABASE_ERROR）"
    if isinstance(error, OSError):
        return "检索实验失败：所需文件或目录不可用（FILE_UNAVAILABLE）"
    if isinstance(error, ValueError):
        return "检索实验失败：输入参数或数据无效（INVALID_ARGUMENT）"
    type_name = "".join(
        char for char in type(error).__name__ if char.isalnum() or char == "_"
    )[:64] or "UNKNOWN"
    return f"检索实验失败：运行失败（ERROR_{type_name}）"


def _print_summary(output_dir: Path, metrics: dict[str, Any]) -> None:
    print(
        f"检索实验完成：{metrics['question_count']} 题"
        f"（calibration {metrics['split_counts']['calibration']} / "
        f"final {metrics['split_counts']['final']}）"
    )
    print(f"产物目录：{output_dir}")
    for split in ("all", "calibration", "final"):
        split_metrics = metrics["splits"][split]
        print(
            f"[{split}] 有答案 {split_metrics['answerable_count']} 题，"
            f"无依据 {split_metrics['no_evidence_count']} 题"
        )
        for group in GROUPS:
            row = split_metrics["retrieval"][group]
            print(
                f"  {group}: Recall@5={row['recall_at_5']:.4f} "
                f"MRR@5={row['mrr_at_5']:.4f} "
                f"必要全命中={row['required_full_hit']['numerator']}/"
                f"{row['required_full_hit']['denominator']}"
            )
        refusal = split_metrics["refusal"]
        print(
            f"  恰当拒答={refusal['numerator']}/{refusal['denominator']} "
            f"行为符合={split_metrics['behavior_match']['numerator']}/"
            f"{split_metrics['behavior_match']['denominator']} "
            f"重排MRR增益={split_metrics['rerank_gain']['mrr_at_5_delta']:+.4f}"
        )
    latency = metrics.get("latency_ms")
    if latency:
        print(
            "预热后 P95(ms)：" + " ".join(
                f"{group}={latency[group]['p95_ms']:.3f}" for group in GROUPS
            )
        )
    else:
        print("耗时：未测量（--no-timing）")


def main(
    argv: Sequence[str] | None = None,
    *,
    encoder: Any = None,
    reranker: Any = None,
) -> int:
    _configure_utf8_streams()
    args = build_parser().parse_args(argv)
    if not _is_valid_relative_path(args.artifact_path):
        print("检索实验失败：artifact_path 必须是 POSIX 相对路径", file=sys.stderr)
        return 1
    try:
        question_set = load_questions(args.questions)
    except Exception as error:
        print(_sanitized_failure(error), file=sys.stderr)
        return 1
    try:
        if encoder is None or reranker is None:
            settings = Settings(_env_file=None)
            selected_encoder = encoder or BgeEncoder(
                args.embedding_model_dir or settings.knowledge_embedding_model_dir
            )
            selected_reranker = reranker or BgeReranker(
                args.reranker_model_dir or settings.knowledge_reranker_model_dir
            )
        else:
            selected_encoder = encoder
            selected_reranker = reranker
        payload = run_retrieval_experiment(
            question_set,
            encoder=selected_encoder,
            reranker=selected_reranker,
            measure_timing=not args.no_timing,
            timing_repeats=args.repeats,
            questions_path=args.questions,
        )
        write_retrieval_artifacts(
            args.output_dir,
            config=payload["config"],
            metrics=payload["metrics"],
            results=payload["results"],
            artifact_path=args.artifact_path,
        )
    except Exception as error:
        print(_sanitized_failure(error), file=sys.stderr)
        return 1
    _print_summary(args.output_dir, payload["metrics"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
