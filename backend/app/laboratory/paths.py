"""实验室文件读取共用路径约束：仅允许产物根目录内的子路径。"""

from __future__ import annotations

from pathlib import Path


def safe_child(root: Path, path: Path) -> Path | None:
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return resolved


__all__ = ["safe_child"]
