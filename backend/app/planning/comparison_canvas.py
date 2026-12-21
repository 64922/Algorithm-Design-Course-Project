"""由规划结果与当前计划生成画布内嵌对比数据（严格校验可采用性）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.planning.comparison_protocol import (
    CanvasComparison,
    ComparisonLeg,
    ComparisonOption,
    ComparisonSegment,
    ComparisonStation,
)
from app.planning.constraints import evaluate_option
from app.planning.enums import PreferenceProfile, RecommendationStatus
from app.planning.schemas import OptionEvaluation, OptionSegment, PlanningResult, RecommendedOption
from app.railway.enums import SEAT_TYPE_NAMES
from app.trips.schemas import PlanLeg, TripPlan

COMPARISON_TTL = timedelta(minutes=30)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _comparison_leg(leg: PlanLeg) -> ComparisonLeg:
    snapshot = leg.service_snapshot
    return ComparisonLeg(
        position=leg.position,
        candidate_id=snapshot.candidate_id,
        train_number=snapshot.train_number,
        train_type=snapshot.train_type,
        origin_station=ComparisonStation(
            station_code=snapshot.origin_station.station_code,
            name=snapshot.origin_station.name,
            city=snapshot.origin_station.city,
        ),
        destination_station=ComparisonStation(
            station_code=snapshot.destination_station.station_code,
            name=snapshot.destination_station.name,
            city=snapshot.destination_station.city,
        ),
        departure_at=_utc(snapshot.departure_at),
        arrival_at=_utc(snapshot.arrival_at),
        duration_minutes=snapshot.duration_minutes,
        seat_type=leg.seat_type,
        seat_type_name=SEAT_TYPE_NAMES[leg.seat_type],
        price_fen=leg.price_fen,
        availability=snapshot.availability.value,
        remaining=snapshot.remaining,
        source=leg.source,
        queried_at=_utc(snapshot.queried_at),
    )


def _option_segments(row: RecommendedOption) -> list[OptionSegment]:
    return [
        OptionSegment(
            segment_position=segment.segment_position,
            legs=sorted(segment.legs, key=lambda item: item.position),
        )
        for segment in sorted(
            row.evaluation.option.segments, key=lambda item: item.segment_position
        )
    ]


def budget_conflict_message(evaluation: OptionEvaluation) -> str | None:
    for assessment in evaluation.budget_assessments:
        if (
            assessment.excluded
            and assessment.actual_fen is not None
            and assessment.actual_fen > assessment.budget.amount_fen
        ):
            over_fen = assessment.actual_fen - assessment.budget.amount_fen
            return (
                f"当前方案超出预算 ¥{over_fen / 100:.2f}"
                f"（实际 {assessment.actual_fen / 100:.2f} 元，"
                f"预算上限 {assessment.budget.amount_fen / 100:.2f} 元）"
            )
    return None


def _reason_from_evaluation(evaluation: OptionEvaluation) -> str | None:
    if evaluation.conflicts:
        budget_message = budget_conflict_message(evaluation)
        if budget_message is not None:
            return f"暂不可采用：{budget_message}"
        issue = evaluation.conflicts[0]
        return f"暂不可采用：{issue.message}"
    if evaluation.pending:
        return f"存在待核实项：{evaluation.pending[0].message}，暂不可采用。"
    if evaluation.verdict.value != "FEASIBLE":
        return "当前候选不满足日期、换乘、预算或余票条件，暂不可采用。"
    if evaluation.total_price_fen is None or evaluation.per_passenger_total_fen is None:
        return "票价待核实，暂不可采用。"
    return None


def _comparison_option(
    plan: TripPlan,
    row: RecommendedOption,
) -> ComparisonOption:
    segments = _option_segments(row)
    plan_segments = {segment.position: segment for segment in plan.segments}
    converted_segments: list[ComparisonSegment] = []
    for segment in segments:
        plan_segment = plan_segments.get(segment.segment_position)
        if plan_segment is None or not segment.legs:
            continue
        converted_segments.append(
            ComparisonSegment(
                position=segment.segment_position,
                origin_city=plan_segment.origin.city,
                destination_city=plan_segment.destination.city,
                departure_date=plan_segment.constraints.departure_date.isoformat(),
                legs=[
                    _comparison_leg(leg)
                    for leg in sorted(segment.legs, key=lambda item: item.position)
                ],
            )
        )
    adoptable = False
    unavailable_reason: str | None = None
    if len(converted_segments) != len(plan.segments) or any(
        not item.legs for item in converted_segments
    ):
        unavailable_reason = "候选方案缺少完整行程区间，暂不可采用。"
    else:
        try:
            evaluation = evaluate_option(plan, segments)
        except ValueError:
            evaluation = None
        if evaluation is None:
            unavailable_reason = "候选方案与当前计划无法校验，暂不可采用。"
        else:
            unavailable_reason = _reason_from_evaluation(evaluation)
            adoptable = unavailable_reason is None
    return ComparisonOption(
        option_id=row.option_id,
        tags=list(row.tags),
        total_price_fen=row.evaluation.total_price_fen,
        per_passenger_total_fen=row.evaluation.per_passenger_total_fen,
        total_travel_minutes=row.evaluation.total_travel_minutes,
        transfer_count=row.evaluation.transfer_count,
        comprehensive_score=row.comprehensive_score,
        profile_score=row.profile_score,
        price_difference_fen=row.price_difference_fen,
        duration_difference_minutes=row.duration_difference_minutes,
        score_breakdowns=list(row.score_breakdowns),
        reasons=list(row.reasons),
        conditions=list(row.conditions),
        segments=converted_segments,
        adoptable=adoptable,
        unavailable_reason=unavailable_reason,
    )


def _status_reason(planning: PlanningResult) -> str:
    recommendation = planning.recommendation
    if recommendation is None:
        return "暂无可用推荐结果，请重新规划或查询方案。"
    relaxation = recommendation.relaxation
    if relaxation is not None:
        parts: list[str] = []
        if relaxation.budget_increment_display:
            parts.append(f"预算至少增加 {relaxation.budget_increment_display}")
        if relaxation.time_adjustment_display:
            parts.append(f"时间条件至少放宽 {relaxation.time_adjustment_display}")
        if not parts and relaxation.suggestions:
            parts.append(relaxation.suggestions[0].message)
        if parts:
            return (
                f"当前没有可行推荐方案（{'；'.join(parts)}），"
                "请调整条件后重新规划；暂不可采用。"
            )
    if recommendation.information_gaps:
        return f"信息不足：{recommendation.information_gaps[0]}，暂不可采用。"
    return "当前结果集没有可采用的推荐方案，请重新规划或调整条件；暂不可采用。"


def build_canvas_comparison(
    plan: TripPlan,
    planning: PlanningResult | None,
    result_set_id: uuid.UUID | None,
    *,
    now: datetime | None = None,
) -> CanvasComparison | None:
    if planning is None or result_set_id is None:
        return None
    recommendation = planning.recommendation
    queried_at = _utc(planning.queried_at)
    expires_at = queried_at + COMPARISON_TTL
    current_time = _utc(now) if now is not None else datetime.now(UTC)
    options = [
        _comparison_option(plan, row)
        for row in (recommendation.recommended if recommendation is not None else [])[:3]
    ]
    status = (
        recommendation.status
        if recommendation is not None
        else RecommendationStatus.INSUFFICIENT_INFORMATION
    )
    data_unavailable = any(
        gap.code.value == "DATA_UNAVAILABLE" for gap in planning.coverage_gaps
    )
    expired = current_time > expires_at
    unavailable_reason: str | None = None
    if data_unavailable:
        unavailable_reason = (
            "查询失败或数据不可用，已保留上次结果供参考，禁止采用旧数据；"
            "请重试成功后再采用。"
        )
    elif expired:
        unavailable_reason = "方案结果已过期，请重新查询或对比方案后再采用。"
    elif status is not RecommendationStatus.RECOMMENDED:
        unavailable_reason = _status_reason(planning)
    elif not options:
        unavailable_reason = "暂无可比较候选，请先查询或重新规划方案。"
    elif not any(option.adoptable for option in options):
        unavailable_reason = (
            f"当前候选均不可采用：{options[0].unavailable_reason}"
            if options[0].unavailable_reason
            else "当前候选均不满足预算、日期、换乘或余票条件，暂不可采用。"
        )
    adoptable = unavailable_reason is None
    return CanvasComparison(
        result_set_id=result_set_id,
        plan_id=plan.id,
        revision=plan.revision,
        profile=(
            recommendation.profile
            if recommendation is not None
            else PreferenceProfile.COMPREHENSIVE
        ),
        status=status,
        feasible_count=(
            recommendation.feasible_count if recommendation is not None else len(planning.feasible)
        ),
        pareto_option_ids=(
            list(recommendation.pareto_option_ids) if recommendation is not None else []
        ),
        options=options,
        relaxation=recommendation.relaxation if recommendation is not None else None,
        information_gaps=(
            list(recommendation.information_gaps)
            if recommendation is not None
            else [gap.message for gap in planning.coverage_gaps]
        ),
        notes=list(recommendation.notes) if recommendation is not None else [],
        disclaimer=(
            recommendation.disclaimer if recommendation is not None else planning.disclaimer
        ),
        source=planning.source,
        queried_at=queried_at,
        expires_at=expires_at,
        adoptable=adoptable,
        unavailable_reason=unavailable_reason,
    )


__all__ = ["COMPARISON_TTL", "budget_conflict_message", "build_canvas_comparison"]
