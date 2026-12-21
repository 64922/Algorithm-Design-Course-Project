"""E1 运行时辅助：设备与环境、JSON 读写、过滤与指标汇总。"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

import torch
from e0.evaluation import (
    attach_evaluation_metadata,
    build_error_cases,
    evaluate_predictions,
    summarize_errors,
)

from e1.config import METRICS_SCHEMA_VERSION

_TRACKED_PACKAGES = (
    "torch",
    "transformers",
    "huggingface-hub",
    "tokenizers",
    "safetensors",
    "numpy",
    "scikit-learn",
    "scipy",
    "joblib",
)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(
                json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )


def resolve_device(name: str) -> torch.device:
    value = str(name or "auto").lower()
    if value == "cpu":
        return torch.device("cpu")
    if value == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA device requested but torch.cuda.is_available() is False")
        return torch.device("cuda")
    if value == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    raise ValueError(f"unsupported device: {name!r}")


def _nvidia_smi_driver_version() -> str | None:
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return lines[0] if lines else None


def collect_environment(device: torch.device, *, amp_used: bool) -> dict[str, Any]:
    packages: dict[str, str | None] = {}
    for name in _TRACKED_PACKAGES:
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    cuda_available = bool(torch.cuda.is_available())
    gpu_name = None
    gpu_memory_mb = None
    driver_version = None
    if device.type == "cuda":
        params = torch.cuda.get_device_properties(device)
        gpu_name = params.name
        gpu_memory_mb = round(params.total_memory / (1024 * 1024), 3)
        driver_version = _nvidia_smi_driver_version()
    cudnn_version = None
    if cuda_available:
        try:
            cudnn_version = torch.backends.cudnn.version()
        except Exception:
            cudnn_version = None
    return {
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "packages": packages,
        "torch_cuda_available": cuda_available,
        "cuda_version": torch.version.cuda,
        "cudnn_version": cudnn_version,
        "nvidia_driver_version": driver_version,
        "gpu_name": gpu_name,
        "gpu_total_memory_mb": gpu_memory_mb,
        "device": str(device),
        "device_type": device.type,
        "amp_used": bool(amp_used),
        "offline_env_hf_hub_offline": True,
    }


def filter_evaluated_records(
    records: Sequence[dict[str, Any]], quarantine: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    quarantined_ids = {entry.get("sample_id") for entry in quarantine}
    return [record for record in records if record.get("sample_id") not in quarantined_ids]


def relative_display(path: Path, project_root: Path) -> str:
    logical_candidate = path if path.is_absolute() else project_root / path
    try:
        return logical_candidate.relative_to(project_root).as_posix()
    except ValueError:
        pass
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def segment_metrics(
    records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    split: str,
    grouping_config: dict[str, Any],
    source_count: int,
    quarantine_count: int,
    alignment_issue_count: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    enriched = attach_evaluation_metadata(
        records, predictions, split=split, grouping_config=grouping_config
    )
    metrics = evaluate_predictions(records, enriched, grouping_config)
    error_cases = build_error_cases(enriched)
    metrics["error_summary"] = summarize_errors(error_cases, enriched)
    metrics["schema_version"] = METRICS_SCHEMA_VERSION
    metrics["source_sample_count"] = int(source_count)
    metrics["evaluated_sample_count"] = len(records)
    metrics["quarantined_sample_count"] = int(quarantine_count)
    metrics["overlong_quarantined_count"] = int(quarantine_count)
    metrics["alignment_issue_count"] = int(alignment_issue_count)
    return enriched, error_cases, metrics
