from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime
from typing import Generic, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.railway.enums import (
    AvailabilityStatus,
    DataSource,
    LocationKind,
    SeatType,
    ToolStatus,
    TrainType,
)

_TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class StoredStop(BaseModel):
    """经停 JSON 的单个有序站点；时刻使用业务日相对天数与当地 HH:MM。"""

    model_config = ConfigDict(extra="forbid")

    station_name: str = Field(min_length=1)
    station_code: str | None = None
    day_offset: int = Field(ge=0)
    arrival_time: str | None = None
    departure_time: str | None = None

    @model_validator(mode="after")
    def _validate_times(self) -> StoredStop:
        for field_name in ("arrival_time", "departure_time"):
            value = getattr(self, field_name)
            if value is not None and not _TIME_PATTERN.match(value):
                raise ValueError(f"{field_name} 必须是 HH:MM 格式")
        if self.arrival_time is None and self.departure_time is None:
            raise ValueError("经停站至少需要到达或出发时刻之一")
        return self


_STORED_STOPS_ADAPTER: TypeAdapter[list[StoredStop]] = TypeAdapter(list[StoredStop])


def validate_stored_stops(raw: object) -> list[StoredStop]:
    return _STORED_STOPS_ADAPTER.validate_python(raw)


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


class StationInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    station_code: str
    name: str
    city: str


class LocationMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: LocationKind
    city: str
    station: StationInfo | None = None
    stations: list[StationInfo] = Field(default_factory=list)
    canonical_query: str
    label: str


class ResolveStationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    city: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name 不能为空")
        return stripped

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("city 不能为空字符串")
        return stripped


class ResolveStationData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    city_filter: str | None
    match: LocationMatch | None = None
    candidates: list[LocationMatch] = Field(default_factory=list)
    source: DataSource
    queried_at: datetime


class ResolveStationOutput(ToolResult[ResolveStationData]):
    pass


class SeatOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seat_type: SeatType
    seat_type_name: str
    price_fen: int | None
    availability: AvailabilityStatus
    remaining: int | None
    required_passengers: int = Field(ge=1, le=5)


class Train(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID
    train_number: str
    train_type: TrainType
    train_type_name: str
    origin_station: StationInfo
    destination_station: StationInfo
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seats: list[SeatOffer] = Field(default_factory=list)
    source: DataSource
    queried_at: datetime


class SearchTrainsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str
    destination: str
    departure_date: date
    passenger_count: int = Field(ge=1, le=5)
    train_types: list[TrainType] | None = None
    seat_types: list[SeatType] | None = None
    departure_after: datetime | None = None
    arrival_before: datetime | None = None

    @field_validator("origin", "destination")
    @classmethod
    def _validate_location_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("出发地与目的地不能为空")
        return stripped

    @field_validator("passenger_count", mode="before")
    @classmethod
    def _reject_non_integer_passengers(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("passenger_count 必须是 1～5 的整数")
        return value

    @field_validator("departure_date", mode="before")
    @classmethod
    def _validate_departure_date(cls, value: object) -> date:
        if isinstance(value, datetime):
            raise ValueError("departure_date 必须是 YYYY-MM-DD 日期")
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not _DATE_PATTERN.match(stripped):
                raise ValueError("departure_date 必须是 YYYY-MM-DD 格式")
            try:
                return date.fromisoformat(stripped)
            except ValueError as error:
                raise ValueError("departure_date 不是合法日期") from error
        raise ValueError("departure_date 必须是 YYYY-MM-DD 格式")

    @field_validator("departure_after", "arrival_before")
    @classmethod
    def _validate_comparable_datetime(
        cls,
        value: datetime | None,
        info: ValidationInfo,
    ) -> datetime | None:
        if value is None:
            return None
        field_name = info.field_name
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                f"{field_name} 必须包含时区信息（例如 +08:00 或 Z），拒绝不可比较的本地时间"
            )
        return value.astimezone(UTC)


class SearchTrainsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    departure_date: str
    passenger_count: int
    items: list[Train] = Field(default_factory=list)
    location_candidates: list[LocationMatch] = Field(default_factory=list)
    source: DataSource
    queried_at: datetime


class SearchTrainsOutput(ToolResult[SearchTrainsData]):
    pass


class GetTrainDetailsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID


class TrainStop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(ge=1)
    station_name: str
    station_code: str | None = None
    day_offset: int = Field(ge=0)
    arrival_at: datetime | None = None
    departure_at: datetime | None = None


class TrainDetailsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    train: Train
    stops: list[TrainStop] | None = None
    source: DataSource
    queried_at: datetime


class GetTrainDetailsOutput(ToolResult[TrainDetailsData]):
    pass


class CheckAvailabilityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID
    seat_type: SeatType
    passenger_count: int = Field(ge=1, le=5)

    @field_validator("passenger_count", mode="before")
    @classmethod
    def _reject_non_integer_passengers(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("passenger_count 必须是 1～5 的整数")
        return value


class AvailabilityData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID
    train_number: str
    seat_type: SeatType
    seat_type_name: str
    passenger_count: int = Field(ge=1, le=5)
    price_fen: int | None
    remaining: int | None
    availability: AvailabilityStatus
    source: DataSource
    queried_at: datetime


class CheckAvailabilityOutput(ToolResult[AvailabilityData]):
    pass
