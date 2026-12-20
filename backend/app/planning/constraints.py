from __future__ import annotations

import uuid

from app.planning.budgeting import evaluate_budgets
from app.planning.checks import (
    check_cross_segment_constraints,
    check_segment_constraints,
)
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.issues import make_issue
from app.planning.schemas import (
    ConstraintIssue,
    OptionEvaluation,
    OptionSegment,
    PassengerCost,
    PlanOption,
    SegmentCost,
)
from app.planning.transfer import StationTransferPolicy
from app.trips.schemas import TripPlan

_PLANNING_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "railmind:planning:option:v1")


def option_id_for(segments: list[OptionSegment]) -> uuid.UUID:
    parts: list[str] = []
    for segment in sorted(segments, key=lambda item: item.segment_position):
        for leg in sorted(segment.legs, key=lambda item: item.position):
            parts.append(
                f"{segment.segment_position}:{leg.position}:"
                f"{leg.seat_type.value}:{leg.service_snapshot.candidate_id}"
            )
    return uuid.uuid5(_PLANNING_NAMESPACE, "|".join(parts))


def _compute_costs(
    plan: TripPlan,
    provided_by_position: dict[int, OptionSegment],
) -> tuple[list[SegmentCost], list[PassengerCost], int | None, int | None]:
    passenger_count = len(plan.passengers)
    segment_costs: list[SegmentCost] = []
    per_person_values: list[int | None] = []
    for plan_segment in sorted(plan.segments, key=lambda item: item.position):
        option_segment = provided_by_position[plan_segment.position]
        prices = [leg.price_fen for leg in option_segment.legs]
        if any(price is None for price in prices):
            per_person: int | None = None
            total: int | None = None
        else:
            per_person = sum(price for price in prices if price is not None)
            total = per_person * passenger_count
        segment_costs.append(
            SegmentCost(
                segment_position=plan_segment.position,
                passenger_count=passenger_count,
                per_person_fen=per_person,
                total_fen=total,
            )
        )
        per_person_values.append(per_person)
    if any(value is None for value in per_person_values):
        per_passenger_total: int | None = None
        total_price: int | None = None
    else:
        per_passenger_total = sum(value for value in per_person_values if value is not None)
        total_price = per_passenger_total * passenger_count
    passenger_costs = [
        PassengerCost(
            passenger_id=passenger.id,
            display_name=passenger.display_name,
            total_fen=per_passenger_total,
        )
        for passenger in plan.passengers
    ]
    return segment_costs, passenger_costs, total_price, per_passenger_total


def _duration_summary(
    plan: TripPlan,
    provided_by_position: dict[int, OptionSegment],
) -> tuple[int, int | None, int | None, int]:
    sum_leg_minutes = 0
    transfer_count = 0
    wait_minutes: list[int] = []
    invalid_wait_order = False
    for plan_segment in sorted(plan.segments, key=lambda item: item.position):
        option_segment = provided_by_position[plan_segment.position]
        for leg in option_segment.legs:
            sum_leg_minutes += leg.service_snapshot.duration_minutes
        if len(option_segment.legs) == 2:
            transfer_count += 1
            inbound, outbound = option_segment.legs
            same_station = (
                inbound.service_snapshot.destination_station.station_code
                == outbound.service_snapshot.origin_station.station_code
            )
            wait_seconds = (
                outbound.service_snapshot.departure_at
                - inbound.service_snapshot.arrival_at
            ).total_seconds()
            if not same_station or wait_seconds < 0:
                invalid_wait_order = True
            else:
                wait_minutes.append(int(wait_seconds // 60))
    if invalid_wait_order:
        return sum_leg_minutes, None, None, transfer_count
    transfer_wait_minutes = sum(wait_minutes)
    return (
        sum_leg_minutes,
        transfer_wait_minutes,
        sum_leg_minutes + transfer_wait_minutes,
        transfer_count,
    )


def evaluate_option(
    plan: TripPlan,
    option_segments: list[OptionSegment],
    *,
    policy: StationTransferPolicy | None = None,
) -> OptionEvaluation:
    resolved_policy = policy or StationTransferPolicy()
    plan_by_position = {segment.position: segment for segment in plan.segments}
    provided_by_position: dict[int, OptionSegment] = {}
    structural_issues: list[ConstraintIssue] = []
    for option_segment in option_segments:
        position = option_segment.segment_position
        if position not in plan_by_position:
            structural_issues.append(
                make_issue(
                    IssueCode.LEG_COUNT_INVALID,
                    f"提供了计划中不存在的行程段 {position}",
                    segment_position=position,
                )
            )
        elif position in provided_by_position:
            structural_issues.append(
                make_issue(
                    IssueCode.LEG_COUNT_INVALID,
                    f"行程段 {position} 的乘车区间重复提供",
                    segment_position=position,
                )
            )
        else:
            provided_by_position[position] = option_segment
    for position in sorted(plan_by_position):
        if position not in provided_by_position:
            structural_issues.append(
                make_issue(
                    IssueCode.LEG_COUNT_INVALID,
                    f"行程段 {position} 缺少乘车区间",
                    segment_position=position,
                )
            )
    if structural_issues:
        ordered_segments = sorted(
            provided_by_position.values(), key=lambda item: item.segment_position
        )
        option = PlanOption(
            option_id=option_id_for(ordered_segments),
            segments=ordered_segments,
            total_price_fen=None,
            per_passenger_total_fen=None,
            total_travel_minutes=None,
            sum_leg_minutes=0,
            transfer_wait_minutes=None,
            transfer_count=sum(1 for item in ordered_segments if len(item.legs) == 2),
        )
        return OptionEvaluation(
            option=option,
            verdict=OptionVerdict.CONFLICT,
            total_price_fen=None,
            per_passenger_total_fen=None,
            total_travel_minutes=None,
            sum_leg_minutes=0,
            transfer_wait_minutes=None,
            transfer_count=option.transfer_count,
            passenger_costs=[
                PassengerCost(
                    passenger_id=passenger.id,
                    display_name=passenger.display_name,
                    total_fen=None,
                )
                for passenger in plan.passengers
            ],
            conflicts=structural_issues,
        )

    conflicts: list[ConstraintIssue] = []
    pending: list[ConstraintIssue] = []
    passenger_count = len(plan.passengers)
    ordered_plan_segments = sorted(plan.segments, key=lambda item: item.position)
    for plan_segment in ordered_plan_segments:
        option_segment = provided_by_position[plan_segment.position]
        segment_conflicts, segment_pending = check_segment_constraints(
            plan_segment,
            option_segment.legs,
            passenger_count=passenger_count,
            policy=resolved_policy,
        )
        conflicts.extend(segment_conflicts)
        pending.extend(segment_pending)

    for previous, following in zip(
        ordered_plan_segments, ordered_plan_segments[1:], strict=False
    ):
        previous_option = provided_by_position[previous.position]
        following_option = provided_by_position[following.position]
        conflicts.extend(
            check_cross_segment_constraints(
                previous,
                previous_option.legs,
                following,
                following_option.legs,
            )
        )

    segment_costs, passenger_costs, total_price, per_passenger_total = _compute_costs(
        plan, provided_by_position
    )
    budgets = [
        item
        for item in (plan.hard_budget, plan.preferred_budget)
        if item is not None
    ]
    assessments, budget_issues = evaluate_budgets(
        budgets,
        segment_costs,
        passenger_costs,
        total_price,
        per_passenger_total,
    )
    conflicts.extend(budget_issues)

    (
        sum_leg_minutes,
        transfer_wait_minutes,
        total_travel_minutes,
        transfer_count,
    ) = _duration_summary(plan, provided_by_position)
    ordered_options = [
        provided_by_position[position] for position in sorted(provided_by_position)
    ]
    option = PlanOption(
        option_id=option_id_for(ordered_options),
        segments=ordered_options,
        total_price_fen=total_price,
        per_passenger_total_fen=per_passenger_total,
        total_travel_minutes=total_travel_minutes,
        sum_leg_minutes=sum_leg_minutes,
        transfer_wait_minutes=transfer_wait_minutes,
        transfer_count=transfer_count,
    )
    if conflicts:
        verdict = OptionVerdict.CONFLICT
    elif pending:
        verdict = OptionVerdict.UNVERIFIED
    else:
        verdict = OptionVerdict.FEASIBLE
    return OptionEvaluation(
        option=option,
        verdict=verdict,
        total_price_fen=total_price,
        per_passenger_total_fen=per_passenger_total,
        total_travel_minutes=total_travel_minutes,
        sum_leg_minutes=sum_leg_minutes,
        transfer_wait_minutes=transfer_wait_minutes,
        transfer_count=transfer_count,
        passenger_costs=passenger_costs,
        segment_costs=segment_costs,
        budget_assessments=assessments,
        conflicts=conflicts,
        pending=pending,
    )


__all__ = ["evaluate_budgets", "evaluate_option", "option_id_for"]
