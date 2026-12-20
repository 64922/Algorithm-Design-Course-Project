"""智能体边界校验共用小辅助。"""

from __future__ import annotations

import uuid


def parse_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


__all__ = ["parse_uuid"]
