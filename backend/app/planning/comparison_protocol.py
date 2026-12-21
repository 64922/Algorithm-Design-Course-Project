"""画布内嵌方案对比协议：严格 Pydantic 模型，向后兼容可选 comparison。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.planning.enums import PreferenceProfile, RecommendationStatus, RecommendationTag
from app.planning.schemas import (
    ConditionMatch,
    RecommendationReason,
    RelaxationExplanation,
    ScoreBreakdown,
)
from app.railway.enums import DataSource, SeatType, TrainType


class ComparisonStation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_code: str
    name: str
    city: str


class ComparisonLeg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=2)
    candidate_id: uuid.UUID
    train_number: str
    train_type: TrainType
    origin_station: ComparisonStation
    destination_station: ComparisonStation
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seat_type: SeatType
    seat_type_name: str
    price_fen: int | None = Field(default=None, ge=0)
    availability: str
    remaining: int | None = Field(default=None, ge=0)
    source: DataSource
    queried_at: datetime

    @field_validator("departure_at", "arrival_at", "queried_at", mode="after")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("时间必须包含时区信息")
        return value.astimezone(UTC)


class ComparisonSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=4)
    origin_city: str
    destination_city: str
    departure_date: str
    legs: list[ComparisonLeg] = Field(min_length=1, max_length=2)


class ComparisonOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: uuid.UUID
    tags: list[RecommendationTag] = Field(default_factory=list)
    total_price_fen: int | None = Field(default=None, ge=0)
    per_passenger_total_fen: int | None = Field(default=None, ge=0)
    total_travel_minutes: int | None = Field(default=None, ge=0)
    transfer_count: int = Field(default=0, ge=0)
    comprehensive_score: float = Field(ge=0, le=100)
    profile_score: float = Field(ge=0, le=100)
    price_difference_fen: int = 0
    duration_difference_minutes: int = 0
    score_breakdowns: list[ScoreBreakdown] = Field(default_factory=list)
    reasons: list[RecommendationReason] = Field(default_factory=list)
    conditions: list[ConditionMatch] = Field(default_factory=list)
    segments: list[ComparisonSegment] = Field(default_factory=list)
    adoptable: bool = False
    unavailable_reason: str | None = None


class CanvasComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    plan_id: uuid.UUID
    revision: int = Field(ge=1)
    profile: PreferenceProfile
    status: RecommendationStatus
    feasible_count: int = Field(default=0, ge=0)
    pareto_option_ids: list[uuid.UUID] = Field(default_factory=list)
    options: list[ComparisonOption] = Field(default_factory=list, max_length=3)
    relaxation: RelaxationExplanation | None = None
    information_gaps: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    disclaimer: str
    source: DataSource
    queried_at: datetime
    expires_at: datetime
    adoptable: bool = False
    unavailable_reason: str | None = None

    @field_validator("queried_at", "expires_at", mode="after")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("时间必须包含时区信息")
        return value.astimezone(UTC)


__all__ = [
    "CanvasComparison",
    "ComparisonLeg",
    "ComparisonOption",
    "ComparisonSegment",
    "ComparisonStation",
]
