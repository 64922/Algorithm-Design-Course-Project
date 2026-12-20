from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.planning.enums import (
    ConditionKind,
    CoverageMode,
    ExpansionReason,
    GapSeverity,
    IssueCode,
    OptionVerdict,
    PreferenceProfile,
    RecommendationStatus,
    RecommendationTag,
    RelaxationKind,
    RelaxationUnit,
    ScoreDimension,
)
from app.railway.enums import DataSource, SeatType, TrainType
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
    preferences: RecommendationPreferences | None = None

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


class RecommendationPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: PreferenceProfile = PreferenceProfile.COMPREHENSIVE
    preferred_departure_window_start: time | None = None
    preferred_departure_window_end: time | None = None
    preferred_train_types: list[TrainType] = Field(default_factory=list)
    preferred_seat_types: list[SeatType] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_preferences(self) -> RecommendationPreferences:
        start, end = self.preferred_departure_window_start, self.preferred_departure_window_end
        if (start is None) != (end is None):
            raise ValueError("偏好出发时间窗必须同时提供开始和结束时间")
        if start is not None and end is not None:
            if (start.tzinfo is not None) or (end.tzinfo is not None):
                raise ValueError("偏好出发时间窗使用当地无时区时刻")
            if start >= end:
                raise ValueError("偏好出发时间窗开始必须早于结束")
        if len(set(self.preferred_train_types)) != len(self.preferred_train_types):
            raise ValueError("偏好车型不能重复")
        if len(set(self.preferred_seat_types)) != len(self.preferred_seat_types):
            raise ValueError("偏好席别不能重复")
        return self


class NormalizationRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: ScoreDimension
    min_value: int | None = None
    max_value: int | None = None
    constant: bool = False
    formula: str


class DimensionScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: ScoreDimension
    utility: float = Field(ge=0, le=1)
    weight_percent: int = Field(ge=0, le=100)
    weighted_points: float = Field(ge=0, le=100)
    formula: str
    explanation: str
    evidence: list[str] = Field(default_factory=list)


class ScoreBreakdown(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: PreferenceProfile
    dimensions: list[DimensionScore]
    total_score: float = Field(ge=0, le=100)
    normalization_ranges: list[NormalizationRange] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_dimensions(self) -> ScoreBreakdown:
        if [item.dimension for item in self.dimensions] != list(ScoreDimension):
            raise ValueError("评分明细必须按固定顺序包含五个维度")
        return self


class ConditionMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ConditionKind
    segment_position: int | None = None
    requirement: str
    matched: bool
    evidence: str


class RecommendationReason(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str


class RecommendedOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: uuid.UUID
    evaluation: OptionEvaluation
    tags: list[RecommendationTag] = Field(default_factory=list)
    score_breakdowns: list[ScoreBreakdown] = Field(default_factory=list)
    comprehensive_score: float = Field(ge=0, le=100)
    profile_score: float = Field(ge=0, le=100)
    price_difference_fen: int = 0
    duration_difference_minutes: int = 0
    reasons: list[RecommendationReason] = Field(default_factory=list)
    conditions: list[ConditionMatch] = Field(default_factory=list)


class ProfileBest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: PreferenceProfile
    option_id: uuid.UUID
    total_score: float = Field(ge=0, le=100)


class RelaxationChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: RelaxationKind
    unit: RelaxationUnit
    delta: int = Field(gt=0)
    field: str
    segment_position: int | None = None
    previous_value: str
    relaxed_value: str
    message: str


class RelaxationSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changed_condition_count: int = Field(ge=1, le=2)
    changes: list[RelaxationChange] = Field(min_length=1, max_length=2)
    unit_summaries: list[str] = Field(default_factory=list)
    resulting_feasible_option_ids: list[uuid.UUID] = Field(min_length=1)
    message: str


class RelaxationExplanation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_sufficient: bool = True
    suggestions: list[RelaxationSuggestion] = Field(default_factory=list)
    minimum_budget_increment_fen: int | None = None
    minimum_time_adjustment_minutes: int | None = None
    budget_increment_display: str | None = None
    time_adjustment_display: str | None = None
    notes: list[str] = Field(default_factory=list)


class RecommendationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    plan_revision: int
    profile: PreferenceProfile
    status: RecommendationStatus
    feasible_count: int = 0
    pareto_option_ids: list[uuid.UUID] = Field(default_factory=list)
    profile_best: list[ProfileBest] = Field(default_factory=list)
    recommended: list[RecommendedOption] = Field(default_factory=list, max_length=3)
    relaxation: RelaxationExplanation | None = None
    information_gaps: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    optimality_claim: str = "NOT_GLOBAL_OPTIMUM"
    disclaimer: str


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
    recommendation: RecommendationResult | None = None

    @field_validator("queried_at", mode="after")
    @classmethod
    def _validate_queried_at(cls, value: datetime) -> datetime:
        normalized = _aware_utc(value, "queried_at")
        assert normalized is not None
        return normalized


__all__ = [
    "BudgetAssessment",
    "ConditionMatch",
    "ConstraintIssue",
    "DimensionScore",
    "NormalizationRange",
    "OptionEvaluation",
    "OptionSegment",
    "PassengerCost",
    "PlanOption",
    "PlanningRequest",
    "PlanningResult",
    "ProfileBest",
    "RecommendationPreferences",
    "RecommendationReason",
    "RecommendationResult",
    "RecommendedOption",
    "RelaxationChange",
    "RelaxationExplanation",
    "RelaxationSuggestion",
    "ScoreBreakdown",
    "SearchGap",
    "SearchScope",
    "SegmentCost",
    "SegmentSearchScope",
    "TransferHubScope",
]
