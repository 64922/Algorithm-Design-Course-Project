from __future__ import annotations

import uuid
from datetime import timedelta

from app.core.time import SHANGHAI_TZ
from app.planning.budgeting import evaluate_budgets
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
from app.planning.transfer import StationTransferPolicy, check_transfer_pair
from app.railway.enums import AvailabilityStatus
from app.trips.location_matching import station_matches_location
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
        position = plan_segment.position
        option_segment = provided_by_position[position]
        legs = option_segment.legs
        constraints = plan_segment.constraints
        first = legs[0].service_snapshot
        last = legs[-1].service_snapshot
        if not station_matches_location(first.origin_station, plan_segment.origin):
            conflicts.append(
                make_issue(
                    IssueCode.LOCATION_MISMATCH,
                    (
                        f"行程段 {position} 出发站 {first.origin_station.name}"
                        f"（{first.origin_station.station_code}）与要求出发地不匹配"
                    ),
                    segment_position=position,
                    leg_position=1,
                )
            )
        if not station_matches_location(last.destination_station, plan_segment.destination):
            conflicts.append(
                make_issue(
                    IssueCode.LOCATION_MISMATCH,
                    (
                        f"行程段 {position} 到达站 {last.destination_station.name}"
                        f"（{last.destination_station.station_code}）与要求目的地不匹配"
                    ),
                    segment_position=position,
                    leg_position=len(legs),
                )
            )
        local_departure_date = first.departure_at.astimezone(SHANGHAI_TZ).date()
        if local_departure_date != constraints.departure_date:
            conflicts.append(
                make_issue(
                    IssueCode.DEPARTURE_DATE_MISMATCH,
                    (
                        f"行程段 {position} 首区间出发日期 {local_departure_date.isoformat()} "
                        f"与要求日期 {constraints.departure_date.isoformat()} 不一致"
                    ),
                    segment_position=position,
                    leg_position=1,
                )
            )
        if (
            constraints.departure_after is not None
            and first.departure_at < constraints.departure_after
        ):
            conflicts.append(
                make_issue(
                    IssueCode.TIME_WINDOW_VIOLATION,
                    f"行程段 {position} 首区间出发时间早于最早出发时间限制",
                    segment_position=position,
                    leg_position=1,
                )
            )
        if (
            constraints.arrival_before is not None
            and last.arrival_at > constraints.arrival_before
        ):
            conflicts.append(
                make_issue(
                    IssueCode.TIME_WINDOW_VIOLATION,
                    f"行程段 {position} 末区间到达时间晚于最晚到达时间限制",
                    segment_position=position,
                    leg_position=len(legs),
                )
            )
        allowed_train_types = set(constraints.train_types or [])
        allowed_seat_types = set(constraints.seat_types or [])
        for leg in legs:
            snapshot = leg.service_snapshot
            if allowed_train_types and snapshot.train_type not in allowed_train_types:
                conflicts.append(
                    make_issue(
                        IssueCode.TRAIN_TYPE_NOT_ALLOWED,
                        (
                            f"行程段 {position} 区间 {leg.position} 车次 "
                            f"{snapshot.train_number} 车型不符合要求"
                        ),
                        segment_position=position,
                        leg_position=leg.position,
                    )
                )
            if allowed_seat_types and leg.seat_type not in allowed_seat_types:
                conflicts.append(
                    make_issue(
                        IssueCode.SEAT_TYPE_NOT_ALLOWED,
                        (
                            f"行程段 {position} 区间 {leg.position} 车次 "
                            f"{snapshot.train_number} 席别不符合要求"
                        ),
                        segment_position=position,
                        leg_position=leg.position,
                    )
                )
            if snapshot.availability is AvailabilityStatus.AVAILABLE:
                if snapshot.remaining is None:
                    pending.append(
                        make_issue(
                            IssueCode.AVAILABILITY_UNKNOWN,
                            (
                                f"行程段 {position} 区间 {leg.position} 车次 "
                                f"{snapshot.train_number} 余票未知，待核实（不视为无票或可行）"
                            ),
                            segment_position=position,
                            leg_position=leg.position,
                        )
                    )
                elif snapshot.remaining < passenger_count:
                    conflicts.append(
                        make_issue(
                            IssueCode.INSUFFICIENT_AVAILABILITY,
                            (
                                f"行程段 {position} 区间 {leg.position} 车次 "
                                f"{snapshot.train_number} 余票不足：需要 {passenger_count} 人，"
                                f"余票 {snapshot.remaining} 张"
                            ),
                            segment_position=position,
                            leg_position=leg.position,
                        )
                    )
            elif snapshot.availability in {
                AvailabilityStatus.INSUFFICIENT,
                AvailabilityStatus.NOT_OFFERED,
            }:
                label = (
                    "不提供该席别"
                    if snapshot.availability is AvailabilityStatus.NOT_OFFERED
                    else "不足"
                )
                conflicts.append(
                    make_issue(
                        IssueCode.INSUFFICIENT_AVAILABILITY,
                        (
                            f"行程段 {position} 区间 {leg.position} 车次 "
                            f"{snapshot.train_number} 余票状态{label}：需要 {passenger_count} 人"
                        ),
                        segment_position=position,
                        leg_position=leg.position,
                    )
                )
            else:
                pending.append(
                    make_issue(
                        IssueCode.AVAILABILITY_UNKNOWN,
                        (
                            f"行程段 {position} 区间 {leg.position} 车次 "
                            f"{snapshot.train_number} 余票状态未知，待核实（不视为无票或可行）"
                        ),
                        segment_position=position,
                        leg_position=leg.position,
                    )
                )
            if leg.price_fen is None:
                pending.append(
                    make_issue(
                        IssueCode.PRICE_UNKNOWN,
                        (
                            f"行程段 {position} 区间 {leg.position} 车次 "
                            f"{snapshot.train_number} 票价未知，待核实（不用于硬性排除）"
                        ),
                        segment_position=position,
                        leg_position=leg.position,
                    )
                )
        if len(legs) == 2:
            transfer_check = check_transfer_pair(legs[0], legs[1], resolved_policy)
            if not transfer_check.ok:
                conflicts.append(
                    make_issue(
                        transfer_check.code or IssueCode.INVALID_TIME_ORDER,
                        transfer_check.message or "换乘校验失败",
                        segment_position=position,
                        leg_position=2,
                    )
                )

    for previous, following in zip(
        ordered_plan_segments, ordered_plan_segments[1:], strict=False
    ):
        previous_option = provided_by_position[previous.position]
        following_option = provided_by_position[following.position]
        previous_arrival = previous_option.legs[-1].service_snapshot.arrival_at
        next_departure = following_option.legs[0].service_snapshot.departure_at
        if next_departure < previous_arrival:
            conflicts.append(
                make_issue(
                    IssueCode.SEGMENT_TIME_ORDER_INVALID,
                    (
                        f"行程段 {previous.position} 与 {following.position} 跨日时间顺序非法："
                        "后段出发早于前段到达"
                    ),
                    segment_position=following.position,
                )
            )
        stay_minutes = previous.constraints.min_stay_minutes
        if stay_minutes is not None and next_departure < previous_arrival + timedelta(
            minutes=stay_minutes
        ):
            conflicts.append(
                make_issue(
                    IssueCode.MIN_STAY_NOT_SATISFIED,
                    (
                        f"行程段 {previous.position} 后需至少主动停留 {stay_minutes} 分钟，"
                        "当前停留时间不足"
                    ),
                    segment_position=following.position,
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
