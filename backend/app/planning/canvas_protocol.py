"""????????????????"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.planning.comparison_protocol import CanvasComparison
from app.planning.schemas import ConstraintIssue, SearchGap, SearchScope
from app.railway.enums import DataSource, LocationKind, SeatType, TrainType
from app.railway.schemas import TrainStop
from app.trips.enums import BudgetScope, TripStatus, TripType
from app.trips.schemas import PassengerRecord, PlanConstraints, SegmentConstraints

StopsLookup = Callable[[uuid.UUID], list[TrainStop] | None]
CANVAS_DISCLAIMER = (
    "结果仅基于已查范围与 LOCAL_SIMULATED 本地模拟数据，不代表实时余票或开行承诺；"
    "未覆盖路线不做不可行断言，不宣称全网最优。"
)
CANVAS_ONLINE_DISCLAIMER = (
    "结果仅基于已查范围与 ONLINE_JISU 在线查询数据，存在查询时效性，"
    "余票与开行状态以铁路官方为准；缺失或未返回的站码、经停、价格与余票保持未知"
    "（null），不编造；未覆盖路线不做不可行断言，不宣称全网最优。"
)


class CanvasBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_fen: int = Field(ge=0)
    scope: BudgetScope
    segment_position: int | None = None

    @field_validator("segment_position")
    @classmethod
    def _validate_segment_position(cls, value: int | None) -> int | None:
        if value is not None and not 1 <= value <= 4:
            raise ValueError("segment_position 必须在 1～4 之间")
        return value


class CanvasLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: LocationKind
    city: str
    station_code: str | None = None
    station_name: str | None = None


class CanvasStation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_code: str
    name: str
    city: str


class CanvasLeg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=2)
    candidate_id: uuid.UUID
    train_number: str
    train_type: TrainType
    origin_station: CanvasStation
    destination_station: CanvasStation
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seat_type: SeatType
    seat_type_name: str
    price_fen: int | None = None
    availability: str
    remaining: int | None = None
    source: DataSource
    queried_at: datetime
    stops: list[TrainStop] | None = None

    @field_validator("departure_at", "arrival_at", "queried_at", mode="after")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("时间必须包含时区信息")
        return value.astimezone(UTC)


class CanvasOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: uuid.UUID
    total_price_fen: int | None = None
    total_travel_minutes: int | None = None
    transfer_count: int = Field(default=0, ge=0)
    tags: list[str] = Field(default_factory=list)


class CanvasSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int = Field(ge=1, le=4)
    origin: CanvasLocation
    destination: CanvasLocation
    departure_date: str
    constraints: SegmentConstraints
    legs: list[CanvasLeg] = Field(default_factory=list)
    options: list[CanvasOption] = Field(default_factory=list)
    cost_fen: int | None = None


class CanvasData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    revision: int = Field(ge=1)
    title: str
    trip_type: TripType
    status: TripStatus
    passengers: list[PassengerRecord]
    hard_budget: CanvasBudget | None = None
    preferred_budget: CanvasBudget | None = None
    constraints: PlanConstraints = Field(default_factory=PlanConstraints)
    segments: list[CanvasSegment]
    total_price_fen: int | None = None
    per_passenger_fen: int | None = None
    total_travel_minutes: int | None = None
    budget_difference_fen: int | None = None
    source: DataSource
    queried_at: datetime
    coverage_note: str
    disclaimer: str
    conflicts: list[ConstraintIssue] = Field(default_factory=list)
    pending: list[ConstraintIssue] = Field(default_factory=list)
    coverage_gaps: list[SearchGap] = Field(default_factory=list)
    recommended_option_ids: list[uuid.UUID] = Field(default_factory=list)
    selected_option_id: uuid.UUID | None = None
    result_set_id: uuid.UUID | None = None
    search_scope: SearchScope | None = None
    comparison: CanvasComparison | None = None

    @field_validator("queried_at", mode="after")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("queried_at 必须包含时区信息")
        return value.astimezone(UTC)


def result_set_id_for(plan_id: uuid.UUID, revision: int) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"railmind:planning:{plan_id}:{revision}"
    )


__all__ = [
    "CANVAS_DISCLAIMER",
    "CANVAS_ONLINE_DISCLAIMER",
    "CanvasBudget",
    "CanvasComparison",
    "CanvasData",
    "CanvasLeg",
    "CanvasLocation",
    "CanvasOption",
    "CanvasSegment",
    "CanvasStation",
    "StopsLookup",
    "result_set_id_for",
]
