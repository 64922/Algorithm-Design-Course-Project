"""E1 编排入口：复用共享联合训练/评估执行路径，输入仅为当前句。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from e1.config import DEFAULT_BASE_MODEL, DEFAULT_EPOCHS, DEFAULT_SEED
from e1.profile import ARTIFACT_FILES, TRAINING_ARTIFACT_FILES, E1Profile
from e1.runner import REPO_ROOT, run_profile_experiment

__all__ = [
    "ARTIFACT_FILES",
    "TRAINING_ARTIFACT_FILES",
    "REPO_ROOT",
    "run_e1_experiment",
]


def run_e1_experiment(
    processed_dir: str | Path,
    output_dir: str | Path,
    *,
    model_dir: str | Path | None = None,
    seed: int = DEFAULT_SEED,
    config: dict[str, Any] | None = None,
    model_name: str = DEFAULT_BASE_MODEL,
    epochs: int = DEFAULT_EPOCHS,
    device: str | None = None,
    project_root: str | Path = REPO_ROOT,
    invocation: str | None = None,
    created_at: str | None = None,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    """端到端运行 E1，写入产物、模型产物及可选报告。"""
    return run_profile_experiment(
        E1Profile(),
        processed_dir,
        output_dir,
        model_dir=model_dir,
        seed=seed,
        config=config,
        model_name=model_name,
        epochs=epochs,
        device=device,
        project_root=project_root,
        invocation=invocation,
        created_at=created_at,
        report_path=report_path,
    )
