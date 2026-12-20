from __future__ import annotations

from fractions import Fraction

from app.core.time import SHANGHAI_TZ
from app.planning.checks import (
    violates_arrival_before,
    violates_departure_after,
    violates_min_stay,
)
from app.planning.enums import ConditionKind
from app.planning.schemas import (
    ConditionMatch,
    OptionEvaluation,
    RecommendationPreferences,
)
from app.trips.schemas import PlanLeg, TripPlan


def legs_of(evaluation: OptionEvaluation) -> list[PlanLeg]:
    return [
        leg
        for segment in sorted(
            evaluation.option.segments, key=lambda item: item.segment_position
        )
        for leg in sorted(segment.legs, key=lambda item: item.position)
    ]


def time_match_detail(
    plan: TripPlan,
    evaluation: OptionEvaluation,
    preferences: RecommendationPreferences,
) -> tuple[Fraction, str, list[str], list[ConditionMatch]]:
    segments = {
        segment.segment_position: segment for segment in evaluation.option.segments
    }
    ordered = sorted(plan.segments, key=lambda item: item.position)
    checks: list[tuple[bool, str, str]] = []
    conditions: list[ConditionMatch] = []
    previous_arrival = None
    previous_min_stay: int | None = None
    previous_position: int | None = None
    for plan_segment in ordered:
        option_segment = segments.get(plan_segment.position)
        if option_segment is None or not option_segment.legs:
            continue
        first = option_segment.legs[0].service_snapshot
        last = option_segment.legs[-1].service_snapshot
        constraints = plan_segment.constraints
        if constraints.departure_after is not None:
            matched = not violates_departure_after(first.departure_at, constraints)
            actual = first.departure_at.astimezone(SHANGHAI_TZ).isoformat()
            requirement = constraints.departure_after.astimezone(SHANGHAI_TZ).isoformat()
            detail = f"段 {plan_segment.position} 出发 {actual}，要求不早于 {requirement}"
            checks.append((matched, detail, actual))
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.TIME_WINDOW,
                    segment_position=plan_segment.position,
                    requirement=f"第 {plan_segment.position} 段出发不早于 {requirement}",
                    matched=matched,
                    evidence=f"实际 {first.train_number} 出发 {actual}",
                )
            )
        if constraints.arrival_before is not None:
            matched = not violates_arrival_before(last.arrival_at, constraints)
            actual = last.arrival_at.astimezone(SHANGHAI_TZ).isoformat()
            requirement = constraints.arrival_before.astimezone(SHANGHAI_TZ).isoformat()
            detail = f"段 {plan_segment.position} 到达 {actual}，要求不晚于 {requirement}"
            checks.append((matched, detail, actual))
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.TIME_WINDOW,
                    segment_position=plan_segment.position,
                    requirement=f"第 {plan_segment.position} 段到达不晚于 {requirement}",
                    matched=matched,
                    evidence=f"实际 {last.train_number} 到达 {actual}",
                )
            )
        if (
            previous_arrival is not None
            and previous_min_stay is not None
            and previous_position is not None
        ):
            stay_minutes = int(
                (first.departure_at - previous_arrival).total_seconds() // 60
            )
            matched = not violates_min_stay(
                previous_arrival, first.departure_at, previous_min_stay
            )
            detail = (
                f"段 {previous_position} 后停留 {stay_minutes} 分钟，"
                f"要求至少 {previous_min_stay} 分钟"
            )
            checks.append((matched, detail, f"{stay_minutes} 分钟"))
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.MIN_STAY,
                    segment_position=plan_segment.position,
                    requirement=(
                        f"第 {previous_position} 段后至少主动停留 {previous_min_stay} 分钟"
                    ),
                    matched=matched,
                    evidence=f"实际停留 {stay_minutes} 分钟",
                )
            )
        previous_arrival = last.arrival_at
        previous_min_stay = constraints.min_stay_minutes
        previous_position = plan_segment.position
    start = preferences.preferred_departure_window_start
    end = preferences.preferred_departure_window_end
    if start is not None and end is not None and ordered:
        first_option = segments.get(ordered[0].position)
        if first_option is not None and first_option.legs:
            first_snapshot = first_option.legs[0].service_snapshot
            local = first_snapshot.departure_at.astimezone(SHANGHAI_TZ)
            minute = local.hour * 60 + local.minute
            start_minute = start.hour * 60 + start.minute
            end_minute = end.hour * 60 + end.minute
            matched = start_minute <= minute < end_minute
            detail = (
                f"首段出发 {local.strftime('%H:%M')}，"
                f"偏好 {start.strftime('%H:%M')}–{end.strftime('%H:%M')}（左闭右开）"
            )
            checks.append((matched, detail, local.strftime("%H:%M")))
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.SOFT_TIME_WINDOW,
                    segment_position=ordered[0].position,
                    requirement=(
                        f"首段出发位于 {start.strftime('%H:%M')}–"
                        f"{end.strftime('%H:%M')}（Asia/Shanghai，左闭右开）"
                    ),
                    matched=matched,
                    evidence=f"实际 {first_snapshot.train_number} 出发 {local.strftime('%H:%M')}",
                )
            )
    if not checks:
        return (
            Fraction(1),
            "未表达时间条件偏好，时间匹配按不扣分计 1.0。",
            ["未表达时间偏好（缺失不扣分）"],
            conditions,
        )
    matched_count = sum(1 for matched, _detail, _actual in checks if matched)
    utility = Fraction(matched_count, len(checks))
    explanation = (
        f"已表达时间条件匹配 {matched_count}/{len(checks)} 项"
        "（未表达条件不扣分）。"
    )
    return utility, explanation, [detail for _matched, detail, _actual in checks], conditions


def train_seat_detail(
    evaluation: OptionEvaluation,
    preferences: RecommendationPreferences,
) -> tuple[Fraction, str, list[str], ConditionMatch | None]:
    preferred_trains = set(preferences.preferred_train_types)
    preferred_seats = set(preferences.preferred_seat_types)
    legs = legs_of(evaluation)
    if not preferred_trains and not preferred_seats:
        return (
            Fraction(1),
            "未表达车型或席别软偏好，车型与席别匹配按不扣分计 1.0。",
            ["未表达车型/席别软偏好（缺失不扣分）"],
            None,
        )
    matched_legs = 0
    evidence: list[str] = []
    for leg in legs:
        snapshot = leg.service_snapshot
        train_ok = not preferred_trains or snapshot.train_type in preferred_trains
        seat_ok = not preferred_seats or leg.seat_type in preferred_seats
        matched = train_ok and seat_ok
        if matched:
            matched_legs += 1
        evidence.append(
            f"车次 {snapshot.train_number}（{snapshot.train_type.value}）"
            f"席别 {leg.seat_type.value} {'匹配' if matched else '不匹配'}"
        )
    utility = Fraction(matched_legs, len(legs)) if legs else Fraction(1)
    requirement_parts: list[str] = []
    if preferred_trains:
        requirement_parts.append(
            "车型 " + "/".join(sorted(item.value for item in preferred_trains))
        )
    if preferred_seats:
        requirement_parts.append(
            "席别 " + "/".join(sorted(item.value for item in preferred_seats))
        )
    condition = ConditionMatch(
        kind=ConditionKind.SOFT_TRAIN_SEAT,
        segment_position=None,
        requirement="软偏好：" + "；".join(requirement_parts),
        matched=matched_legs == len(legs),
        evidence="；".join(evidence),
    )
    explanation = f"区间软偏好匹配 {matched_legs}/{len(legs)}。"
    return utility, explanation, evidence, condition


def hard_conditions(
    plan: TripPlan,
    evaluation: OptionEvaluation,
) -> list[ConditionMatch]:
    conditions: list[ConditionMatch] = []
    option_segments = {
        segment.segment_position: segment for segment in evaluation.option.segments
    }
    for plan_segment in sorted(plan.segments, key=lambda item: item.position):
        option_segment = option_segments.get(plan_segment.position)
        if option_segment is None or not option_segment.legs:
            continue
        constraints = plan_segment.constraints
        legs = option_segment.legs
        if constraints.train_types:
            allowed = {item.value for item in constraints.train_types}
            actual = [
                f"{leg.service_snapshot.train_number}（{leg.service_snapshot.train_type.value}）"
                for leg in legs
            ]
            matched = all(
                leg.service_snapshot.train_type in set(constraints.train_types)
                for leg in legs
            )
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.TRAIN_TYPE,
                    segment_position=plan_segment.position,
                    requirement=f"第 {plan_segment.position} 段车型 {'/'.join(sorted(allowed))}",
                    matched=matched,
                    evidence="；".join(actual),
                )
            )
        if constraints.seat_types:
            allowed = {item.value for item in constraints.seat_types}
            actual = [f"{leg.seat_type.value}" for leg in legs]
            matched = all(leg.seat_type in set(constraints.seat_types) for leg in legs)
            conditions.append(
                ConditionMatch(
                    kind=ConditionKind.SEAT_TYPE,
                    segment_position=plan_segment.position,
                    requirement=f"第 {plan_segment.position} 段席别 {'/'.join(sorted(allowed))}",
                    matched=matched,
                    evidence="；".join(actual),
                )
            )
    for assessment in evaluation.budget_assessments:
        mode = "硬性" if assessment.budget.mode.value == "HARD" else "偏好"
        budget_yuan = f"{assessment.budget.amount_fen / 100:.2f}"
        actual_fen = assessment.actual_fen
        actual_text = (
            f"{actual_fen / 100:.2f} 元" if actual_fen is not None else "未知"
        )
        conditions.append(
            ConditionMatch(
                kind=ConditionKind.BUDGET,
                segment_position=assessment.segment_position,
                requirement=f"{mode}预算上限 {budget_yuan} 元（{assessment.budget.scope.value}）",
                matched=assessment.within is True,
                evidence=f"实际 {actual_text}；{assessment.message}",
            )
        )
    return conditions


def conditions_for(
    plan: TripPlan,
    evaluation: OptionEvaluation,
    preferences: RecommendationPreferences | None = None,
) -> list[ConditionMatch]:
    resolved = preferences or RecommendationPreferences()
    conditions = list(hard_conditions(plan, evaluation))
    _time_u, _time_exp, _time_ev, time_conditions = time_match_detail(
        plan, evaluation, resolved
    )
    conditions.extend(time_conditions)
    _train_u, _train_exp, _train_ev, soft_condition = train_seat_detail(
        evaluation, resolved
    )
    if soft_condition is not None:
        conditions.append(soft_condition)
    if not conditions:
        conditions.append(
            ConditionMatch(
                kind=ConditionKind.GENERAL,
                requirement="未表达额外时间、换乘、车型或席别软偏好",
                matched=True,
                evidence="硬约束筛选后的可行方案；缺失偏好不扣分",
            )
        )
    return conditions


__all__ = [
    "conditions_for",
    "hard_conditions",
    "legs_of",
    "time_match_detail",
    "train_seat_detail",
]
