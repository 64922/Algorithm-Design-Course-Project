"""实验环境、CUDA 显存峰值与模型设备信息采集。"""

from __future__ import annotations

import platform
import sys
from importlib import metadata
from typing import Any

_TRACKED_PACKAGES = ("numpy", "torch", "transformers", "sqlalchemy", "pydantic")


def collect_environment() -> dict[str, Any]:
    packages: dict[str, str | None] = {}
    for name in _TRACKED_PACKAGES:
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "packages": packages,
    }


def _torch_module() -> Any | None:
    try:
        import torch
    except Exception:
        return None
    return torch


def _cuda_devices(torch: Any | None) -> list[str]:
    if torch is None:
        return []
    try:
        if not bool(torch.cuda.is_available()):
            return []
        count = int(torch.cuda.device_count())
        return [str(torch.cuda.get_device_name(index)) for index in range(count)]
    except Exception:
        return []


def reset_cuda_peak() -> None:
    torch = _torch_module()
    if torch is None:
        return
    try:
        if bool(torch.cuda.is_available()):
            torch.cuda.reset_peak_memory_stats()
    except Exception:
        return


def memory_summary(measure_timing: bool) -> dict[str, Any]:
    if not measure_timing:
        return {
            "measurement_scope": "not_measured",
            "cuda_available": False,
            "cuda_devices": [],
            "cuda_peak_allocated_mb": None,
            "cuda_peak_reserved_mb": None,
        }
    torch = _torch_module()
    devices = _cuda_devices(torch)
    summary: dict[str, Any] = {
        "measurement_scope": "timed_phase_after_warmup",
        "cuda_available": bool(devices),
        "cuda_devices": devices,
        "cuda_peak_allocated_mb": None,
        "cuda_peak_reserved_mb": None,
    }
    if torch is not None and devices:
        try:
            summary["cuda_peak_allocated_mb"] = round(
                torch.cuda.max_memory_allocated() / 1024.0 / 1024.0, 1
            )
            summary["cuda_peak_reserved_mb"] = round(
                torch.cuda.max_memory_reserved() / 1024.0 / 1024.0, 1
            )
        except Exception:
            pass
    return summary


def model_summary(encoder: Any, reranker: Any) -> dict[str, Any]:
    return {
        "encoder_model_id": str(getattr(encoder, "model_id", "unknown")),
        "encoder_device": getattr(encoder, "device", None),
        "encoder_degraded_reason": getattr(encoder, "degraded_reason", None),
        "reranker_model_id": str(getattr(reranker, "model_id", "unknown")),
        "reranker_device": getattr(reranker, "device", None),
        "reranker_degraded_reason": getattr(reranker, "degraded_reason", None),
    }


__all__ = ["collect_environment", "memory_summary", "model_summary", "reset_cuda_peak"]
