"""RAG R0～R3 实验产物写入与实验室只读加载器（复用统一 experiment_run schema）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from experiments.experiment_artifacts import (
    build_experiment_run,
    read_experiment_run,
    validate_experiment_run,
    write_experiment_run,
)

RETRIEVAL_EXPERIMENT_SCHEMA_VERSION = "railmind-rag-r0-r3-v1"
RETRIEVAL_EXPERIMENT_ID = "rag-r0-r3"
RETRIEVAL_EXPERIMENT_GROUP = "rag"
ARTIFACT_FILES = (
    "config.json",
    "experiment_run.json",
    "metrics.json",
    "results.json",
)
_REQUIRED_CONFIG_KEYS = (
    "experiment_schema_version",
    "questions",
    "corpus",
    "retrieval",
    "scoring",
    "protocol",
    "environment",
    "timing",
)
_REQUIRED_METRIC_KEYS = (
    "question_count",
    "category_counts",
    "split_counts",
    "splits",
    "failures",
    "latency_ms",
    "memory",
    "models",
)


class RetrievalArtifactValidationError(ValueError):
    """RAG 检索实验产物不满足统一 schema 或检索配置/指标契约。"""


def validate_retrieval_record(record: Any) -> None:
    try:
        validate_experiment_run(record)
    except ValueError as error:
        raise RetrievalArtifactValidationError(str(error)) from error
    if record["experiment_id"] != RETRIEVAL_EXPERIMENT_ID:
        raise RetrievalArtifactValidationError("experiment_id 必须为 rag-r0-r3")
    if record["experiment_group"] != RETRIEVAL_EXPERIMENT_GROUP:
        raise RetrievalArtifactValidationError("experiment_group 必须为 rag")
    config = record["config"]
    if config.get("experiment_schema_version") != RETRIEVAL_EXPERIMENT_SCHEMA_VERSION:
        raise RetrievalArtifactValidationError("config.experiment_schema_version 不匹配")
    for key in _REQUIRED_CONFIG_KEYS:
        if key not in config:
            raise RetrievalArtifactValidationError(f"config 缺少字段：{key}")
    metrics = record["metrics"]
    for key in _REQUIRED_METRIC_KEYS:
        if key not in metrics:
            raise RetrievalArtifactValidationError(f"metrics 缺少字段：{key}")
    if not isinstance(metrics["splits"], dict):
        raise RetrievalArtifactValidationError("metrics.splits 必须是对象")
    for split in ("all", "calibration", "final"):
        if split not in metrics["splits"]:
            raise RetrievalArtifactValidationError(f"metrics.splits 缺少 {split}")


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_retrieval_artifacts(
    output_dir: str | Path,
    *,
    config: dict[str, Any],
    metrics: dict[str, Any],
    results: dict[str, Any],
    artifact_path: str,
    created_at: str | None = None,
    status: str = "completed",
    description: str | None = None,
) -> dict[str, Any]:
    """校验并写出 config/metrics/results 与统一 experiment_run.json。"""

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    record = build_experiment_run(
        experiment_id=RETRIEVAL_EXPERIMENT_ID,
        experiment_group=RETRIEVAL_EXPERIMENT_GROUP,
        name="R0～R3 铁路知识检索对照实验",
        config=config,
        metrics=metrics,
        artifact_path=artifact_path,
        created_at=created_at,
        status=status,
        description=description,
        artifact_files=list(ARTIFACT_FILES),
    )
    validate_retrieval_record(record)
    _write_json(directory / "config.json", config)
    _write_json(directory / "metrics.json", metrics)
    _write_json(directory / "results.json", results)
    write_experiment_run(directory, record)
    return record


def load_retrieval_experiment(source: str | Path) -> dict[str, Any]:
    """只读加载并校验 RAG 检索实验的配置、指标与逐题结果。"""

    path = Path(source)
    directory = path if path.is_dir() else path.parent
    try:
        record = read_experiment_run(path)
    except (ValueError, FileNotFoundError) as error:
        raise RetrievalArtifactValidationError(f"实验记录无法读取或校验失败：{error}") from error
    validate_retrieval_record(record)
    artifact_files = record.get("artifact_files", [])
    results_path = directory / "results.json"
    if "results.json" in artifact_files or results_path.is_file():
        if not results_path.is_file():
            raise FileNotFoundError(f"缺少检索实验结果文件：{results_path}")
        results = json.loads(results_path.read_text(encoding="utf-8"))
        if (
            not isinstance(results, dict)
            or results.get("schema_version") != RETRIEVAL_EXPERIMENT_SCHEMA_VERSION
            or not isinstance(results.get("question_results"), list)
        ):
            raise RetrievalArtifactValidationError("results.json schema 不合法")
    else:
        results = None
    return {
        "record": record,
        "config": record["config"],
        "metrics": record["metrics"],
        "results": results,
    }


__all__ = [
    "ARTIFACT_FILES",
    "RETRIEVAL_EXPERIMENT_GROUP",
    "RETRIEVAL_EXPERIMENT_ID",
    "RETRIEVAL_EXPERIMENT_SCHEMA_VERSION",
    "RetrievalArtifactValidationError",
    "load_retrieval_experiment",
    "validate_retrieval_record",
    "write_retrieval_artifacts",
]
