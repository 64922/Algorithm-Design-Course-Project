from __future__ import annotations

from datetime import date

from planning_support import (
    city_location,
    leg_from_train,
    make_passengers,
    make_plan,
    make_segment,
    make_train,
    sh_dt,
)

from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import OptionSegment
from app.railway.enums import SEAT_TYPE_NAMES, AvailabilityStatus, SeatType
from app.railway.schemas import SeatOffer


def _leg_with(
    *,
    availability: AvailabilityStatus,
    remaining: int | None,
    price_fen: int | None = 10000,
    train_number: str = "G1",
):
    offer = SeatOffer(
        seat_type=SeatType.SECOND_CLASS,
        seat_type_name=SEAT_TYPE_NAMES[SeatType.SECOND_CLASS],
        price_fen=price_fen,
        availability=availability,
        remaining=remaining,
        required_passengers=1,
    )
    train = make_train(
        train_number,
        "HKN",
        "AOH",
        sh_dt(25, 7, 38),
        sh_dt(25, 13, 2),
        seats=[offer],
    )
    return leg_from_train(train, SeatType.SECOND_CLASS)


def _evaluate(leg, passengers: int = 1):
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(passengers),
    )
    return evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])


def test_explicit_insufficient_or_not_offered_status_conflicts_even_with_remaining() -> None:
    insufficient = _evaluate(
        _leg_with(availability=AvailabilityStatus.INSUFFICIENT, remaining=10)
    )
    assert insufficient.verdict is OptionVerdict.CONFLICT
    assert [issue.code for issue in insufficient.conflicts] == [
        IssueCode.INSUFFICIENT_AVAILABILITY
    ]

    not_offered = _evaluate(
        _leg_with(availability=AvailabilityStatus.NOT_OFFERED, remaining=10)
    )
    assert not_offered.verdict is OptionVerdict.CONFLICT
    assert [issue.code for issue in not_offered.conflicts] == [
        IssueCode.INSUFFICIENT_AVAILABILITY
    ]


def test_unknown_availability_stays_unverified_even_when_remaining_has_value() -> None:
    unknown = _evaluate(
        _leg_with(availability=AvailabilityStatus.UNKNOWN, remaining=10)
    )
    assert unknown.verdict is OptionVerdict.UNVERIFIED
    assert unknown.conflicts == []
    assert [issue.code for issue in unknown.pending] == [IssueCode.AVAILABILITY_UNKNOWN]
    assert unknown.total_price_fen == 10000


def test_available_status_with_missing_or_short_remaining_is_conservative() -> None:
    missing_remaining = _evaluate(
        _leg_with(availability=AvailabilityStatus.AVAILABLE, remaining=None)
    )
    assert missing_remaining.verdict is OptionVerdict.UNVERIFIED
    assert missing_remaining.conflicts == []
    assert [issue.code for issue in missing_remaining.pending] == [
        IssueCode.AVAILABILITY_UNKNOWN
    ]

    short_remaining = _evaluate(
        _leg_with(availability=AvailabilityStatus.AVAILABLE, remaining=2),
        passengers=3,
    )
    assert short_remaining.verdict is OptionVerdict.CONFLICT
    assert [issue.code for issue in short_remaining.conflicts] == [
        IssueCode.INSUFFICIENT_AVAILABILITY
    ]


def test_unknown_availability_and_price_remain_pending_together() -> None:
    leg = _leg_with(
        availability=AvailabilityStatus.UNKNOWN,
        remaining=5,
        price_fen=None,
    )
    result = _evaluate(leg)
    assert result.verdict is OptionVerdict.UNVERIFIED
    assert result.conflicts == []
    assert {issue.code for issue in result.pending} == {
        IssueCode.AVAILABILITY_UNKNOWN,
        IssueCode.PRICE_UNKNOWN,
    }
