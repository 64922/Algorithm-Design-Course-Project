"""画布权威视图（CanvasData）构建：统一来自计划、规划结果与车次查询快照。

只负责协议视图转换，不发起新的规划算法；所有字段严格校验，缺失信息保持 null
并在 pending 中明示，不编造经停、余票或价格。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.planning.budgeting import budget_actual_fen
from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import (
    ConstraintIssue,
    OptionEvaluation,
    OptionSegment,
    PlanningResult,
    SearchGap,
    SearchScope,
)
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    DataSource,
    LocationKind,
    SeatType,
    TrainType,
)
from app.railway.schemas import TrainStop
from app.trips.enums import BudgetScope, TripStatus, TripType
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    PlanConstraints,
    PlanLeg,
    SegmentConstraints,
    SegmentLocation,
    TripPlan,
)

StopsLookup = Callable[[uuid.UUID], list[TrainStop] | None]
CANVAS_DISCLAIMER = (
    "结果仅基于已查范围与 LOCAL_SIMULATED 本地模拟数据，不代表实时余票或开行承诺；"
    "未覆盖路线不做不可行断言，不宣称全网最优。"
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


def _location(location: SegmentLocation) -> CanvasLocation:
    return CanvasLocation(
        kind=location.kind,
        city=location.city,
        station_code=location.station_code,
        station_name=location.station_name,
    )


def _budget(budget: BudgetSpec | None) -> CanvasBudget | None:
    if budget is None:
        return None
    return CanvasBudget(
        amount_fen=budget.amount_fen,
        scope=budget.scope,
        segment_position=budget.segment_position,
    )


def _leg(leg: PlanLeg, stops_lookup: StopsLookup | None) -> CanvasLeg:
    snapshot = leg.service_snapshot
    stops = stops_lookup(snapshot.candidate_id) if stops_lookup is not None else None
    return CanvasLeg(
        position=leg.position,
        candidate_id=snapshot.candidate_id,
        train_number=snapshot.train_number,
        train_type=snapshot.train_type,
        origin_station=CanvasStation(
            station_code=snapshot.origin_station.station_code,
            name=snapshot.origin_station.name,
            city=snapshot.origin_station.city,
        ),
        destination_station=CanvasStation(
            station_code=snapshot.destination_station.station_code,
            name=snapshot.destination_station.name,
            city=snapshot.destination_station.city,
        ),
        departure_at=snapshot.departure_at,
        arrival_at=snapshot.arrival_at,
        duration_minutes=snapshot.duration_minutes,
        seat_type=leg.seat_type,
        seat_type_name=SEAT_TYPE_NAMES[leg.seat_type],
        price_fen=leg.price_fen,
        availability=snapshot.availability.value,
        remaining=snapshot.remaining,
        source=leg.source,
        queried_at=snapshot.queried_at,
        stops=stops,
    )


def _selected_evaluation(plan: TripPlan) -> OptionEvaluation | None:
    segments = sorted(plan.segments, key=lambda item: item.position)
    if not segments or any(not segment.legs for segment in segments):
        return None
    option_segments = [
        OptionSegment(
            segment_position=segment.position,
            legs=sorted(segment.legs, key=lambda item: item.position),
        )
        for segment in segments
    ]
    unbudgeted = plan.model_copy(
        update={"hard_budget": None, "preferred_budget": None}
    )
    try:
        evaluation = evaluate_option(unbudgeted, option_segments)
    except ValueError:
        return None
    return evaluation


def _evaluation_options(
    planning: PlanningResult | None,
    selected: OptionEvaluation | None,
) -> list[CanvasOption]:
    options: list[CanvasOption] = []
    seen: set[uuid.UUID] = set()
    tags_by_id: dict[uuid.UUID, list[str]] = {}
    if planning is not None and planning.recommendation is not None:
        for row in planning.recommendation.recommended:
            tags_by_id[row.option_id] = [tag.value for tag in row.tags]
    evaluations: list[OptionEvaluation] = []
    if planning is not None:
        if planning.recommendation is not None:
            evaluations.extend(
                row.evaluation for row in planning.recommendation.recommended
            )
        evaluations.extend(planning.feasible)
    if selected is not None:
        evaluations.append(selected)

    def add(evaluation: OptionEvaluation) -> None:
        option_id = evaluation.option.option_id
        if option_id in seen:
            return
        seen.add(option_id)
        options.append(
            CanvasOption(
                option_id=option_id,
                total_price_fen=evaluation.total_price_fen,
                total_travel_minutes=evaluation.total_travel_minutes,
                transfer_count=evaluation.transfer_count,
                tags=tags_by_id.get(option_id, []),
            )
        )

    for evaluation in evaluations:
        if evaluation.verdict is OptionVerdict.FEASIBLE or (
            selected is not None and evaluation.option.option_id == selected.option.option_id
        ):
            add(evaluation)
            if len(options) >= 12:
                break
    return options


def _segment_cost(
    selected: OptionEvaluation | None, position: int
) -> int | None:
    if selected is None:
        return None
    for cost in selected.segment_costs:
        if cost.segment_position == position:
            return cost.total_fen
    return None


def _budget_issue(
    plan: TripPlan,
    selected: OptionEvaluation | None,
) -> tuple[int | None, ConstraintIssue | None]:
    budget = plan.hard_budget
    if budget is None or selected is None:
        return None, None
    actual = budget_actual_fen(
        budget,
        segment_costs=selected.segment_costs,
        passenger_costs=selected.passenger_costs,
        total_price_fen=selected.total_price_fen,
        per_passenger_total_fen=selected.per_passenger_total_fen,
    )
    if actual is None:
        return None, None
    difference = budget.amount_fen - actual
    if difference >= 0:
        return difference, None
    over_fen = -difference
    issue = ConstraintIssue(
        code=IssueCode.HARD_BUDGET_EXCEEDED,
        message=(
            f"当前方案超出预算 ¥{over_fen / 100:.2f}（差额 {over_fen} 分）："
            f"实际 {actual / 100:.2f} 元，预算上限 {budget.amount_fen / 100:.2f} 元"
        ),
        segment_position=budget.segment_position,
        leg_position=None,
    )
    return difference, issue


def _latest_queried_at(plan: TripPlan, planning: PlanningResult | None) -> datetime:
    if planning is not None:
        return planning.queried_at.astimezone(UTC)
    stamps = [
        leg.service_snapshot.queried_at
        for segment in plan.segments
        for leg in segment.legs
    ]
    if stamps:
        return max(stamps).astimezone(UTC)
    return plan.updated_at.astimezone(UTC)


def _source(plan: TripPlan, planning: PlanningResult | None) -> DataSource:
    if planning is not None:
        return planning.source
    for segment in sorted(plan.segments, key=lambda item: item.position):
        for leg in sorted(segment.legs, key=lambda item: item.position):
            return leg.source
    return DataSource.LOCAL_SIMULATED


def _coverage_note(planning: PlanningResult | None) -> str:
    if planning is not None:
        return planning.search_scope.coverage_note
    return (
        "已保存计划画布：未重新查询车次；数据来源 LOCAL_SIMULATED；"
        "有限覆盖不宣称全网最优，未覆盖路线不做不可行断言。"
    )


def build_canvas(
    plan: TripPlan,
    *,
    planning: PlanningResult | None = None,
    result_set_id: uuid.UUID | None = None,
    stops_lookup: StopsLookup | None = None,
) -> CanvasData:
    """由计划（通常含已选区间）与规划结果构建严格 CanvasData。"""
    selected = _selected_evaluation(plan)
    options = _evaluation_options(planning, selected)
    conflicts: list[ConstraintIssue] = []
    pending: list[ConstraintIssue] = []
    if selected is not None:
        conflicts.extend(selected.conflicts)
        pending.extend(selected.pending)
    difference, budget_issue = _budget_issue(plan, selected)
    if budget_issue is not None:
        conflicts.append(budget_issue)
    recommended_ids = (
        [row.option_id for row in planning.recommendation.recommended]
        if planning is not None and planning.recommendation is not None
        else []
    )
    segments = [
        CanvasSegment(
            position=segment.position,
            origin=_location(segment.origin),
            destination=_location(segment.destination),
            departure_date=segment.constraints.departure_date.isoformat(),
            constraints=segment.constraints,
            legs=[
                _leg(leg, stops_lookup)
                for leg in sorted(segment.legs, key=lambda item: item.position)
            ],
            options=options,
            cost_fen=_segment_cost(selected, segment.position),
        )
        for segment in sorted(plan.segments, key=lambda item: item.position)
    ]
    if planning is not None and planning.recommendation is not None:
        recommended_ids = [
            row.option_id for row in planning.recommendation.recommended
        ]
    return CanvasData(
        plan_id=plan.id,
        revision=plan.revision,
        title=plan.title,
        trip_type=plan.trip_type,
        status=plan.status,
        passengers=list(plan.passengers),
        hard_budget=_budget(plan.hard_budget),
        preferred_budget=_budget(plan.preferred_budget),
        constraints=plan.constraints,
        segments=segments,
        total_price_fen=selected.total_price_fen if selected else None,
        per_passenger_fen=selected.per_passenger_total_fen if selected else None,
        total_travel_minutes=selected.total_travel_minutes if selected else None,
        budget_difference_fen=difference,
        source=_source(plan, planning),
        queried_at=_latest_queried_at(plan, planning),
        coverage_note=_coverage_note(planning),
        disclaimer=planning.disclaimer if planning is not None else CANVAS_DISCLAIMER,
        conflicts=conflicts,
        pending=pending,
        coverage_gaps=list(planning.coverage_gaps) if planning is not None else [],
        recommended_option_ids=recommended_ids,
        selected_option_id=selected.option.option_id if selected else None,
        result_set_id=result_set_id,
        search_scope=planning.search_scope if planning is not None else None,
    )


def canvas_payload(canvas: CanvasData) -> dict[str, object]:
    return {
        "plan_id": str(canvas.plan_id),
        "revision": canvas.revision,
        "canvas": canvas.model_dump(mode="json"),
    }


def canvas_from_plan_data(
    plan: TripPlan,
    planning: PlanningResult | None = None,
    *,
    result_set_id: uuid.UUID | None = None,
    stops_lookup: StopsLookup | None = None,
) -> CanvasData:
    return build_canvas(
        plan,
        planning=planning,
        result_set_id=result_set_id,
        stops_lookup=stops_lookup,
    )


def collect_stops(
    candidate_ids: Iterable[uuid.UUID], lookup: StopsLookup | None
) -> Mapping[uuid.UUID, list[TrainStop] | None]:
    if lookup is None:
        return {}
    return {candidate_id: lookup(candidate_id) for candidate_id in set(candidate_ids)}


__all__ = [
    "CANVAS_DISCLAIMER",
    "CanvasBudget",
    "CanvasData",
    "CanvasLeg",
    "CanvasLocation",
    "CanvasOption",
    "CanvasSegment",
    "CanvasStation",
    "build_canvas",
    "canvas_from_plan_data",
    "canvas_payload",
    "collect_stops",
    "result_set_id_for",
]
