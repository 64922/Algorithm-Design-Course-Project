"""只读实验产物目录解析：统一 experiment_run.json 列表、详情与反例。"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from pydantic import JsonValue

from app.laboratory.experiment_counterexamples import build_counterexample_page
from app.laboratory.paths import safe_child
from app.laboratory.schemas import (
    ExperimentDetail,
    ExperimentDiagnostic,
    ExperimentListResponse,
    ExperimentResources,
    ExperimentSummary,
)

EXPERIMENT_RUN_SCHEMA_VERSION = "railmind-experiment-run-v1"
_REQUIRED_FIELDS = (
    "schema_version",
    "experiment_id",
    "experiment_group",
    "name",
    "config",
    "metrics",
    "artifact_path",
    "created_at",
)
_EXPECTED_IDS: tuple[tuple[str, str], ...] = (
    ("nlp-e0", "E0"),
    ("nlp-e1", "E1"),
    ("nlp-e2", "E2"),
    ("nlp-e3", "E3"),
    ("rag-r0-r3", "R0~R3"),
    ("planning-p0", "P0"),
    ("planning-p1", "P1"),
    ("planning-p2", "P2"),
)
_LABELS = dict(_EXPECTED_IDS)
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")
_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")
_EMBEDDED_ABSOLUTE_PATH = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:[A-Za-z]:[\\/]|\\\\[^\s\\/]+\\[^\s\\/]+)"
    r"[^\s\"'<>|，。；：、）)\]]*"
)
_SENSITIVE_KEY = re.compile(r"(api_?key|secret|password|authorization|credential)", re.I)
_PATH_REDACTION = "[绝对路径已隐藏]"


class ExperimentArtifactInvalid(ValueError):
    """实验产物存在但内容损坏，无法返回详情。"""


def _valid_relative_path(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if value.startswith(("/", "\\")) or _DRIVE_PATTERN.match(value) or "\\" in value:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def _validate_record(record: Any) -> None:
    if not isinstance(record, dict):
        raise ValueError("record")
    for field in _REQUIRED_FIELDS:
        if field not in record:
            raise ValueError("required")
    if record["schema_version"] != EXPERIMENT_RUN_SCHEMA_VERSION:
        raise ValueError("schema")
    for field in ("experiment_id", "experiment_group", "name"):
        if not isinstance(record[field], str) or not record[field].strip():
            raise ValueError("string")
    if not isinstance(record["config"], dict) or not isinstance(record["metrics"], dict):
        raise ValueError("object")
    if not _valid_relative_path(record["artifact_path"]):
        raise ValueError("path")
    created_at = record["created_at"]
    if not isinstance(created_at, str):
        raise ValueError("created_at")
    try:
        parsed = datetime.fromisoformat(created_at)
    except ValueError as error:
        raise ValueError("created_at") from error
    if parsed.tzinfo is None:
        raise ValueError("created_at")
    files = record.get("artifact_files")
    if files is not None and (
        not isinstance(files, list) or not all(_valid_relative_path(item) for item in files)
    ):
        raise ValueError("artifact_files")
    if "status" in record and not isinstance(record["status"], str):
        raise ValueError("status")


def _sanitize(value: Any, depth: int = 0) -> JsonValue:
    if depth > 10:
        return None
    if value is None or isinstance(value, (str, bool, int)):
        if isinstance(value, str):
            if _ABSOLUTE_PATH.match(value):
                return _PATH_REDACTION
            if _EMBEDDED_ABSOLUTE_PATH.search(value):
                return _EMBEDDED_ABSOLUTE_PATH.sub(_PATH_REDACTION, value)
        return cast(JsonValue, value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [_sanitize(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _sanitize(item, depth + 1)
            for key, item in value.items()
            if not _SENSITIVE_KEY.search(str(key))
        }
    return str(value)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return int(value)


def _denominators(record: dict[str, Any]) -> dict[str, int | float]:
    metrics = record["metrics"]
    group = str(record["experiment_group"]).strip().lower()
    result: dict[str, int | float] = {}
    if group == "rag":
        splits = metrics.get("splits")
        source = splits.get("all") if isinstance(splits, dict) else None
        if not isinstance(source, dict):
            source = metrics
        for key in ("question_count", "answerable_count", "no_evidence_count"):
            value = source.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                result[key] = value
        return result
    if group == "nlp":
        for key in (
            "sample_count",
            "evaluated_sample_count",
            "intent_eval_sample_count",
            "source_sample_count",
        ):
            value = _int_or_none(metrics.get(key))
            if value is not None:
                result[key] = value
        return result
    for key, value in metrics.items():
        if isinstance(value, int) and not isinstance(value, bool) and (
            key.endswith("_count") or key in {"sample_count", "scenario_count"}
        ):
            result[key] = value
    return result


def _sample_count(record: dict[str, Any]) -> int | None:
    metrics = record["metrics"]
    denominators = _denominators(record)
    for key in ("sample_count", "question_count", "evaluated_sample_count", "scenario_count"):
        value = _int_or_none(metrics.get(key)) or _int_or_none(denominators.get(key))
        if value is not None:
            return value
    for key in ("sample_count", "question_count", "scenario_count"):
        if key in denominators:
            return int(denominators[key])
    return None


def _version(record: dict[str, Any]) -> str | None:
    config = record["config"]
    for key in ("model_version", "experiment_schema_version", "schema_version"):
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    base_model = config.get("base_model")
    if isinstance(base_model, dict):
        for key in ("name", "model_version"):
            value = base_model.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    schema = record.get("schema_version")
    return schema if isinstance(schema, str) else None


def _resources(record: dict[str, Any]) -> ExperimentResources:
    metrics = record["metrics"]
    config = record["config"]
    latency = metrics.get("latency")
    if latency is None:
        latency = metrics.get("latency_ms")
    return ExperimentResources(
        latency=_sanitize(latency),
        memory=_sanitize(metrics.get("memory")),
        models=_sanitize(metrics.get("models")),
        environment=_sanitize(config.get("environment")),
    )


def _summary(record: dict[str, Any]) -> ExperimentSummary:
    experiment_id = str(record["experiment_id"])
    files = record.get("artifact_files")
    return ExperimentSummary(
        experiment_id=experiment_id,
        experiment_group=str(record["experiment_group"]),
        label=_LABELS.get(experiment_id, experiment_id),
        name=str(record["name"]),
        description=(
            record.get("description")
            if isinstance(record.get("description"), str)
            else None
        ),
        status=str(record.get("status") or "completed"),
        schema_version=str(record["schema_version"]),
        created_at=str(record["created_at"]),
        artifact_path=str(record["artifact_path"]),
        artifact_files=[str(item) for item in files] if isinstance(files, list) else [],
        version=_version(record),
        seed=_int_or_none(record["config"].get("seed")),
        sample_count=_sample_count(record),
        denominators=_denominators(record),
        config=cast(dict[str, JsonValue], _sanitize(record["config"])),
        metrics=cast(dict[str, JsonValue], _sanitize(record["metrics"])),
        resources=_resources(record),
    )


def _discover(
    root: Path,
) -> tuple[list[tuple[dict[str, Any], Path]], list[ExperimentDiagnostic], dict[str, Path]]:
    diagnostics: list[ExperimentDiagnostic] = []
    if not root.is_dir():
        diagnostics.append(
            ExperimentDiagnostic(
                code="ROOT_MISSING",
                message="实验产物目录不存在，尚无可用实验结果",
            )
        )
        return [], diagnostics, {}
    valid: list[tuple[dict[str, Any], Path]] = []
    corrupt_ids: dict[str, Path] = {}
    seen: set[str] = set()
    for path in sorted(root.rglob("experiment_run.json")):
        resolved = safe_child(root, path)
        if resolved is None or not resolved.is_file():
            diagnostics.append(
                ExperimentDiagnostic(
                    code="INVALID_ARTIFACT",
                    path=None,
                    message="实验记录路径越界，已忽略",
                )
            )
            continue
        relative = resolved.relative_to(root.resolve()).as_posix()
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            diagnostics.append(
                ExperimentDiagnostic(
                    code="INVALID_ARTIFACT",
                    path=relative,
                    message="experiment_run.json 无法读取或不是合法 JSON",
                )
            )
            continue
        raw_id = raw.get("experiment_id") if isinstance(raw, dict) else None
        try:
            _validate_record(raw)
        except ValueError:
            if isinstance(raw_id, str) and raw_id.strip():
                corrupt_ids.setdefault(raw_id.strip(), resolved)
            diagnostics.append(
                ExperimentDiagnostic(
                    code="INVALID_ARTIFACT",
                    path=relative,
                    experiment_id=(
                        raw_id.strip()
                        if isinstance(raw_id, str) and raw_id.strip()
                        else None
                    ),
                    message="实验记录不满足统一 schema 或路径不合法",
                )
            )
            continue
        assert isinstance(raw, dict)
        experiment_id = str(raw["experiment_id"])
        if experiment_id in seen:
            diagnostics.append(
                ExperimentDiagnostic(
                    code="DUPLICATE_EXPERIMENT_ID",
                    path=relative,
                    experiment_id=experiment_id,
                    message="存在重复实验 ID，保留最新记录之外的重复项已忽略",
                )
            )
            continue
        seen.add(experiment_id)
        valid.append((raw, resolved))
    valid.sort(
        key=lambda item: (
            str(item[0]["created_at"]),
            str(item[0]["experiment_id"]),
        ),
        reverse=True,
    )
    for expected_id, _label in _EXPECTED_IDS:
        if expected_id not in seen:
            diagnostics.append(
                ExperimentDiagnostic(
                    code="EXPECTED_ARTIFACT_NOT_FOUND",
                    experiment_id=expected_id,
                    message="未找到对应实验产物（缺少 experiment_run.json）",
                )
            )
    return valid, diagnostics, corrupt_ids


def list_experiments(root: Path) -> ExperimentListResponse:
    valid, diagnostics, _corrupt = _discover(root)
    return ExperimentListResponse(
        items=[_summary(record) for record, _path in valid],
        diagnostics=diagnostics,
    )




def get_experiment(
    root: Path, experiment_id: str, *, limit: int, offset: int
) -> ExperimentDetail | None:
    valid, _diagnostics, corrupt_ids = _discover(root)
    for record, path in valid:
        if str(record["experiment_id"]) == experiment_id:
            summary = _summary(record)
            return ExperimentDetail(
                **summary.model_dump(),
                counterexamples=build_counterexample_page(
                    record, path, root, limit=limit, offset=offset
                ),
            )
    if experiment_id in corrupt_ids:
        raise ExperimentArtifactInvalid("实验产物数据损坏，无法读取")
    return None


__all__ = [
    "EXPERIMENT_RUN_SCHEMA_VERSION",
    "ExperimentArtifactInvalid",
    "get_experiment",
    "list_experiments",
]