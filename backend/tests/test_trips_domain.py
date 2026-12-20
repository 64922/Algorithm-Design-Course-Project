from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest
from pydantic import ValidationError
from trips_test_support import (
    _city_location,
    _draft,
    _leg,
    _local,
    _segment,
    _station_location,
)

from app.core.time import to_utc
from app.railway.enums import DataSource, SeatType
from app.trips.enums import BudgetMode, BudgetScope, TripType
from app.trips.schemas import (
    BudgetSpec,
    PlanConstraints,
    PlanLeg,
    SegmentConstraints,
    TripDraft,
)


def test_trip_draft_rejects_boundary_and_unknown_field_violations() -> None:
    pid = uuid.uuid4()
    with pytest.raises(ValidationError, match="1～5"):
        _draft()
    with pytest.raises(ValidationError, match="1～5"):
        _draft(*[uuid.uuid4() for _ in range(6)])
    with pytest.raises(ValidationError, match="重复"):
        _draft(pid, pid)
    with pytest.raises(ValidationError, match="1～4"):
        _draft(pid, segments=[])
    with pytest.raises(ValidationError, match="1～4"):
        _draft(
            pid,
            segments=[
                _segment(index, _city_location("武汉"), _city_location("上海"))
                for index in range(1, 6)
            ],
        )
    with pytest.raises(ValidationError, match="有序"):
        _draft(
            pid,
            segments=[
                _segment(2, _city_location("武汉"), _city_location("上海")),
                _segment(1, _city_location("上海"), _city_location("武汉")),
            ],
        )
    with pytest.raises(ValidationError, match="1～4"):
        _segment(5, _city_location("武汉"), _city_location("上海"))

    base_segment = _segment(1, _city_location("武汉"), _city_location("上海"))
    three_legs = [
        _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=1),
        _leg("NKH", "AOH", _local(25, 11), _local(25, 12), position=2),
    ]
    with pytest.raises(ValidationError, match="最多两个"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                *three_legs,
                PlanLeg.model_construct(
                    position=3,
                    service_snapshot=three_legs[0].service_snapshot,
                    seat_type=SeatType.SECOND_CLASS,
                    price_fen=1,
                    source=DataSource.LOCAL_SIMULATED,
                ),
            ],
        )
    with pytest.raises(ValidationError, match="有序"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=2),
                _leg("NKH", "AOH", _local(25, 11), _local(25, 12), position=1),
            ],
        )

    with pytest.raises(ValidationError):
        TripDraft(
            title="x",
            trip_type=TripType.ONE_WAY,
            passenger_ids=[pid],
            segments=[base_segment],
            unknown_field=1,
        )
    with pytest.raises(ValidationError):
        SegmentConstraints(departure_date=date(2026, 12, 25), unknown=1)
    with pytest.raises(ValidationError):
        _draft(pid, segments=[base_segment], hard_budget={"amount_fen": 100})
    for bad_amount in (True, 1.5, "100", -1):
        with pytest.raises(ValidationError):
            BudgetSpec(amount_fen=bad_amount, scope=BudgetScope.TRIP_TOTAL)  # type: ignore[arg-type]


def test_trip_types_model_one_way_round_trip_and_multi_city() -> None:
    pid = uuid.uuid4()
    one_way = _segment(1, _city_location("武汉"), _city_location("上海"))
    assert _draft(pid, segments=[one_way], trip_type=TripType.ONE_WAY).trip_type is TripType.ONE_WAY

    outbound = _segment(1, _city_location("武汉"), _city_location("上海"))
    inbound = _segment(2, _city_location("上海"), _city_location("武汉"))
    round_trip = _draft(
        pid,
        segments=[outbound, inbound],
        trip_type=TripType.ROUND_TRIP,
    )
    assert [segment.position for segment in round_trip.segments] == [1, 2]
    with pytest.raises(ValidationError, match="往返"):
        _draft(pid, segments=[outbound], trip_type=TripType.ROUND_TRIP)
    with pytest.raises(ValidationError, match="往返"):
        _draft(
            pid,
            segments=[outbound, _segment(2, _city_location("上海"), _city_location("南京"))],
            trip_type=TripType.ROUND_TRIP,
        )

    multi = _draft(
        pid,
        segments=[
            _segment(1, _city_location("武汉"), _city_location("南京")),
            _segment(2, _city_location("南京"), _city_location("上海")),
            _segment(3, _city_location("上海"), _city_location("北京")),
        ],
        trip_type=TripType.MULTI_CITY,
    )
    assert len(multi.segments) == 3
    with pytest.raises(ValidationError, match="衔接"):
        _draft(
            pid,
            segments=[
                _segment(1, _city_location("武汉"), _city_location("南京")),
                _segment(2, _city_location("上海"), _city_location("北京")),
            ],
            trip_type=TripType.MULTI_CITY,
        )


def test_segment_legs_validate_stations_same_station_transfer_and_cross_midnight() -> None:
    with pytest.raises(ValidationError, match="换乘"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "WHN", _local(25, 7), _local(25, 9), position=1),
                _leg("HKN", "AOH", _local(25, 10), _local(25, 12), position=2),
            ],
        )
    with pytest.raises(ValidationError, match="区间时间"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=1),
                _leg("NKH", "AOH", _local(25, 9), _local(25, 12), position=2),
            ],
        )
    with pytest.raises(ValidationError, match="站点"):
        _segment(
            1,
            _station_location("HKN"),
            _city_location("上海"),
            legs=[_leg("WHN", "AOH", _local(25, 9), _local(25, 13))],
        )
    with pytest.raises(ValidationError, match="日期"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            departure_date=date(2026, 12, 26),
            legs=[_leg("HKN", "AOH", _local(25, 7), _local(25, 12))],
        )

    cross_midnight = _leg(
        "HKN",
        "AOH",
        _local(25, 22, 30),
        _local(26, 6, 30),
    )
    assert cross_midnight.service_snapshot.arrival_at == to_utc(_local(26, 6, 30))
    cross_segment = _segment(
        1,
        _station_location("HKN"),
        _station_location("AOH"),
        legs=[cross_midnight],
    )
    assert cross_segment.legs[0].service_snapshot.arrival_at > (
        cross_segment.legs[0].service_snapshot.departure_at
    )

    with pytest.raises(ValidationError, match="时区"):
        SegmentConstraints(
            departure_date=date(2026, 12, 25),
            departure_after=datetime(2026, 12, 25, 7, 0),
        )


def test_segments_validate_cross_day_active_stay_and_min_stay() -> None:
    pid = uuid.uuid4()
    outbound = _segment(
        1,
        _city_location("武汉"),
        _city_location("上海"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("HKN", "AOH", _local(25, 7, 38), _local(25, 13, 2))],
    )
    stay_return = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 27),
        legs=[_leg("AOH", "HKN", _local(27, 14, 30), _local(27, 20))],
    )
    round_trip = _draft(pid, segments=[outbound, stay_return], trip_type=TripType.ROUND_TRIP)
    assert round_trip.segments[1].constraints.departure_date == date(2026, 12, 27)

    too_early = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 12, 0), _local(25, 18))],
    )
    with pytest.raises(ValidationError, match="时间顺序"):
        _draft(pid, segments=[outbound, too_early], trip_type=TripType.ROUND_TRIP)

    short_stay_outbound = _segment(
        1,
        _city_location("武汉"),
        _city_location("上海"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("HKN", "AOH", _local(25, 7, 38), _local(25, 13, 2))],
        min_stay_minutes=120,
    )
    too_short = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 14, 30), _local(25, 20))],
    )
    with pytest.raises(ValidationError, match="停留"):
        _draft(
            pid,
            segments=[short_stay_outbound, too_short],
            trip_type=TripType.ROUND_TRIP,
        )
    exact_stay = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 15, 2), _local(25, 20))],
    )
    accepted = _draft(
        pid,
        segments=[short_stay_outbound, exact_stay],
        trip_type=TripType.ROUND_TRIP,
    )
    assert len(accepted.segments) == 2


def test_budgets_validate_scope_mode_and_segment_position() -> None:
    pid = uuid.uuid4()
    segment = _segment(1, _city_location("武汉"), _city_location("上海"))
    hard = BudgetSpec(amount_fen=74200, scope=BudgetScope.TRIP_TOTAL, mode=BudgetMode.HARD)
    preferred = BudgetSpec(
        amount_fen=50000,
        scope=BudgetScope.TRIP_PER_PERSON,
        mode=BudgetMode.PREFERRED,
    )
    draft = _draft(
        pid,
        segments=[segment],
        hard_budget=hard,
        preferred_budget=preferred,
    )
    assert draft.hard_budget == hard
    assert draft.preferred_budget == preferred
    with pytest.raises(ValidationError, match="HARD"):
        _draft(
            pid,
            segments=[segment],
            hard_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.TRIP_TOTAL,
                mode=BudgetMode.PREFERRED,
            ),
        )
    with pytest.raises(ValidationError, match="PREFERRED"):
        _draft(
            pid,
            segments=[segment],
            preferred_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.TRIP_TOTAL,
                mode=BudgetMode.HARD,
            ),
        )
    for scope in (
        BudgetScope.TRIP_TOTAL,
        BudgetScope.TRIP_PER_PERSON,
        BudgetScope.SEGMENT_TOTAL,
        BudgetScope.SEGMENT_PER_PERSON,
    ):
        budget = BudgetSpec(amount_fen=100, scope=scope)
        assert budget.scope is scope
    segment_budget = BudgetSpec(
        amount_fen=100,
        scope=BudgetScope.SEGMENT_TOTAL,
        segment_position=1,
    )
    assert _draft(pid, segments=[segment], hard_budget=segment_budget).hard_budget is not None
    with pytest.raises(ValidationError, match="单段"):
        BudgetSpec(amount_fen=100, scope=BudgetScope.TRIP_TOTAL, segment_position=1)
    with pytest.raises(ValidationError, match="行程段"):
        _draft(
            pid,
            segments=[segment],
            hard_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.SEGMENT_PER_PERSON,
                segment_position=2,
            ),
        )
    with pytest.raises(ValidationError):
        PlanConstraints(unknown=True)
