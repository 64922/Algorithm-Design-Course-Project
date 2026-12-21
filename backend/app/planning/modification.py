"""行程计划修改共享用例：文字 modify_trip 工具与画布 PATCH 共用同一实现。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.planning.canvas import CanvasData, StopsLookup, build_canvas, result_set_id_for
from app.planning.modification_schemas import (
    PlanChanges,
    SegmentChange,
    StayExtension,
)
from app.planning.schemas import OptionEvaluation, PlanningResult
from app.planning.search import rank_feasible
from app.planning.service import PlanningService
from app.railway.enums import (
    SOURCE_LOCAL_SIMULATED,
    DataSource,
    LocationKind,
    SeatType,
    TrainType,
)
from app.railway.locations import resolve_location_matches
from app.railway.models import Station
from app.railway.online_errors import OnlineFailureCallback
from app.railway.queries import station_info
from app.railway.schemas import LocationMatch
from app.trips import service as trips_service
from app.trips.errors import TripRevisionConflict, TripValidationError
from app.trips.models import Passenger
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    PlanLeg,
    PlanSegment,
    SegmentLocation,
    TripDraft,
    TripPlan,
)


class OperationCancelled(Exception):
    """执行已停止：晚到修改结果不得写入计划。"""


class PlanConflictError(Exception):
    """修改后的计划存在非预算硬冲突或无可选方案；原计划保持不变。"""

    code = "PLAN_CONFLICT"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ModificationResult:
    plan: TripPlan
    changes: dict[str, object]
    affected_segments: list[int]
    planning_result: PlanningResult
    result_set_id: uuid.UUID
    canvas: CanvasData


def _resolve_passengers_by_count(session: Session, count: int) -> list[Passenger]:
    rows = list(
        session.scalars(
            select(Passenger).where(Passenger.position <= count).order_by(Passenger.position)
        )
    )
    if len(rows) != count:
        raise TripValidationError("乘车人不足，无法调整人数")
    return rows


def _resolve_passengers_by_ids(
    session: Session, passenger_ids: list[uuid.UUID]
) -> list[Passenger]:
    rows = list(session.scalars(select(Passenger).where(Passenger.id.in_(passenger_ids))))
    by_id = {row.id: row for row in rows}
    if any(item not in by_id for item in passenger_ids):
        raise TripValidationError("乘车人不存在或已被删除")
    return sorted((by_id[item] for item in passenger_ids), key=lambda row: row.position)


def _resolve_location(session: Session, location: str | SegmentLocation) -> SegmentLocation:
    if isinstance(location, SegmentLocation):
        return location
    stations = [
        station_info(row)
        for row in session.scalars(select(Station).order_by(Station.city, Station.station_code))
    ]
    matches = resolve_location_matches(stations, location)
    if len(matches) != 1:
        raise TripValidationError(f"地点“{location}”无法唯一解析")
    match: LocationMatch = matches[0]
    if match.kind is LocationKind.CITY:
        return SegmentLocation(kind=LocationKind.CITY, city=match.city)
    assert match.station is not None
    return SegmentLocation(
        kind=LocationKind.STATION,
        city=match.station.city,
        station_id=match.station.id,
        station_code=match.station.station_code,
        station_name=match.station.name,
    )


def _shift_segment(segment: PlanSegment, days: int) -> PlanSegment:
    constraints = segment.constraints
    updates: dict[str, object] = {
        "departure_date": constraints.departure_date + timedelta(days=days)
    }
    if constraints.departure_after is not None:
        updates["departure_after"] = constraints.departure_after + timedelta(days=days)
    if constraints.arrival_before is not None:
        updates["arrival_before"] = constraints.arrival_before + timedelta(days=days)
    shifted = constraints.model_copy(update=updates)
    return segment.model_copy(update={"constraints": shifted})


def _apply_stay_extension(
    segments: list[PlanSegment],
    extension: StayExtension,
) -> tuple[list[PlanSegment], set[int]]:
    ordered = sorted(segments, key=lambda item: item.position)
    if ordered and ordered[0].origin.city == extension.city:
        affected = {item.position for item in ordered}
        return [
            _shift_segment(item, extension.extra_days) for item in ordered
        ], affected
    matched_index = next(
        (
            index
            for index, item in enumerate(ordered)
            if item.destination.city == extension.city
        ),
        None,
    )
    if matched_index is None:
        raise TripValidationError(f"计划中未找到到达“{extension.city}”的行程段")
    target_positions = {
        item.position for item in ordered[matched_index + 1 :]
    }
    if not target_positions and matched_index == len(ordered) - 1:
        return list(ordered), set()
    updated = [
        _shift_segment(item, extension.extra_days)
        if item.position in target_positions
        else item
        for item in ordered
    ]
    return updated, target_positions


def _apply_date_changes(
    segments: list[PlanSegment],
    dates: list[date],
) -> tuple[list[PlanSegment], set[int]]:
    if len(dates) != len(segments):
        raise TripValidationError("dates 数量必须与行程段数量一致")
    affected: set[int] = set()
    updated: list[PlanSegment] = []
    for segment, new_date in zip(
        sorted(segments, key=lambda item: item.position), dates, strict=True
    ):
        if new_date == segment.constraints.departure_date:
            updated.append(segment)
            continue
        affected.add(segment.position)
        updated.append(
            segment.model_copy(
                update={
                    "constraints": segment.constraints.model_copy(
                        update={"departure_date": new_date}
                    )
                }
            )
        )
    return updated, affected


def _apply_segment_change(
    session: Session,
    segment: PlanSegment,
    change: SegmentChange,
) -> tuple[PlanSegment, bool]:
    provided = change.model_fields_set - {"position"}
    if not provided:
        raise TripValidationError("segments 修改项至少需要指定一个字段")
    constraints = segment.constraints
    segment_updates: dict[str, object] = {}
    constraint_updates: dict[str, object] = {}
    affected = False
    if "departure_date" in provided and change.departure_date is not None:
        if change.departure_date != constraints.departure_date:
            constraint_updates["departure_date"] = change.departure_date
            affected = True
    if "origin" in provided and change.origin is not None:
        location = _resolve_location(session, change.origin)
        if location != segment.origin:
            segment_updates["origin"] = location
            affected = True
    if "destination" in provided and change.destination is not None:
        location = _resolve_location(session, change.destination)
        if location != segment.destination:
            segment_updates["destination"] = location
            affected = True
    seat_types: list[SeatType] | None = None
    if "seat_type" in provided and change.seat_type is not None:
        seat_types = [change.seat_type]
    elif "seat_types" in provided and change.seat_types is not None:
        seat_types = list(change.seat_types) or None
    if seat_types is not None and seat_types != (constraints.seat_types or []):
        constraint_updates["seat_types"] = seat_types
        affected = True
    train_types: list[TrainType] | None = None
    if "train_type" in provided and change.train_type is not None:
        train_types = [change.train_type]
    elif "train_types" in provided and change.train_types is not None:
        train_types = list(change.train_types) or None
    if train_types is not None and train_types != (constraints.train_types or []):
        constraint_updates["train_types"] = train_types
        affected = True
    if "direct_only" in provided and change.direct_only is not None:
        if change.direct_only != constraints.direct_only:
            constraint_updates["direct_only"] = change.direct_only
            affected = True
    if "min_stay_minutes" in provided:
        if change.min_stay_minutes != constraints.min_stay_minutes:
            constraint_updates["min_stay_minutes"] = change.min_stay_minutes
    for key in ("departure_after", "arrival_before"):
        if key in provided:
            value = getattr(change, key)
            if value != getattr(constraints, key):
                constraint_updates[key] = value
                affected = True
    updated_constraints = (
        constraints.model_copy(update=constraint_updates)
        if constraint_updates
        else constraints
    )
    updated_segment = segment.model_copy(
        update={**segment_updates, "constraints": updated_constraints}
    )
    return updated_segment, affected


def prepare_plan_modification(
    session: Session,
    plan: TripPlan,
    changes: PlanChanges,
) -> tuple[TripPlan, list[int], dict[int, list[PlanLeg]]]:
    """应用变更到计划副本，返回（待规划计划，受影响段，原区间快照）。"""
    updated = plan.model_copy(deep=True)
    affected: set[int] = set()
    old_legs: dict[int, list[PlanLeg]] = {
        segment.position: list(segment.legs) for segment in updated.segments
    }
    if "title" in changes.model_fields_set and changes.title is not None:
        updated = updated.model_copy(update={"title": changes.title})
    if "passenger_count" in changes.model_fields_set and changes.passenger_count is not None:
        rows = _resolve_passengers_by_count(session, changes.passenger_count)
        if len(rows) != len(updated.passengers):
            affected.update(segment.position for segment in updated.segments)
        updated = updated.model_copy(
            update={"passengers": [_passenger_record(row) for row in rows]}
        )
    if "passenger_ids" in changes.model_fields_set and changes.passenger_ids is not None:
        rows = _resolve_passengers_by_ids(session, changes.passenger_ids)
        if len(rows) != len(updated.passengers):
            affected.update(segment.position for segment in updated.segments)
        updated = updated.model_copy(
            update={"passengers": [_passenger_record(row) for row in rows]}
        )
    if "budget" in changes.model_fields_set:
        if changes.budget is None:
            updated = updated.model_copy(update={"hard_budget": None})
        else:
            budget_change = changes.budget
            if (
                budget_change.segment_position is not None
                and budget_change.segment_position > len(updated.segments)
            ):
                raise TripValidationError("硬预算指定的行程段位置超出计划范围")
            updated = updated.model_copy(
                update={
                    "hard_budget": BudgetSpec(
                        amount_fen=budget_change.amount_fen,
                        scope=budget_change.scope,
                        segment_position=budget_change.segment_position,
                    )
                }
            )
    if "seat_type" in changes.model_fields_set and changes.seat_type is not None:
        updated = updated.model_copy(
            update={
                "segments": [
                    segment.model_copy(
                        update={
                            "constraints": segment.constraints.model_copy(
                                update={"seat_types": [changes.seat_type]}
                            )
                        }
                    )
                    for segment in updated.segments
                ]
            }
        )
        affected.update(segment.position for segment in updated.segments)
    if "dates" in changes.model_fields_set and changes.dates is not None:
        new_segments, date_affected = _apply_date_changes(
            updated.segments, changes.dates
        )
        updated = updated.model_copy(update={"segments": new_segments})
        affected.update(date_affected)
    if "segments" in changes.model_fields_set and changes.segments is not None:
        by_position = {
            segment.position: segment for segment in updated.segments
        }
        positions = [segment.position for segment in updated.segments]
        for index, change in enumerate(changes.segments):
            target_position = change.position if change.position is not None else index + 1
            if target_position not in by_position:
                raise TripValidationError(
                    f"segments 指定的行程段 {target_position} 不存在"
                )
            new_segment, changed = _apply_segment_change(
                session, by_position[target_position], change
            )
            by_position[target_position] = new_segment
            if changed:
                affected.add(target_position)
        updated = updated.model_copy(
            update={
                "segments": [by_position[position] for position in positions]
            }
        )
    for extension in changes.stay_changes():
        segments, stay_affected = _apply_stay_extension(updated.segments, extension)
        updated = updated.model_copy(update={"segments": segments})
        affected.update(stay_affected)
    candidate_segments: list[PlanSegment] = []
    for segment in updated.segments:
        if segment.position in affected:
            segment = segment.model_copy(update={"legs": []})
        candidate_segments.append(segment)
    candidate = updated.model_copy(update={"segments": candidate_segments})
    try:
        candidate = TripPlan.model_validate(candidate.model_dump(mode="python"))
    except (ValidationError, ValueError) as error:
        raise TripValidationError("修改后的行程计划结构不合法") from error
    return candidate, sorted(affected), old_legs


def _passenger_record(row: Passenger) -> PassengerRecord:
    return PassengerRecord(
        id=row.id, display_name=row.display_name, position=row.position
    )


def _same_legs(left: list[PlanLeg], right: list[PlanLeg]) -> bool:
    def signature(legs: list[PlanLeg]) -> list[tuple[int, str, str]]:
        return [
            (leg.position, leg.seat_type.value, str(leg.service_snapshot.candidate_id))
            for leg in sorted(legs, key=lambda item: item.position)
        ]

    return signature(left) == signature(right)


def _choose_evaluation(
    planning_result: PlanningResult,
    candidate: TripPlan,
    affected: list[int],
    old_legs: Mapping[int, list[PlanLeg]],
) -> OptionEvaluation:
    feasible = list(planning_result.feasible)
    if not feasible:
        raise PlanConflictError(_conflict_message(planning_result))
    match_positions = [
        position for position in affected if old_legs.get(position)
    ]
    if not match_positions:
        match_positions = [
            segment.position
            for segment in candidate.segments
            if old_legs.get(segment.position)
        ]
    if match_positions:
        for evaluation in feasible:
            by_position = {
                segment.segment_position: segment.legs
                for segment in evaluation.option.segments
            }
            if all(
                _same_legs(by_position.get(position, []), old_legs[position])
                for position in match_positions
            ):
                return evaluation
    if planning_result.recommendation is not None and planning_result.recommendation.recommended:
        return planning_result.recommendation.recommended[0].evaluation
    ranked = rank_feasible(feasible)
    if not ranked:
        raise PlanConflictError(_conflict_message(planning_result))
    return ranked[0]


def _conflict_message(planning_result: PlanningResult) -> str:
    messages: list[str] = []
    for evaluation in planning_result.conflicts:
        for issue in evaluation.conflicts:
            if issue.message not in messages:
                messages.append(issue.message)
    for gap in planning_result.coverage_gaps:
        if gap.message not in messages:
            messages.append(gap.message)
    detail = f"：{messages[0]}" if messages else ""
    return f"修改后的计划不可行{detail}；原计划已保留。"


def modify_trip(
    session: Session,
    *,
    trip_id: uuid.UUID,
    expected_revision: int,
    changes: PlanChanges | dict[str, object],
    planning_service: PlanningService,
    stops_lookup: StopsLookup | None = None,
    now: datetime | None = None,
    source: DataSource = SOURCE_LOCAL_SIMULATED,
    cancel_check: Callable[[], bool] | None = None,
    on_online_error: OnlineFailureCallback | None = None,
) -> ModificationResult:
    if cancel_check is not None and cancel_check():
        raise OperationCancelled("执行已停止")
    plan = trips_service.get_trip(session, trip_id)
    if plan.revision != expected_revision:
        raise TripRevisionConflict(expected_revision, plan.revision)
    parsed_changes = (
        changes
        if isinstance(changes, PlanChanges)
        else PlanChanges.model_validate(changes)
    )
    candidate, affected, old_legs = prepare_plan_modification(
        session, plan, parsed_changes
    )
    next_revision = expected_revision + 1
    planning_plan = candidate.model_copy(
        update={
            "hard_budget": None,
            "revision": next_revision,
        }
    )
    planning_result = planning_service.plan_trip(
        planning_plan,
        reuse_locked_legs=True,
        source=source,
        cancel_check=cancel_check,
        on_online_error=on_online_error,
    )
    if cancel_check is not None and cancel_check():
        raise OperationCancelled("执行已停止")
    selected = _choose_evaluation(
        planning_result, candidate, affected, old_legs
    )
    legs_by_position = {
        segment.segment_position: sorted(segment.legs, key=lambda item: item.position)
        for segment in selected.option.segments
    }
    final_segments: list[PlanSegment] = []
    for segment in candidate.segments:
        legs = legs_by_position.get(segment.position)
        if not legs:
            raise PlanConflictError("修改后的计划缺少完整乘车区间，原计划已保留。")
        final_segments.append(segment.model_copy(update={"legs": legs}))
    final_candidate = candidate.model_copy(update={"segments": final_segments})
    try:
        final_candidate = TripPlan.model_validate(
            final_candidate.model_dump(mode="python")
        )
    except (ValidationError, ValueError) as error:
        raise PlanConflictError("修改后的行程区间校验失败，原计划已保留。") from error
    draft = TripDraft(
        title=final_candidate.title,
        trip_type=final_candidate.trip_type,
        status=final_candidate.status,
        passenger_ids=[item.id for item in final_candidate.passengers],
        segments=final_candidate.segments,
        hard_budget=final_candidate.hard_budget,
        preferred_budget=final_candidate.preferred_budget,
        constraints=final_candidate.constraints,
    )
    saved = trips_service.save_trip(
        session,
        trip_id,
        draft,
        expected_revision=expected_revision,
        now=now,
    )
    if saved.revision != next_revision:
        raise TripRevisionConflict(next_revision, saved.revision)
    result_set_id = result_set_id_for(saved.id, saved.revision)
    canvas = build_canvas(
        saved,
        planning=planning_result,
        result_set_id=result_set_id,
        stops_lookup=stops_lookup,
    )
    return ModificationResult(
        plan=saved,
        changes=parsed_changes.normalized(),
        affected_segments=affected,
        planning_result=planning_result,
        result_set_id=result_set_id,
        canvas=canvas,
    )


__all__ = [
    "ModificationResult",
    "OperationCancelled",
    "PlanConflictError",
    "modify_trip",
    "prepare_plan_modification",
]
