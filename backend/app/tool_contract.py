"""共享工具结果信封契约（docs/tools.md）。

铁路查询、知识检索与智能体工具共用同一组状态枚举、错误与结果信封，
避免重复定义造成鸭子类型适配与校验漂移。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field


class ToolStatus(StrEnum):
    SUCCESS = "SUCCESS"
    NO_RESULT = "NO_RESULT"
    NEEDS_INPUT = "NEEDS_INPUT"
    UNAVAILABLE = "UNAVAILABLE"
    CONFLICT = "CONFLICT"
    FAILED = "FAILED"


class ToolError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool


DataT = TypeVar("DataT")


class ToolResult(BaseModel, Generic[DataT]):
    """docs/tools.md 约定的统一工具结果信封。"""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus
    data: DataT | None = None
    error: ToolError | None = None
    missing_fields: list[str] = Field(default_factory=list)
    degraded: bool = False


__all__ = ["DataT", "ToolError", "ToolResult", "ToolStatus"]
