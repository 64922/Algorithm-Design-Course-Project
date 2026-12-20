from __future__ import annotations

from datetime import date

from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)
from planning_support import single_option as _single_option

from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import OptionSegment
from app.railway.enums import SeatType, TrainType
from app.trips.enums import BudgetScope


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
