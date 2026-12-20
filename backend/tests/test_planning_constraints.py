from __future__ import annotations

from datetime import date

import pytest
from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import OptionSegment
from app.planning.transfer import StationTransferPolicy, StationTransferRule
from app.railway.enums import SeatType, TrainType
from app.trips.enums import BudgetMode, BudgetScope


def _single_option(leg, segment=None):
    plan = make_plan(
        [
            segment
            or make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            )
        ],
        passengers=make_passengers(1),
    )
    return plan, [OptionSegment(segment_position=1, legs=[leg])]


def test_feasible_direct_option_costs_duration_and_stable_id() -> None:
    leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 7, 38),
        sh_dt(25, 13, 2),
        train_number="G2368",
        price_fen=37100,
        remaining=2,
    )
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
    )
    option = OptionSegment(segment_position=1, legs=[leg])
    result = evaluate_option(plan, [option])
    assert result.verdict is OptionVerdict.FEASIBLE
    assert result.conflicts == []
    assert result.pending == []
    assert result.total_price_fen == 74200
    assert result.per_passenger_total_fen == 37100
    assert len(result.passenger_costs) == 2
    assert [cost.total_fen for cost in result.passenger_costs] == [37100, 37100]
    assert len(result.segment_costs) == 1
    assert result.segment_costs[0].per_person_fen == 37100
    assert result.segment_costs[0].total_fen == 74200
    assert result.segment_costs[0].passenger_count == 2
    assert result.option.total_price_fen == 74200
    assert result.option.per_passenger_total_fen == 37100
    assert result.option.total_travel_minutes == 324
    assert result.sum_leg_minutes == 324
    assert result.transfer_wait_minutes == 0
    assert result.total_travel_minutes == 324
    assert result.transfer_count == 0
    assert result.budget_assessments == []
    second = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])
    assert second.option.option_id == result.option.option_id
    assert len(result.option.segments[0].legs) == 1
    persisted_leg = result.option.segments[0].legs[0]
    assert persisted_leg.service_snapshot.train_number == "G2368"
    assert persisted_leg.service_snapshot.origin_station.station_code == "HKN"
    assert persisted_leg.service_snapshot.destination_station.station_code == "AOH"
    assert persisted_leg.seat_type is SeatType.SECOND_CLASS
    assert persisted_leg.price_fen == 37100
    assert persisted_leg.source.value == "LOCAL_SIMULATED"
    assert persisted_leg.service_snapshot.queried_at == plan.created_at


def test_availability_and_unknown_price_or_remaining_are_not_feasible() -> None:
    two_left = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=37100, remaining=2
    )
    plan, option = _single_option(two_left)
    plan = make_plan(plan.segments, passengers=make_passengers(3))
    conflict = evaluate_option(plan, option)
    assert conflict.verdict is OptionVerdict.CONFLICT
    assert [issue.code for issue in conflict.conflicts] == [IssueCode.INSUFFICIENT_AVAILABILITY]
    assert "余票" in conflict.conflicts[0].message

    zero_left = make_leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), remaining=0)
    zero_result = evaluate_option(plan, _single_option(zero_left)[1])
    assert zero_result.verdict is OptionVerdict.CONFLICT
    assert zero_result.conflicts[0].code is IssueCode.INSUFFICIENT_AVAILABILITY

    enough = make_leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), remaining=3)
    assert evaluate_option(plan, _single_option(enough)[1]).verdict is OptionVerdict.FEASIBLE

    unknown_remaining = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), remaining=None
    )
    pending = evaluate_option(plan, _single_option(unknown_remaining)[1])
    assert pending.verdict is OptionVerdict.UNVERIFIED
    assert pending.conflicts == []
    assert [issue.code for issue in pending.pending] == [IssueCode.AVAILABILITY_UNKNOWN]
    assert pending.total_price_fen == 30000

    unknown_price_plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
        hard_budget=budget(50000, BudgetScope.TRIP_TOTAL),
    )
    unknown_price = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=None, remaining=5
    )
    price_result = evaluate_option(unknown_price_plan, _single_option(unknown_price)[1])
    assert price_result.verdict is OptionVerdict.UNVERIFIED
    assert price_result.conflicts == []
    assert [issue.code for issue in price_result.pending] == [IssueCode.PRICE_UNKNOWN]
    assert price_result.total_price_fen is None
    assert price_result.per_passenger_total_fen is None
    assert price_result.budget_assessments[0].excluded is False
    assert price_result.budget_assessments[0].actual_fen is None
    assert price_result.budget_assessments[0].within is None

    no_budget = evaluate_option(plan, _single_option(unknown_price)[1])
    assert no_budget.verdict is OptionVerdict.UNVERIFIED


@pytest.mark.parametrize(
    ("scope", "limit", "expected_verdict"),
    [
        (BudgetScope.TRIP_TOTAL, 60000, OptionVerdict.FEASIBLE),
        (BudgetScope.TRIP_TOTAL, 59999, OptionVerdict.CONFLICT),
        (BudgetScope.TRIP_PER_PERSON, 30000, OptionVerdict.FEASIBLE),
        (BudgetScope.TRIP_PER_PERSON, 29999, OptionVerdict.CONFLICT),
        (BudgetScope.SEGMENT_TOTAL, 60000, OptionVerdict.FEASIBLE),
        (BudgetScope.SEGMENT_TOTAL, 59999, OptionVerdict.CONFLICT),
        (BudgetScope.SEGMENT_PER_PERSON, 30000, OptionVerdict.FEASIBLE),
        (BudgetScope.SEGMENT_PER_PERSON, 29999, OptionVerdict.CONFLICT),
    ],
)
def test_hard_budget_scopes_keep_exact_limit_and_exclude_strictly_over(
    scope: BudgetScope, limit: int, expected_verdict: OptionVerdict
) -> None:
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(limit, scope),
    )
    result = evaluate_option(plan, _single_option(leg)[1])
    assert result.verdict is expected_verdict
    if expected_verdict is OptionVerdict.CONFLICT:
        assert [issue.code for issue in result.conflicts] == [IssueCode.HARD_BUDGET_EXCEEDED]
        assert result.budget_assessments[0].excluded is True
        assert result.budget_assessments[0].within is False
        expected_actual = 60000 if scope in (
            BudgetScope.TRIP_TOTAL,
            BudgetScope.SEGMENT_TOTAL,
        ) else 30000
        assert result.budget_assessments[0].actual_fen == expected_actual
    else:
        assert result.conflicts == []
        assert result.budget_assessments[0].excluded is False
        assert result.budget_assessments[0].within is True
        assert "恰好" in result.budget_assessments[0].message or "预算" in (
            result.budget_assessments[0].message
        )


def test_segment_budget_scope_checks_named_or_each_segment_and_per_person_by_passenger() -> None:
    first = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    second = make_leg(
        "AOH", "HKN", sh_dt(27, 14, 30), sh_dt(27, 20, 0), price_fen=10000, remaining=5
    )
    segments = [
        make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)),
        make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 27)),
    ]
    options = [
        OptionSegment(segment_position=1, legs=[first]),
        OptionSegment(segment_position=2, legs=[second]),
    ]
    from app.trips.enums import TripType

    plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(40000, BudgetScope.SEGMENT_TOTAL),
    )
    result = evaluate_option(plan, options)
    assert result.verdict is OptionVerdict.CONFLICT
    assert [(issue.code, issue.segment_position) for issue in result.conflicts] == [
        (IssueCode.HARD_BUDGET_EXCEEDED, 1)
    ]
    assert len(result.budget_assessments) == 2
    assert [item.segment_position for item in result.budget_assessments] == [1, 2]
    assert [item.actual_fen for item in result.budget_assessments] == [60000, 20000]

    per_person_plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(30000, BudgetScope.SEGMENT_PER_PERSON),
    )
    per_person = evaluate_option(per_person_plan, options)
    assert per_person.verdict is OptionVerdict.FEASIBLE
    assert [item.actual_fen for item in per_person.budget_assessments] == [30000, 10000]

    named_plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(20000, BudgetScope.SEGMENT_TOTAL, segment_position=2),
    )
    named = evaluate_option(named_plan, options)
    assert named.verdict is OptionVerdict.FEASIBLE
    assert len(named.budget_assessments) == 1
    assert named.budget_assessments[0].segment_position == 2


def test_preferred_budget_is_reported_but_never_excludes() -> None:
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(70000, BudgetScope.TRIP_TOTAL),
        preferred_budget=budget(50000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    result = evaluate_option(plan, _single_option(leg)[1])
    assert result.verdict is OptionVerdict.FEASIBLE
    assert result.conflicts == []
    preferred = [
        item
        for item in result.budget_assessments
        if item.budget.mode is BudgetMode.PREFERRED
    ]
    assert len(preferred) == 1
    assert preferred[0].actual_fen == 60000
    assert preferred[0].within is False
    assert preferred[0].excluded is False
    assert "偏好" in preferred[0].message and "不排除" in preferred[0].message

    within_plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        preferred_budget=budget(60000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    within = evaluate_option(within_plan, _single_option(leg)[1])
    assert within.verdict is OptionVerdict.FEASIBLE
    assert within.budget_assessments[0].within is True

    hard_exceeded = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(59999, BudgetScope.TRIP_TOTAL),
        preferred_budget=budget(100000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    conflict = evaluate_option(hard_exceeded, _single_option(leg)[1])
    assert conflict.verdict is OptionVerdict.CONFLICT
    assert conflict.conflicts[0].code is IssueCode.HARD_BUDGET_EXCEEDED


def test_train_type_seat_type_location_date_and_time_window_conflicts() -> None:
    segment = make_segment(
        1,
        city_location("武汉"),
        city_location("上海"),
        date(2026, 12, 25),
        train_types=[TrainType.G],
        seat_types=[SeatType.FIRST_CLASS],
        departure_after=sh_dt(25, 8, 0),
        arrival_before=sh_dt(25, 12, 0),
    )
    plan = make_plan([segment], passengers=make_passengers(1))
    bad_leg = make_leg(
        "WHN",
        "AOH",
        sh_dt(25, 9, 0),
        sh_dt(25, 13, 0),
        train_number="D100",
        seat_type=SeatType.SECOND_CLASS,
    )
    result = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[bad_leg])])
    codes = {issue.code for issue in result.conflicts}
    assert IssueCode.TRAIN_TYPE_NOT_ALLOWED in codes
    assert IssueCode.SEAT_TYPE_NOT_ALLOWED in codes
    assert IssueCode.TIME_WINDOW_VIOLATION in codes
    assert result.verdict is OptionVerdict.CONFLICT

    good_leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 9, 0),
        sh_dt(25, 11, 0),
        train_number="G100",
        seat_type=SeatType.FIRST_CLASS,
    )
    good = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[good_leg])])
    assert good.verdict is OptionVerdict.FEASIBLE

    mismatch = make_leg(
        "AOH",
        "HKN",
        sh_dt(25, 9, 0),
        sh_dt(25, 11, 0),
        train_number="G100",
        seat_type=SeatType.FIRST_CLASS,
    )
    mismatch_result = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[mismatch])])
    assert IssueCode.LOCATION_MISMATCH in {issue.code for issue in mismatch_result.conflicts}

    wrong_date = make_leg(
        "HKN",
        "AOH",
        sh_dt(26, 9, 0),
        sh_dt(26, 11, 0),
        train_number="G100",
        seat_type=SeatType.FIRST_CLASS,
    )
    date_result = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[wrong_date])])
    assert IssueCode.DEPARTURE_DATE_MISMATCH in {issue.code for issue in date_result.conflicts}

    too_early = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 7, 0),
        sh_dt(25, 8, 30),
        train_number="G100",
        seat_type=SeatType.FIRST_CLASS,
    )
    early_result = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[too_early])])
    assert IssueCode.TIME_WINDOW_VIOLATION in {issue.code for issue in early_result.conflicts}

    too_late = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 9, 0),
        sh_dt(25, 12, 30),
        train_number="G100",
        seat_type=SeatType.FIRST_CLASS,
    )
    late_result = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[too_late])])
    assert IssueCode.TIME_WINDOW_VIOLATION in {issue.code for issue in late_result.conflicts}


def test_transfer_constraints_wait_window_policy_duration_and_same_city_mismatch() -> None:
    plan = make_plan(
        [
            make_segment(
                1, city_location("北京"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(1),
    )

    def _transfer(outbound_hour: int, outbound_minute: int, hub_out: str = "HKN"):
        inbound = make_leg(
            "BXP",
            "HKN",
            sh_dt(25, 21, 0),
            sh_dt(26, 6, 0),
            position=1,
            train_number="D901",
            price_fen=26000,
            remaining=5,
        )
        outbound = make_leg(
            hub_out,
            "AOH",
            sh_dt(26, outbound_hour, outbound_minute),
            sh_dt(26, outbound_hour + 4, outbound_minute),
            position=2,
            train_number="G2368",
            price_fen=37100,
            remaining=5,
        )
        return OptionSegment(segment_position=1, legs=[inbound, outbound])

    ok = evaluate_option(plan, [_transfer(7, 38)])
    assert ok.verdict is OptionVerdict.FEASIBLE
    assert ok.transfer_count == 1
    assert ok.transfer_wait_minutes == 98
    assert ok.sum_leg_minutes == 540 + 240
    assert ok.total_travel_minutes == 540 + 240 + 98
    assert ok.total_price_fen == 63100

    short = evaluate_option(plan, [_transfer(6, 29)])
    assert IssueCode.TRANSFER_WAIT_TOO_SHORT in {issue.code for issue in short.conflicts}
    assert short.verdict is OptionVerdict.CONFLICT

    long = evaluate_option(plan, [_transfer(9, 1)])
    assert IssueCode.TRANSFER_WAIT_TOO_LONG in {issue.code for issue in long.conflicts}

    same_city = evaluate_option(plan, [_transfer(7, 38, hub_out="WHN")])
    assert IssueCode.TRANSFER_STATION_MISMATCH in {issue.code for issue in same_city.conflicts}

    invalid_order = evaluate_option(plan, [_transfer(5, 0, hub_out="HKN")])
    assert IssueCode.INVALID_TIME_ORDER in {issue.code for issue in invalid_order.conflicts}

    stricter = StationTransferPolicy(
        station_rules=[StationTransferRule(station_code="HKN", min_minutes=45, max_minutes=120)]
    )
    short_strict = evaluate_option(plan, [_transfer(6, 40)], policy=stricter)
    assert short_strict.verdict is OptionVerdict.CONFLICT
    ok_strict = evaluate_option(plan, [_transfer(7, 0)], policy=stricter)
    assert ok_strict.verdict is OptionVerdict.FEASIBLE
    long_strict = evaluate_option(plan, [_transfer(8, 30)], policy=stricter)
    assert long_strict.verdict is OptionVerdict.CONFLICT


def test_active_stay_between_segments_is_excluded_from_travel_duration_and_checked() -> None:
    outbound_leg = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=37100, remaining=5
    )
    return_leg = make_leg(
        "AOH", "HKN", sh_dt(27, 14, 30), sh_dt(27, 20, 0), price_fen=37100, remaining=5
    )
    segments = [
        make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)),
        make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 27)),
    ]
    from app.trips.enums import TripType

    plan = make_plan(segments, passengers=make_passengers(2), trip_type=TripType.ROUND_TRIP)
    options = [
        OptionSegment(segment_position=1, legs=[outbound_leg]),
        OptionSegment(segment_position=2, legs=[return_leg]),
    ]
    result = evaluate_option(plan, options)
    assert result.verdict is OptionVerdict.FEASIBLE
    assert result.sum_leg_minutes == 324 + 330
    assert result.total_travel_minutes == 324 + 330
    assert result.total_price_fen == 2 * (37100 + 37100)

    early_return = make_leg(
        "AOH", "HKN", sh_dt(25, 12, 0), sh_dt(25, 18, 0), price_fen=37100, remaining=5
    )
    early_segments = [
        segments[0],
        make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 25)),
    ]
    invalid_plan = make_plan(
        early_segments,
        passengers=make_passengers(1),
        trip_type=TripType.ROUND_TRIP,
    )
    invalid = evaluate_option(
        invalid_plan,
        [
            OptionSegment(segment_position=1, legs=[outbound_leg]),
            OptionSegment(segment_position=2, legs=[early_return]),
        ],
    )
    assert IssueCode.SEGMENT_TIME_ORDER_INVALID in {issue.code for issue in invalid.conflicts}

    stay_segments = [
        make_segment(
            1,
            city_location("武汉"),
            city_location("上海"),
            date(2026, 12, 25),
            min_stay_minutes=120,
        ),
        make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 25)),
    ]
    stay_plan = make_plan(
        stay_segments,
        passengers=make_passengers(1),
        trip_type=TripType.ROUND_TRIP,
    )
    short_return = make_leg(
        "AOH", "HKN", sh_dt(25, 14, 30), sh_dt(25, 20, 0), price_fen=37100, remaining=5
    )
    stay_conflict = evaluate_option(
        stay_plan,
        [
            OptionSegment(segment_position=1, legs=[outbound_leg]),
            OptionSegment(segment_position=2, legs=[short_return]),
        ],
    )
    assert IssueCode.MIN_STAY_NOT_SATISFIED in {issue.code for issue in stay_conflict.conflicts}


def test_option_segment_requires_one_or_two_legs_and_missing_segment_is_conflict() -> None:
    from pydantic import ValidationError

    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    leg = make_leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2))
    with pytest.raises(ValidationError, match="1～2"):
        OptionSegment(segment_position=1, legs=[])
    with pytest.raises(ValidationError, match="最多两个"):
        OptionSegment(segment_position=1, legs=[leg, leg, leg])
    missing = evaluate_option(plan, [])
    assert missing.verdict is OptionVerdict.CONFLICT
    assert IssueCode.LEG_COUNT_INVALID in {issue.code for issue in missing.conflicts}
