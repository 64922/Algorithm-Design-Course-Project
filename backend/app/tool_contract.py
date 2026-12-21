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
ModelT = TypeVar("ModelT", bound=BaseModel)


class ToolResult(BaseModel, Generic[DataT]):
    """docs/tools.md 约定的统一工具结果信封。"""

    model_config = ConfigDict(extra="forbid")

    status: ToolStatus
    data: DataT | None = None
    error: ToolError | None = None
    missing_fields: list[str] = Field(default_factory=list)
    degraded: bool = False


def error_result(
    output_model: type[ModelT],
    status: ToolStatus,
    code: str,
    message: str,
    retryable: bool,
) -> ModelT:
    """构造统一失败信封，避免各服务重复拼装字段。"""

    return error_result_from(
        output_model,
        status,
        ToolError(code=code, message=message, retryable=retryable),
    )


def error_result_from(
    output_model: type[ModelT],
    status: ToolStatus,
    error: ToolError,
) -> ModelT:
    return output_model.model_validate(
        {
            "status": status,
            "data": None,
            "error": error,
            "missing_fields": [],
            "degraded": False,
        }
    )


__all__ = [
    "DataT",
    "ModelT",
    "ToolError",
    "ToolResult",
    "ToolStatus",
    "error_result",
    "error_result_from",
]
