"""????????????? modify_trip ????? PATCH ???????"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database.session import Database
from app.planning.adoption import (
    adopt_selection,
    adoption_result,
    draft_for_plan,
    prepare_selection,
)
from app.planning.canvas import CanvasData, StopsLookup, build_canvas, result_set_id_for
from app.planning.modification_plan import prepare_plan_modification
from app.planning.modification_schemas import PlanChanges
from app.planning.result_sets import ResultSetCollection
from app.planning.schemas import OptionEvaluation, PlanningResult
from app.planning.search import rank_feasible
from app.planning.service import PlanningService
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
from app.railway.online_errors import OnlineFailureCallback
from app.trips import service as trips_service
from app.trips.errors import TripRevisionConflict
from app.trips.schemas import PlanLeg, PlanSegment, TripPlan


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


def _finalize_candidate(
    planning_result: PlanningResult,
    candidate: TripPlan,
    affected: list[int],
    old_legs: Mapping[int, list[PlanLeg]],
) -> TripPlan:
    selected = _choose_evaluation(planning_result, candidate, affected, old_legs)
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
        return TripPlan.model_validate(final_candidate.model_dump(mode="python"))
    except (ValidationError, ValueError) as error:
        raise PlanConflictError("修改后的行程区间校验失败，原计划已保留。") from error


def _parse_changes(changes: PlanChanges | dict[str, object]) -> PlanChanges:
    return (
        changes
        if isinstance(changes, PlanChanges)
        else PlanChanges.model_validate(changes)
    )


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
    planning_sets: ResultSetCollection = (),
) -> ModificationResult:
    if cancel_check is not None and cancel_check():
        raise OperationCancelled("执行已停止")
    plan = trips_service.get_trip(session, trip_id)
    if plan.revision != expected_revision:
        raise TripRevisionConflict(expected_revision, plan.revision)
    parsed_changes = _parse_changes(changes)
    if parsed_changes.selection is not None:
        return adopt_selection(
            session,
            trip_id=trip_id,
            expected_revision=expected_revision,
            selection=parsed_changes.selection,
            planning_sets=planning_sets,
            now=now,
            stops_lookup=stops_lookup,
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
    final_candidate = _finalize_candidate(
        planning_result, candidate, affected, old_legs
    )
    # 未注入时钟时沿用本次规划查询时间，避免调用方遗漏时写入真实墙钟。
    effective_now = now if now is not None else planning_result.queried_at
    saved = trips_service.save_trip(
        session,
        trip_id,
        draft_for_plan(final_candidate),
        expected_revision=expected_revision,
        now=effective_now,
    )
    if saved.revision != next_revision:
        raise TripRevisionConflict(next_revision, saved.revision)
    result_set_id = result_set_id_for(saved.id, saved.revision)
    canvas = build_canvas(
        saved,
        planning=planning_result,
        result_set_id=result_set_id,
        stops_lookup=stops_lookup,
        now=effective_now,
    )
    return ModificationResult(
        plan=saved,
        changes=parsed_changes.normalized(),
        affected_segments=affected,
        planning_result=planning_result,
        result_set_id=result_set_id,
        canvas=canvas,
    )


def modify_trip_with_database(
    database: Database,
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
    planning_sets: ResultSetCollection = (),
) -> ModificationResult:
    """REST/工具生产路径：网络规划与在线经停均在 SQLite 事务关闭后执行。"""
    if cancel_check is not None and cancel_check():
        raise OperationCancelled("执行已停止")
    parsed_changes = _parse_changes(changes)
    if parsed_changes.selection is not None:
        with database.session() as session:
            plan = trips_service.get_trip(session, trip_id)
        preparation = prepare_selection(
            plan,
            expected_revision=expected_revision,
            selection=parsed_changes.selection,
            planning_sets=planning_sets,
            now=now,
        )
        if cancel_check is not None and cancel_check():
            raise OperationCancelled("执行已停止")
        with database.session() as session:
            saved = trips_service.save_trip(
                session,
                trip_id,
                draft_for_plan(preparation.candidate),
                expected_revision=expected_revision,
                now=preparation.effective_now,
            )
        if saved.revision != expected_revision + 1:
            raise TripRevisionConflict(expected_revision + 1, saved.revision)
        return adoption_result(
            saved=saved, preparation=preparation, stops_lookup=stops_lookup
        )
    with database.session() as session:
        plan = trips_service.get_trip(session, trip_id)
        if plan.revision != expected_revision:
            raise TripRevisionConflict(expected_revision, plan.revision)
        candidate, affected, old_legs = prepare_plan_modification(
            session, plan, parsed_changes
        )
    next_revision = expected_revision + 1
    planning_plan = candidate.model_copy(
        update={"hard_budget": None, "revision": next_revision}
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
    final_candidate = _finalize_candidate(
        planning_result, candidate, affected, old_legs
    )
    effective_now = now if now is not None else planning_result.queried_at
    with database.session() as session:
        saved = trips_service.save_trip(
            session,
            trip_id,
            draft_for_plan(final_candidate),
            expected_revision=expected_revision,
            now=effective_now,
        )
    if saved.revision != next_revision:
        raise TripRevisionConflict(next_revision, saved.revision)
    result_set_id = result_set_id_for(saved.id, saved.revision)
    canvas = build_canvas(
        saved,
        planning=planning_result,
        result_set_id=result_set_id,
        stops_lookup=stops_lookup,
        now=effective_now,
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
    "modify_trip_with_database",
    "prepare_plan_modification",
]
