"""`compare_trips` 独立严格输入/输出契约（W09 #25 启用扩展字段）。"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.planning.comparison_protocol import CanvasComparison
from app.planning.schemas import RecommendedOption
from app.tool_contract import ToolResult


def _unique_ids(values: list[uuid.UUID]) -> list[uuid.UUID]:
    if len(set(values)) != len(values):
        raise ValueError("ID 列表不能重复")
    return values


class CompareTripsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID] = Field(min_length=2)

    @field_validator("option_ids")
    @classmethod
    def _unique_option_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)


class CompareTripsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID]
    price_differences_fen: list[int | None] = Field(default_factory=list)
    duration_differences_minutes: list[int | None] = Field(default_factory=list)
    options: list[RecommendedOption] = Field(default_factory=list)
    comparison: CanvasComparison | None = None
    available_for_adoption: bool = False
    unavailable_reason: str | None = None


class CompareTripsOutput(ToolResult[CompareTripsData]):
    pass


__all__ = [
    "CompareTripsData",
    "CompareTripsInput",
    "CompareTripsOutput",
]
