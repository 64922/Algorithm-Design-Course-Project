"""`recommend_trips` 独立严格输入/输出契约（Issue #17）。

该工具当前仍未在注册表启用：结果集的服务端绑定、归属与持久化协议待确认，
不得伪造成功；规划推荐服务 `app.planning.recommendation.recommend_trip_plan`
可被后续工具/编排直接调用。本模块保持 `extra="forbid"` 与最多三项去重。
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.planning.schemas import RecommendationPreferences, RecommendationResult
from app.tool_contract import ToolResult


def _unique_ids(values: list[uuid.UUID]) -> list[uuid.UUID]:
    if len(set(values)) != len(values):
        raise ValueError("ID 列表不能重复")
    return values


class RecommendTripsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    preferences: RecommendationPreferences | None = None


class RecommendTripsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID] = Field(default_factory=list, max_length=3)
    reasons: list[str] = Field(default_factory=list)
    recommendation: RecommendationResult | None = None

    @field_validator("option_ids")
    @classmethod
    def _unique_option_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)


class RecommendTripsOutput(ToolResult[RecommendTripsData]):
    pass


__all__ = [
    "RecommendTripsData",
    "RecommendTripsInput",
    "RecommendTripsOutput",
]
