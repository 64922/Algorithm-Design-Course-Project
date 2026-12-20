from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.planning.enums import (
    CoverageMode,
    ExpansionReason,
    GapSeverity,
    IssueCode,
    OptionVerdict,
)
from app.railway.enums import DataSource
from app.trips.schemas import BudgetSpec, PlanLeg, SegmentLocation, TripPlan


def _strict_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是布尔值")
    return value


def _aware_utc(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} 必须是带时区的日期时间")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} 必须包含时区信息")
    return value.astimezone(UTC)


class PlanningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: TripPlan
    direct_only: bool = False
    compare_transfers: bool = False

    @field_validator("direct_only", "compare_transfers", mode="before")
    @classmethod
    def _validate_bool(cls, value: object, info: ValidationInfo) -> bool:
        return _strict_bool(value, info.field_name or "flag")


class OptionSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_position: int
    legs: list[PlanLeg]

    @field_validator("segment_position", mode="before")
    @classmethod
    def _validate_position(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("segment_position 必须是整数")
        return value

    @model_validator(mode="after")
    def _validate_segment(self) -> OptionSegment:
        if not 1 <= self.segment_position <= 4:
            raise ValueError("segment_position 必须在 1～4 之间")
        if not 1 <= len(self.legs) <= 2:
            if len(self.legs) == 0:
                raise ValueError("每段必须包含 1～2 个乘车区间")
            raise ValueError("每段最多两个乘车区间")
        positions = [leg.position for leg in self.legs]
        if positions != list(range(1, len(self.legs) + 1)):
            raise ValueError("乘车区间位置必须从 1 开始连续有序")
        return self


class PlanOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: uuid.UUID
    segments: list[OptionSegment]
    total_price_fen: int | None = None
    per_passenger_total_fen: int | None = None
    total_travel_minutes: int | None = None
    sum_leg_minutes: int = 0
    transfer_wait_minutes: int | None = 0
    transfer_count: int = 0


class ConstraintIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: IssueCode
    message: str
    segment_position: int | None = None
    leg_position: int | None = None


class BudgetAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget: BudgetSpec
    segment_position: int | None = None
    actual_fen: int | None = None
    within: bool | None = None
    excluded: bool = False
    message: str


class PassengerCost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passenger_id: uuid.UUID
    display_name: str
    total_fen: int | None = None


class SegmentCost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_position: int
    passenger_count: int
    per_person_fen: int | None = None
    total_fen: int | None = None


class OptionEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option: PlanOption
    verdict: OptionVerdict
    total_price_fen: int | None = None
    per_passenger_total_fen: int | None = None
    total_travel_minutes: int | None = None
    sum_leg_minutes: int = 0
    transfer_wait_minutes: int | None = 0
    transfer_count: int = 0
    passenger_costs: list[PassengerCost] = Field(default_factory=list)
    segment_costs: list[SegmentCost] = Field(default_factory=list)
    budget_assessments: list[BudgetAssessment] = Field(default_factory=list)
    conflicts: list[ConstraintIssue] = Field(default_factory=list)
    pending: list[ConstraintIssue] = Field(default_factory=list)


class TransferHubScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_code: str
    station_name: str
    city: str
    inbound_train_count: int = 0
    outbound_train_count: int = 0
    transfer_option_count: int = 0
    lookup_failed: bool = False


class SegmentSearchScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_position: int
    origin: SegmentLocation
    destination: SegmentLocation
    departure_date: date
    direct_only: bool
    direct_train_count: int
    direct_option_count: int
    transfer_expanded: bool
    expansion_reason: ExpansionReason
    transfer_hubs_checked: list[TransferHubScope] = Field(default_factory=list)
    missing_coverage: list[str] = Field(default_factory=list)


class SearchScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    coverage_mode: CoverageMode
    direct_only: bool
    compare_transfers_requested: bool
    expanded_segment_positions: list[int] = Field(default_factory=list)
    segments: list[SegmentSearchScope] = Field(default_factory=list)
    source: DataSource
    queried_at: datetime
    optimality_claim: str = "NOT_GLOBAL_OPTIMUM"
    coverage_note: str

    @field_validator("queried_at", mode="after")
    @classmethod
    def _validate_queried_at(cls, value: datetime) -> datetime:
        normalized = _aware_utc(value, "queried_at")
        assert normalized is not None
        return normalized


class SearchGap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: IssueCode
    severity: GapSeverity
    message: str
    segment_position: int | None = None
    station_code: str | None = None


class PlanningResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feasible: list[OptionEvaluation] = Field(default_factory=list)
    conflicts: list[OptionEvaluation] = Field(default_factory=list)
    unverified: list[OptionEvaluation] = Field(default_factory=list)
    coverage_gaps: list[SearchGap] = Field(default_factory=list)
    search_scope: SearchScope
    source: DataSource
    queried_at: datetime
    disclaimer: str

    @field_validator("queried_at", mode="after")
    @classmethod
    def _validate_queried_at(cls, value: datetime) -> datetime:
        normalized = _aware_utc(value, "queried_at")
        assert normalized is not None
        return normalized


__all__ = [
    "BudgetAssessment",
    "ConstraintIssue",
    "OptionEvaluation",
    "OptionSegment",
    "PassengerCost",
    "PlanOption",
    "PlanningRequest",
    "PlanningResult",
    "SearchGap",
    "SearchScope",
    "SegmentCost",
    "SegmentSearchScope",
    "TransferHubScope",
]
