"""Shared experiment-run artifact schema and readers for the laboratory.

The record shape aligns with docs/database.md experiment_runs fields:
experiment_group, config, metrics, artifact_path, created_at.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPERIMENT_RUN_SCHEMA_VERSION = "railmind-experiment-run-v1"
REQUIRED_FIELDS = (
    "schema_version",
    "experiment_id",
    "experiment_group",
    "name",
    "config",
    "metrics",
    "artifact_path",
    "created_at",
)
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


def _validate_relative_path(value: Any, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty relative path string")
    if value.startswith("/") or value.startswith("\\") or _DRIVE_PATTERN.match(value):
        raise ValueError(f"{field_name} must be relative: {value!r}")
    if "\\" in value:
        raise ValueError(f"{field_name} must use POSIX '/' separators: {value!r}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{field_name} contains invalid path segment: {value!r}")


def validate_experiment_run(record: Any) -> None:
    """Validate one unified experiment-run record; raise ValueError when malformed."""
    if not isinstance(record, dict):
        raise ValueError("experiment run record must be a JSON object")
    for field in REQUIRED_FIELDS:
        if field not in record:
            raise ValueError(f"experiment run record missing required field: {field}")
    if record["schema_version"] != EXPERIMENT_RUN_SCHEMA_VERSION:
        raise ValueError(
            f"unexpected experiment run schema_version: {record['schema_version']!r}"
        )
    for field in ("experiment_id", "experiment_group", "name"):
        value = record[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
    if not isinstance(record["config"], dict):
        raise ValueError("config must be a JSON object")
    if not isinstance(record["metrics"], dict):
        raise ValueError("metrics must be a JSON object")
    _validate_relative_path(record["artifact_path"], "artifact_path")
    created_at = record["created_at"]
    if not isinstance(created_at, str):
        raise ValueError("created_at must be an ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(created_at)
    except ValueError as exc:
        raise ValueError(f"created_at is not ISO 8601: {created_at!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError("created_at must include a timezone offset")
    artifact_files = record.get("artifact_files")
    if artifact_files is not None:
        if not isinstance(artifact_files, list):
            raise ValueError("artifact_files must be a list")
        for item in artifact_files:
            _validate_relative_path(item, "artifact_files[]")
    if "status" in record and not isinstance(record["status"], str):
        raise ValueError("status must be a string")


def build_experiment_run(
    *,
    experiment_id: str,
    experiment_group: str,
    name: str,
    config: dict[str, Any],
    metrics: dict[str, Any],
    artifact_path: str,
    created_at: str | None = None,
    status: str = "completed",
    description: str | None = None,
    artifact_files: list[str] | None = None,
) -> dict[str, Any]:
    """Build and validate a unified experiment-run record."""
    record: dict[str, Any] = {
        "schema_version": EXPERIMENT_RUN_SCHEMA_VERSION,
        "experiment_id": experiment_id,
        "experiment_group": experiment_group,
        "name": name,
        "config": config,
        "metrics": metrics,
        "artifact_path": artifact_path,
        "created_at": (
            created_at
            if created_at is not None
            else datetime.now(timezone.utc).isoformat(timespec="seconds")
        ),
        "status": status,
    }
    if description is not None:
        record["description"] = description
    if artifact_files is not None:
        record["artifact_files"] = list(artifact_files)
    validate_experiment_run(record)
    return record


def write_experiment_run(directory: str | Path, record: dict[str, Any]) -> Path:
    """Validate and write experiment_run.json inside an artifact directory."""
    validate_experiment_run(record)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "experiment_run.json"
    path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def read_experiment_run(source: str | Path) -> dict[str, Any]:
    """Read and validate experiment_run.json from a file path or artifact directory."""
    path = Path(source)
    if path.is_dir():
        path = path / "experiment_run.json"
    if not path.is_file():
        raise FileNotFoundError(f"experiment run record not found: {path}")
    record = json.loads(path.read_text(encoding="utf-8"))
    validate_experiment_run(record)
    return record


def read_experiment_runs(root: str | Path) -> list[dict[str, Any]]:
    """Discover and validate all unified experiment-run records below a root directory."""
    root_path = Path(root)
    if not root_path.is_dir():
        return []
    entries: list[tuple[str, str, str, dict[str, Any]]] = []
    for path in sorted(root_path.rglob("experiment_run.json")):
        record = read_experiment_run(path)
        entries.append(
            (
                str(record["created_at"]),
                str(record["experiment_id"]),
                path.relative_to(root_path).as_posix(),
                record,
            )
        )
    entries.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in entries]
