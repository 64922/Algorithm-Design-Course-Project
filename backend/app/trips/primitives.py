from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.railway.enums import LocationKind, SeatType, TrainType
from app.trips.enums import BudgetMode, BudgetScope

MAX_DISPLAY_NAME_LENGTH = 64
MAX_TITLE_LENGTH = 200
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_display_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("display_name 必须是文本")
    stripped = value.strip()
    if not stripped:
        raise ValueError("display_name 不能为空或仅包含空白")
    if len(stripped) > MAX_DISPLAY_NAME_LENGTH:
        raise ValueError(f"display_name 不能超过 {MAX_DISPLAY_NAME_LENGTH} 个字符")
    return stripped


def validate_trip_title(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("标题必须是文本")
    stripped = value.strip()
    if not stripped:
        raise ValueError("标题不能为空")
    if len(stripped) > MAX_TITLE_LENGTH:
        raise ValueError(f"标题不能超过 {MAX_TITLE_LENGTH} 个字符")
    return stripped


def _require_strict_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} 必须是整数")
    return value


def _require_strict_optional_int(value: object, field_name: str) -> int | None:
    if value is None:
        return None
    return _require_strict_int(value, field_name)


def _require_strict_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是布尔值")
    return value


def _require_aware_utc(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} 必须是带时区的日期时间")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} 必须包含时区信息（例如 +08:00 或 Z）")
    return value.astimezone(UTC)


def _parse_departure_date(value: object) -> date:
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


class PassengerRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    display_name: str
    position: int


class PassengerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return validate_display_name(value)


class SegmentLocation(BaseModel):
    """城市级或指定车站级地点；指定车站保留稳定 ID、站码与名称。"""

    model_config = ConfigDict(extra="forbid")

    kind: LocationKind
    city: str
    station_id: uuid.UUID | None = None
    station_code: str | None = None
    station_name: str | None = None

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("城市不能为空")
        return stripped

    @field_validator("station_code")
    @classmethod
    def _validate_station_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("station_code 不能为空字符串")
        return stripped.upper()

    @field_validator("station_name")
    @classmethod
    def _validate_station_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("station_name 不能为空字符串")
        return stripped

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> SegmentLocation:
        station_fields = (self.station_id, self.station_code, self.station_name)
        if self.kind is LocationKind.CITY:
            if any(field is not None for field in station_fields):
                raise ValueError("城市级地点不能指定车站字段")
        elif any(field is None for field in station_fields):
            raise ValueError("指定车站地点必须包含 station_id、station_code、station_name")
        return self


class BudgetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_fen: int = Field(ge=0)
    scope: BudgetScope
    mode: BudgetMode = BudgetMode.HARD
    segment_position: int | None = None

    @field_validator("amount_fen", mode="before")
    @classmethod
    def _validate_amount(cls, value: object) -> int:
        return _require_strict_int(value, "amount_fen")

    @field_validator("segment_position", mode="before")
    @classmethod
    def _validate_segment_position(cls, value: object) -> int | None:
        return _require_strict_optional_int(value, "segment_position")

    @field_validator("segment_position")
    @classmethod
    def _validate_segment_position_range(cls, value: int | None) -> int | None:
        if value is not None and not 1 <= value <= 4:
            raise ValueError("segment_position 必须在 1～4 之间")
        return value

    @model_validator(mode="after")
    def _validate_segment_scope(self) -> BudgetSpec:
        if self.segment_position is not None and self.scope not in (
            BudgetScope.SEGMENT_TOTAL,
            BudgetScope.SEGMENT_PER_PERSON,
        ):
            raise ValueError("仅单段预算作用域可指定 segment_position")
        return self


class PlanConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direct_only: bool = False

    @field_validator("direct_only", mode="before")
    @classmethod
    def _validate_direct_only(cls, value: object) -> bool:
        return _require_strict_bool(value, "direct_only")


class PlanPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferred_budget: BudgetSpec | None = None

    @model_validator(mode="after")
    def _validate_preferred_budget_mode(self) -> PlanPreferences:
        if (
            self.preferred_budget is not None
            and self.preferred_budget.mode is not BudgetMode.PREFERRED
        ):
            raise ValueError("偏好预算 mode 必须为 PREFERRED")
        return self


class SegmentConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    departure_date: date
    departure_after: datetime | None = None
    arrival_before: datetime | None = None
    train_types: list[TrainType] | None = None
    seat_types: list[SeatType] | None = None
    direct_only: bool = False
    min_stay_minutes: int | None = Field(default=None, ge=0)

    @field_validator("departure_date", mode="before")
    @classmethod
    def _validate_departure_date(cls, value: object) -> date:
        return _parse_departure_date(value)

    @field_validator("departure_after", "arrival_before", mode="after")
    @classmethod
    def _validate_datetime(cls, value: datetime | None, info: ValidationInfo) -> datetime | None:
        return _require_aware_utc(value, info.field_name or "datetime")

    @field_validator("direct_only", mode="before")
    @classmethod
    def _validate_direct_only(cls, value: object) -> bool:
        return _require_strict_bool(value, "direct_only")

    @field_validator("min_stay_minutes", mode="before")
    @classmethod
    def _validate_min_stay(cls, value: object) -> int | None:
        return _require_strict_optional_int(value, "min_stay_minutes")
