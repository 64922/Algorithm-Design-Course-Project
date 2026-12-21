"""行程计划修改入参：严格 Pydantic 校验与边界归一。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.railway.enums import SeatType, TrainType
from app.trips.enums import BudgetScope
from app.trips.primitives import (
    MAX_TITLE_LENGTH,
    _require_aware_utc,
    _require_strict_bool,
    _require_strict_int,
    _require_strict_optional_int,
)
from app.trips.schemas import SegmentLocation

KNOWN_CHANGE_FIELDS: tuple[str, ...] = (
    "title",
    "passenger_count",
    "passenger_ids",
    "budget",
    "seat_type",
    "dates",
    "departure_dates",
    "segments",
    "stay_extension",
    "stay_extensions",
    "selection",
)


class BudgetChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_fen: int = Field(ge=0)
    scope: BudgetScope
    segment_position: int | None = None

    @field_validator("amount_fen", mode="before")
    @classmethod
    def _strict_amount(cls, value: object) -> int:
        return _require_strict_int(value, "amount_fen")

    @field_validator("segment_position", mode="before")
    @classmethod
    def _strict_segment(cls, value: object) -> int | None:
        return _require_strict_optional_int(value, "segment_position")

    @model_validator(mode="after")
    def _validate_scope(self) -> BudgetChange:
        if self.segment_position is not None and self.scope not in (
            BudgetScope.SEGMENT_TOTAL,
            BudgetScope.SEGMENT_PER_PERSON,
        ):
            raise ValueError("仅单段预算作用域可指定 segment_position")
        if self.segment_position is not None and not 1 <= self.segment_position <= 4:
            raise ValueError("segment_position 必须在 1～4 之间")
        return self


class SegmentChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: int | None = None
    departure_date: date | None = None
    origin: str | SegmentLocation | None = None
    destination: str | SegmentLocation | None = None
    seat_type: SeatType | None = None
    seat_types: list[SeatType] | None = None
    train_type: TrainType | None = None
    train_types: list[TrainType] | None = None
    direct_only: bool | None = None
    min_stay_minutes: int | None = None
    departure_after: datetime | None = None
    arrival_before: datetime | None = None

    @field_validator("position", mode="before")
    @classmethod
    def _strict_position(cls, value: object) -> int | None:
        parsed = _require_strict_optional_int(value, "position")
        if parsed is not None and not 1 <= parsed <= 4:
            raise ValueError("segment_position 必须在 1～4 之间")
        return parsed

    @field_validator("origin", "destination", mode="before")
    @classmethod
    def _strict_location(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("地点不能为空")
            return stripped
        return value

    @field_validator("direct_only", mode="before")
    @classmethod
    def _strict_direct_only(cls, value: object) -> bool | None:
        if value is None:
            return None
        return _require_strict_bool(value, "direct_only")

    @field_validator("min_stay_minutes", mode="before")
    @classmethod
    def _strict_min_stay(cls, value: object) -> int | None:
        if value is None:
            return None
        parsed = _require_strict_int(value, "min_stay_minutes")
        if parsed < 0:
            raise ValueError("min_stay_minutes 不能为负数")
        return parsed

    @field_validator("departure_after", "arrival_before", mode="after")
    @classmethod
    def _aware_datetime(
        cls, value: datetime | None, info: ValidationInfo
    ) -> datetime | None:
        return _require_aware_utc(value, info.field_name or "datetime")

    @model_validator(mode="after")
    def _validate_seat_and_train(self) -> SegmentChange:
        if self.seat_type is not None and self.seat_types is not None:
            raise ValueError("seat_type 与 seat_types 不能同时提供")
        if self.train_type is not None and self.train_types is not None:
            raise ValueError("train_type 与 train_types 不能同时提供")
        if self.seat_types is not None and len(set(self.seat_types)) != len(
            self.seat_types
        ):
            raise ValueError("席别不能重复")
        if self.train_types is not None and len(set(self.train_types)) != len(
            self.train_types
        ):
            raise ValueError("车型不能重复")
        return self


class StayExtension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str = Field(min_length=1, max_length=20)
    extra_days: int = Field(ge=1, le=60)

    @field_validator("city")
    @classmethod
    def _strip_city(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("城市不能为空")
        return stripped

    @field_validator("extra_days", mode="before")
    @classmethod
    def _strict_extra_days(cls, value: object) -> int:
        return _require_strict_int(value, "extra_days")


class SelectionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_id: uuid.UUID | None = None
    segment_option_ids: list[uuid.UUID] | None = None

    @model_validator(mode="after")
    def _validate_target(self) -> SelectionChange:
        has_option = self.option_id is not None
        has_segments = self.segment_option_ids is not None
        if has_option == has_segments:
            raise ValueError("option_id 与 segment_option_ids 必须且只能提供一个")
        if self.segment_option_ids is not None:
            if not 1 <= len(self.segment_option_ids) <= 4:
                raise ValueError("segment_option_ids 必须包含 1～4 项")
        return self


class PlanChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    passenger_count: int | None = None
    passenger_ids: list[uuid.UUID] | None = None
    budget: BudgetChange | None = None
    seat_type: SeatType | None = None
    dates: list[date] | None = None
    segments: list[SegmentChange] | None = None
    stay_extension: StayExtension | None = None
    stay_extensions: list[StayExtension] | None = None
    selection: SelectionChange | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_alias(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "departure_dates" in normalized:
            if normalized.get("dates") is not None:
                raise ValueError("dates 与 departure_dates 别名不能同时提供")
            normalized["dates"] = normalized.pop("departure_dates")
        return normalized

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("标题不能为空")
        if len(stripped) > MAX_TITLE_LENGTH:
            raise ValueError(f"标题不能超过 {MAX_TITLE_LENGTH} 个字符")
        return stripped

    @field_validator("passenger_count", mode="before")
    @classmethod
    def _strict_passenger_count(cls, value: object) -> int | None:
        if value is None:
            return None
        parsed = _require_strict_int(value, "passenger_count")
        if not 1 <= parsed <= 5:
            raise ValueError("passenger_count 必须在 1～5 之间")
        return parsed

    @field_validator("passenger_ids")
    @classmethod
    def _validate_passenger_ids(
        cls, value: list[uuid.UUID] | None
    ) -> list[uuid.UUID] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 5:
            raise ValueError("passenger_ids 必须包含 1～5 名乘车人")
        if len(set(value)) != len(value):
            raise ValueError("乘车人不能重复")
        return value

    @field_validator("dates")
    @classmethod
    def _validate_dates(cls, value: list[date] | None) -> list[date] | None:
        if value is not None and not 1 <= len(value) <= 4:
            raise ValueError("dates 必须包含 1～4 个日期")
        return value

    @field_validator("segments")
    @classmethod
    def _validate_segments(
        cls, value: list[SegmentChange] | None
    ) -> list[SegmentChange] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 4:
            raise ValueError("segments 必须包含 1～4 项")
        positions = [item.position for item in value if item.position is not None]
        if len(positions) != len(set(positions)):
            raise ValueError("segments 位置不能重复")
        return value

    @field_validator("stay_extensions")
    @classmethod
    def _validate_stay_extensions(
        cls, value: list[StayExtension] | None
    ) -> list[StayExtension] | None:
        if value is not None and not 1 <= len(value) <= 4:
            raise ValueError("stay_extensions 必须包含 1～4 项")
        return value

    @model_validator(mode="after")
    def _validate_presence(self) -> PlanChanges:
        if not self.model_fields_set:
            raise ValueError("至少需要一项修改")
        if self.passenger_count is not None and self.passenger_ids is not None:
            raise ValueError("passenger_count 与 passenger_ids 不能同时提供")
        for field_name in ("title", "passenger_count", "passenger_ids", "seat_type",
                           "dates", "segments", "stay_extension", "stay_extensions",
                           "selection"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} 不能为 null")
        if "selection" in self.model_fields_set and self.selection is not None:
            others = self.model_fields_set - {"selection"}
            if others:
                raise ValueError("selection 不能与其他修改同时提供")
        return self

    def stay_changes(self) -> list[StayExtension]:
        changes: list[StayExtension] = []
        if self.stay_extension is not None:
            changes.append(self.stay_extension)
        if self.stay_extensions is not None:
            changes.extend(self.stay_extensions)
        return changes

    def normalized(self) -> dict[str, object]:
        """规范化后的已应用变更（JSON 可序列化，省略未提供字段）。"""
        data = self.model_dump(mode="json", exclude_unset=True)
        if "dates" in data and data["dates"] is None:
            data.pop("dates")
        return data


def parse_plan_changes(
    *,
    raw_changes: object,
    flattened: dict[str, object],
) -> PlanChanges:
    """合并 changes 对象与平铺已知字段；重叠时拒绝，严格校验未知字段。"""
    if raw_changes is not None and flattened:
        raise ValueError("changes 与平铺修改字段不能同时提供")
    payload: object = raw_changes if raw_changes is not None else flattened
    if not isinstance(payload, dict):
        raise ValueError("changes 必须是对象")
    return PlanChanges.model_validate(payload)


__all__ = [
    "BudgetChange",
    "KNOWN_CHANGE_FIELDS",
    "PlanChanges",
    "SegmentChange",
    "SelectionChange",
    "StayExtension",
    "parse_plan_changes",
]
