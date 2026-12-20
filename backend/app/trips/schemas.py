from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.core.time import SHANGHAI_TZ
from app.railway.enums import AvailabilityStatus, DataSource, LocationKind, SeatType, TrainType
from app.trips.enums import BudgetMode, TripStatus, TripType
from app.trips.primitives import (
    MAX_DISPLAY_NAME_LENGTH,
    MAX_TITLE_LENGTH,
    BudgetSpec,
    PassengerRecord,
    PassengerUpdate,
    PlanConstraints,
    PlanPreferences,
    SegmentConstraints,
    SegmentLocation,
    _require_aware_utc,
    _require_strict_int,
    _require_strict_optional_int,
    validate_display_name,
)

__all__ = [
    "MAX_DISPLAY_NAME_LENGTH",
    "MAX_TITLE_LENGTH",
    "BudgetSpec",
    "PassengerRecord",
    "PassengerUpdate",
    "PlanConstraints",
    "PlanLeg",
    "PlanPreferences",
    "PlanSegment",
    "SegmentConstraints",
    "SegmentLocation",
    "ServiceSnapshot",
    "StationSnapshot",
    "TripDraft",
    "TripPlan",
    "validate_display_name",
]

class StationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    station_code: str
    name: str
    city: str

    @field_validator("station_code")
    @classmethod
    def _validate_station_code(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("station_code 不能为空")
        return stripped.upper()

    @field_validator("name", "city")
    @classmethod
    def _validate_names(cls, value: str, info: ValidationInfo) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{info.field_name} 不能为空")
        return stripped


class ServiceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID
    train_number: str
    train_type: TrainType
    origin_station: StationSnapshot
    destination_station: StationSnapshot
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    remaining: int | None = Field(default=None, ge=0)
    availability: AvailabilityStatus
    queried_at: datetime

    @field_validator("train_number")
    @classmethod
    def _validate_train_number(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("train_number 不能为空")
        return stripped

    @field_validator("departure_at", "arrival_at", "queried_at", mode="after")
    @classmethod
    def _validate_datetimes(cls, value: datetime, info: ValidationInfo) -> datetime:
        normalized = _require_aware_utc(value, info.field_name or "datetime")
        assert normalized is not None
        return normalized

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def _validate_duration(cls, value: object) -> int:
        return _require_strict_int(value, "duration_minutes")

    @field_validator("remaining", mode="before")
    @classmethod
    def _validate_remaining(cls, value: object) -> int | None:
        return _require_strict_optional_int(value, "remaining")

    @model_validator(mode="after")
    def _validate_time_order(self) -> ServiceSnapshot:
        if self.arrival_at <= self.departure_at:
            raise ValueError("到达时间必须晚于出发时间")
        if self.origin_station.station_code == self.destination_station.station_code:
            raise ValueError("出发站与到达站不能相同")
        return self


class PlanLeg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID | None = None
    position: int
    service_snapshot: ServiceSnapshot
    seat_type: SeatType
    price_fen: int | None = Field(default=None, ge=0)
    source: DataSource

    @field_validator("position", mode="before")
    @classmethod
    def _validate_position_int(cls, value: object) -> int:
        return _require_strict_int(value, "position")

    @field_validator("position")
    @classmethod
    def _validate_position_range(cls, value: int) -> int:
        if not 1 <= value <= 2:
            raise ValueError("乘车区间位置必须在 1～2 之间")
        return value

    @field_validator("price_fen", mode="before")
    @classmethod
    def _validate_price(cls, value: object) -> int | None:
        return _require_strict_optional_int(value, "price_fen")


def _locations_equal(left: SegmentLocation, right: SegmentLocation) -> bool:
    if left.kind is not right.kind:
        return False
    if left.city != right.city:
        return False
    if left.kind is LocationKind.STATION:
        return left.station_code == right.station_code
    return True


def _station_matches_location(station: StationSnapshot, location: SegmentLocation) -> bool:
    if location.kind is LocationKind.CITY:
        return station.city == location.city
    return station.station_code == location.station_code


class PlanSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID | None = None
    position: int
    origin: SegmentLocation
    destination: SegmentLocation
    constraints: SegmentConstraints
    legs: list[PlanLeg] = Field(default_factory=list)

    @field_validator("position", mode="before")
    @classmethod
    def _validate_position_int(cls, value: object) -> int:
        return _require_strict_int(value, "position")

    @field_validator("position")
    @classmethod
    def _validate_position_range(cls, value: int) -> int:
        if not 1 <= value <= 4:
            raise ValueError("行程段位置必须在 1～4 之间")
        return value

    @model_validator(mode="after")
    def _validate_segment(self) -> PlanSegment:
        if _locations_equal(self.origin, self.destination):
            raise ValueError("行程段出发地与目的地不能相同")
        if len(self.legs) > 2:
            raise ValueError("每段最多两个乘车区间")
        positions = [leg.position for leg in self.legs]
        if positions != list(range(1, len(self.legs) + 1)):
            raise ValueError("乘车区间位置必须从 1 开始连续有序")
        if not self.legs:
            return self
        first = self.legs[0]
        last = self.legs[-1]
        if not _station_matches_location(first.service_snapshot.origin_station, self.origin):
            raise ValueError("首个乘车区间出发站与行程段出发站点不匹配")
        if not _station_matches_location(
            last.service_snapshot.destination_station, self.destination
        ):
            raise ValueError("末个乘车区间到达站与行程段目的站点不匹配")
        if len(self.legs) == 2:
            inbound, outbound = self.legs
            if (
                inbound.service_snapshot.destination_station.station_code
                != outbound.service_snapshot.origin_station.station_code
            ):
                raise ValueError("换乘必须为同一车站，不能使用同城其他车站")
            if (
                inbound.service_snapshot.arrival_at
                > outbound.service_snapshot.departure_at
            ):
                raise ValueError("乘车区间时间顺序非法：前一区间到达晚于后一区间出发")
        local_date = first.service_snapshot.departure_at.astimezone(SHANGHAI_TZ).date()
        if local_date != self.constraints.departure_date:
            raise ValueError("首个乘车区间出发日期与行程段出发日期不一致")
        return self


def _validate_plan_structure(trip_type: TripType, segments: list[PlanSegment]) -> None:
    if not 1 <= len(segments) <= 4:
        raise ValueError("行程计划必须包含 1～4 个行程段")
    positions = [segment.position for segment in segments]
    if positions != list(range(1, len(segments) + 1)):
        raise ValueError("行程段位置必须从 1 开始连续有序")
    for current, following in zip(segments, segments[1:], strict=False):
        if current.destination.city != following.origin.city:
            raise ValueError("相邻行程段地点不衔接")
    if trip_type is TripType.ROUND_TRIP:
        if len(segments) != 2:
            raise ValueError("往返计划必须包含去程与返程两个行程段")
        outbound, inbound = segments
        if (
            inbound.origin.city != outbound.destination.city
            or inbound.destination.city != outbound.origin.city
        ):
            raise ValueError("往返计划返程起讫点必须与去程相反")
        if (
            outbound.origin.kind is LocationKind.STATION
            and inbound.destination.kind is LocationKind.STATION
            and outbound.origin.station_code != inbound.destination.station_code
        ):
            raise ValueError("往返计划返程终点必须回到去程出发站")
    for current, following in zip(segments, segments[1:], strict=False):
        if not current.legs or not following.legs:
            continue
        previous_arrival = current.legs[-1].service_snapshot.arrival_at
        next_departure = following.legs[0].service_snapshot.departure_at
        if next_departure < previous_arrival:
            raise ValueError("相邻行程段跨日时间顺序非法：后段早于前段到达")
        stay_minutes = current.constraints.min_stay_minutes
        if stay_minutes is not None and next_departure < previous_arrival + timedelta(
            minutes=stay_minutes
        ):
            raise ValueError("相邻行程段未满足最短主动停留时间")


def _validate_budgets(
    hard_budget: BudgetSpec | None,
    preferred_budget: BudgetSpec | None,
    segment_count: int,
) -> None:
    if hard_budget is not None:
        if hard_budget.mode is not BudgetMode.HARD:
            raise ValueError("硬预算 mode 必须为 HARD")
        if (
            hard_budget.segment_position is not None
            and hard_budget.segment_position > segment_count
        ):
            raise ValueError("硬预算指定的行程段位置超出计划范围")
    if preferred_budget is not None:
        if preferred_budget.mode is not BudgetMode.PREFERRED:
            raise ValueError("偏好预算 mode 必须为 PREFERRED")
        if (
            preferred_budget.segment_position is not None
            and preferred_budget.segment_position > segment_count
        ):
            raise ValueError("偏好预算指定的行程段位置超出计划范围")


class TripDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    trip_type: TripType
    status: TripStatus = TripStatus.DRAFT
    passenger_ids: list[uuid.UUID]
    segments: list[PlanSegment]
    hard_budget: BudgetSpec | None = None
    preferred_budget: BudgetSpec | None = None
    constraints: PlanConstraints = Field(default_factory=PlanConstraints)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("标题不能为空")
        if len(stripped) > MAX_TITLE_LENGTH:
            raise ValueError(f"标题不能超过 {MAX_TITLE_LENGTH} 个字符")
        return stripped

    @field_validator("passenger_ids")
    @classmethod
    def _validate_passengers(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if not 1 <= len(value) <= 5:
            raise ValueError("出行计划必须包含 1～5 名乘车人")
        if len(set(value)) != len(value):
            raise ValueError("乘车人不能重复")
        return value

    @model_validator(mode="after")
    def _validate_plan(self) -> TripDraft:
        _validate_plan_structure(self.trip_type, self.segments)
        _validate_budgets(self.hard_budget, self.preferred_budget, len(self.segments))
        return self


class TripPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    trip_type: TripType
    status: TripStatus
    passengers: list[PassengerRecord]
    segments: list[PlanSegment]
    hard_budget: BudgetSpec | None = None
    preferred_budget: BudgetSpec | None = None
    constraints: PlanConstraints = Field(default_factory=PlanConstraints)
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("标题不能为空")
        if len(stripped) > MAX_TITLE_LENGTH:
            raise ValueError(f"标题不能超过 {MAX_TITLE_LENGTH} 个字符")
        return stripped

    @field_validator("passengers")
    @classmethod
    def _validate_passengers(cls, value: list[PassengerRecord]) -> list[PassengerRecord]:
        if not 1 <= len(value) <= 5:
            raise ValueError("出行计划必须包含 1～5 名乘车人")
        ids = [item.id for item in value]
        if len(set(ids)) != len(ids):
            raise ValueError("乘车人不能重复")
        return value

    @field_validator("created_at", "updated_at", mode="after")
    @classmethod
    def _validate_timestamps(cls, value: datetime, info: ValidationInfo) -> datetime:
        normalized = _require_aware_utc(value, info.field_name or "datetime")
        assert normalized is not None
        return normalized

    @model_validator(mode="after")
    def _validate_plan(self) -> TripPlan:
        _validate_plan_structure(self.trip_type, self.segments)
        _validate_budgets(self.hard_budget, self.preferred_budget, len(self.segments))
        return self