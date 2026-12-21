"""采用/组合当前结果集候选：与文字 modify_trip 和 REST PATCH 共用。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.planning.canvas import StopsLookup, build_canvas, result_set_id_for
from app.planning.comparison_canvas import budget_conflict_message
from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict, RecommendationStatus
from app.planning.modification_schemas import SelectionChange
from app.planning.result_sets import ResultSetCollection, find_result_set
from app.planning.schemas import OptionSegment, PlanningResult, RecommendedOption
from app.railway.enums import AvailabilityStatus
from app.trips import service as trips_service
from app.trips.enums import TripStatus
from app.trips.errors import TripRevisionConflict
from app.trips.schemas import PlanLeg, TripDraft, TripPlan

if TYPE_CHECKING:
    from app.planning.modification import ModificationResult


def _segment_legs(legs: list[PlanLeg]) -> list[PlanLeg]:
    return [leg.model_copy(deep=True) for leg in sorted(legs, key=lambda item: item.position)]


def _row_segment(
    row: RecommendedOption, position: int
) -> list[PlanLeg] | None:
    segment = next(
        (
            item
            for item in row.evaluation.option.segments
            if item.segment_position == position
        ),
        None,
    )
    if segment is None or not segment.legs:
        return None
    return _segment_legs(segment.legs)


def adopt_selection(
    session: Session,
    *,
    trip_id: uuid.UUID,
    expected_revision: int,
    selection: SelectionChange,
    planning_sets: ResultSetCollection,
    now: datetime | None,
    stops_lookup: StopsLookup | None,
) -> ModificationResult:
    """校验结果集与当前计划，重新评估后原子保存新 revision；失败保留原计划。"""
    from app.planning.modification import ModificationResult, PlanConflictError

    plan = trips_service.get_trip(session, trip_id)
    if plan.revision != expected_revision:
        raise TripRevisionConflict(expected_revision, plan.revision)
    snapshot = find_result_set(planning_sets, selection.result_set_id)
    if snapshot is None:
        raise PlanConflictError(
            "结果集不存在或不属于当前会话，请重新查询或对比方案；原计划已保留。"
        )
    if snapshot.plan_id != trip_id or snapshot.revision != expected_revision:
        raise PlanConflictError(
            "结果集已过期或与当前计划版本不一致，请重新查询或对比方案；原计划已保留。"
        )
    # 未注入时钟时使用快照查询时间，避免读取真实墙钟导致确定性调用误判过期。
    effective_now = to_utc(now) if now is not None else to_utc(snapshot.queried_at)
    if effective_now > snapshot.expires_at:
        raise PlanConflictError(
            "方案结果已过期，请重新查询或对比方案后再采用；原计划已保留。"
        )
    planning_result = snapshot.planning_result
    if any(
        gap.code is IssueCode.DATA_UNAVAILABLE
        for gap in planning_result.coverage_gaps
    ):
        raise PlanConflictError(
            "查询失败或数据不可用，禁止采用旧数据，请重试成功后采用；原计划已保留。"
        )
    recommendation = planning_result.recommendation
    if (
        recommendation is None
        or recommendation.status is not RecommendationStatus.RECOMMENDED
        or not recommendation.recommended
    ):
        raise PlanConflictError(
            "当前结果集没有可采用的推荐方案，请重新查询方案；原计划已保留。"
        )
    recommended = {row.option_id: row for row in recommendation.recommended}
    plan_segments = sorted(plan.segments, key=lambda item: item.position)
    option_segments: list[OptionSegment] = []
    if selection.option_id is not None:
        row = recommended.get(selection.option_id)
        if row is None:
            raise PlanConflictError(
                "所选方案不属于当前结果集的推荐候选，请重新对比后选择；原计划已保留。"
            )
        for segment in sorted(
            row.evaluation.option.segments, key=lambda item: item.segment_position
        ):
            if not segment.legs:
                raise PlanConflictError(
                    "所选方案缺少完整行程区间，暂不可采用；原计划已保留。"
                )
            option_segments.append(
                OptionSegment(
                    segment_position=segment.segment_position,
                    legs=_segment_legs(segment.legs),
                )
            )
    else:
        chosen_ids = selection.segment_option_ids or []
        if len(chosen_ids) != len(plan_segments):
            raise PlanConflictError(
                "组合选择的行程段数量与当前计划不一致，请重新对比后选择；原计划已保留。"
            )
        for plan_segment, option_id in zip(plan_segments, chosen_ids, strict=True):
            row = recommended.get(option_id)
            if row is None:
                raise PlanConflictError(
                    "组合所选方案不属于当前结果集的推荐候选，请重新对比后选择；原计划已保留。"
                )
            legs = _row_segment(row, plan_segment.position)
            if legs is None:
                raise PlanConflictError(
                    "组合选择缺少对应行程段区间，请重新对比后选择；原计划已保留。"
                )
            option_segments.append(
                OptionSegment(segment_position=plan_segment.position, legs=legs)
            )
    if sorted(item.segment_position for item in option_segments) != [
        segment.position for segment in plan_segments
    ]:
        raise PlanConflictError(
            "所选方案与当前计划行程段不匹配，请重新对比后选择；原计划已保留。"
        )
    try:
        evaluation = evaluate_option(plan, option_segments)
    except ValueError as error:
        raise PlanConflictError(
            f"所选方案无法通过当前计划校验：{error}；原计划已保留。"
        ) from error
    if evaluation.verdict is OptionVerdict.CONFLICT:
        message = budget_conflict_message(evaluation)
        if message is None:
            message = (
                evaluation.conflicts[0].message
                if evaluation.conflicts
                else "存在硬冲突"
            )
        raise PlanConflictError(
            f"所选方案不满足当前条件：{message}；原计划已保留。"
        )
    if evaluation.verdict is OptionVerdict.UNVERIFIED:
        pending = evaluation.pending[0].message if evaluation.pending else "价格或余票待核实"
        raise PlanConflictError(
            f"存在待核实项：{pending}，暂不可采用；原计划已保留。"
        )
    if evaluation.verdict is not OptionVerdict.FEASIBLE or evaluation.total_price_fen is None:
        raise PlanConflictError("所选方案当前不可采用；原计划已保留。")
    passenger_count = len(plan.passengers)
    for option_segment in option_segments:
        for leg in option_segment.legs:
            snapshot_offer = leg.service_snapshot
            if (
                leg.price_fen is None
                or snapshot_offer.availability is not AvailabilityStatus.AVAILABLE
                or snapshot_offer.remaining is None
                or snapshot_offer.remaining < passenger_count
            ):
                raise PlanConflictError(
                    "票价或余票待核实，暂不可采用；原计划已保留。"
                )
    legs_by_position = {
        item.segment_position: item.legs for item in option_segments
    }
    final_segments = [
        segment.model_copy(
            update={"legs": legs_by_position[segment.position]}
        )
        for segment in plan.segments
    ]
    candidate = plan.model_copy(
        update={"segments": final_segments, "status": TripStatus.DRAFT}
    )
    try:
        candidate = TripPlan.model_validate(candidate.model_dump(mode="python"))
    except (ValidationError, ValueError) as error:
        raise PlanConflictError("所选方案行程区间校验失败；原计划已保留。") from error
    draft = TripDraft(
        title=candidate.title,
        trip_type=candidate.trip_type,
        status=candidate.status,
        passenger_ids=[item.id for item in candidate.passengers],
        segments=candidate.segments,
        hard_budget=candidate.hard_budget,
        preferred_budget=candidate.preferred_budget,
        constraints=candidate.constraints,
    )
    saved = trips_service.save_trip(
        session,
        trip_id,
        draft,
        expected_revision=expected_revision,
        now=effective_now,
    )
    next_revision = expected_revision + 1
    if saved.revision != next_revision:
        raise TripRevisionConflict(next_revision, saved.revision)
    new_result_set_id = result_set_id_for(saved.id, saved.revision)
    updated_planning: PlanningResult = planning_result
    if updated_planning.recommendation is not None:
        updated_planning = updated_planning.model_copy(
            update={
                "recommendation": updated_planning.recommendation.model_copy(
                    update={"plan_revision": saved.revision}
                )
            }
        )
    canvas = build_canvas(
        saved,
        planning=updated_planning,
        result_set_id=new_result_set_id,
        stops_lookup=stops_lookup,
        now=effective_now,
    )
    return ModificationResult(
        plan=saved,
        changes={"selection": selection.model_dump(mode="json", exclude_none=True)},
        affected_segments=[segment.position for segment in plan_segments],
        planning_result=updated_planning,
        result_set_id=new_result_set_id,
        canvas=canvas,
    )


__all__ = ["adopt_selection"]
