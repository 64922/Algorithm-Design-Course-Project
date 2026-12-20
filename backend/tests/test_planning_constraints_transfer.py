from __future__ import annotations

from datetime import date

import pytest
from planning_support import (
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
