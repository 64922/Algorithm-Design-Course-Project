from __future__ import annotations

from datetime import datetime, timedelta

from app.core.time import SHANGHAI_TZ
from app.planning.enums import IssueCode
from app.planning.issues import make_issue
from app.planning.schemas import ConstraintIssue
from app.planning.transfer import StationTransferPolicy, check_transfer_pair
from app.railway.enums import AvailabilityStatus
from app.trips.location_matching import station_matches_location
from app.trips.schemas import PlanLeg, PlanSegment, SegmentConstraints

__all__ = [
    "check_cross_segment_constraints",
    "check_segment_constraints",
    "violates_arrival_before",
    "violates_cross_segment_time_order",
    "violates_departure_after",
    "violates_min_stay",
]


def violates_departure_after(
    departure_at: datetime,
    constraints: SegmentConstraints,
) -> bool:
    return (
        constraints.departure_after is not None
        and departure_at < constraints.departure_after
    )


def violates_arrival_before(
    arrival_at: datetime,
    constraints: SegmentConstraints,
) -> bool:
    return (
        constraints.arrival_before is not None
        and arrival_at > constraints.arrival_before
    )


def violates_cross_segment_time_order(
    previous_arrival: datetime,
    next_departure: datetime,
) -> bool:
    return next_departure < previous_arrival


def violates_min_stay(
    previous_arrival: datetime,
    next_departure: datetime,
    min_stay_minutes: int | None,
) -> bool:
    return min_stay_minutes is not None and next_departure < (
        previous_arrival + timedelta(minutes=min_stay_minutes)
    )


def check_segment_constraints(
    segment: PlanSegment,
    legs: list[PlanLeg],
    *,
    passenger_count: int,
    policy: StationTransferPolicy,
) -> tuple[list[ConstraintIssue], list[ConstraintIssue]]:
    """校验单个行程段候选；返回 (确定的硬冲突, 待核实项)。"""
    conflicts: list[ConstraintIssue] = []
    pending: list[ConstraintIssue] = []
    position = segment.position
    constraints = segment.constraints
    first = legs[0].service_snapshot
    last = legs[-1].service_snapshot
    if not station_matches_location(first.origin_station, segment.origin):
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
    if not station_matches_location(last.destination_station, segment.destination):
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
    if violates_departure_after(first.departure_at, constraints):
        conflicts.append(
            make_issue(
                IssueCode.TIME_WINDOW_VIOLATION,
                f"行程段 {position} 首区间出发时间早于最早出发时间限制",
                segment_position=position,
                leg_position=1,
            )
        )
    if violates_arrival_before(last.arrival_at, constraints):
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
        transfer_check = check_transfer_pair(legs[0], legs[1], policy)
        if not transfer_check.ok:
            conflicts.append(
                make_issue(
                    transfer_check.code or IssueCode.INVALID_TIME_ORDER,
                    transfer_check.message or "换乘校验失败",
                    segment_position=position,
                    leg_position=2,
                )
            )
    return conflicts, pending


def check_cross_segment_constraints(
    previous_segment: PlanSegment,
    previous_legs: list[PlanLeg],
    following_segment: PlanSegment,
    following_legs: list[PlanLeg],
) -> list[ConstraintIssue]:
    """校验相邻段的时间顺序与最短主动停留约束。"""
    issues: list[ConstraintIssue] = []
    previous_arrival = previous_legs[-1].service_snapshot.arrival_at
    next_departure = following_legs[0].service_snapshot.departure_at
    if violates_cross_segment_time_order(previous_arrival, next_departure):
        issues.append(
            make_issue(
                IssueCode.SEGMENT_TIME_ORDER_INVALID,
                (
                    f"行程段 {previous_segment.position} 与 {following_segment.position} "
                    "跨日时间顺序非法：后段出发早于前段到达"
                ),
                segment_position=following_segment.position,
            )
        )
    stay_minutes = previous_segment.constraints.min_stay_minutes
    if violates_min_stay(previous_arrival, next_departure, stay_minutes):
        issues.append(
            make_issue(
                IssueCode.MIN_STAY_NOT_SATISFIED,
                (
                    f"行程段 {previous_segment.position} 后需至少主动停留 "
                    f"{stay_minutes} 分钟，当前停留时间不足"
                ),
                segment_position=following_segment.position,
            )
        )
    return issues
