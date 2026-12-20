from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus, TrainType
from app.railway.schemas import SearchTrainsInput
from app.railway.seed import seed_simulated_railway
from app.railway.service import RailwayQueryService

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _service(settings: Settings) -> tuple[Database, RailwayQueryService]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    return database, RailwayQueryService(database, clock=lambda: FIXED_NOW)


def _search(settings: Settings, **overrides: object):  # noqa: ANN202
    database, service = _service(settings)
    payload_data: dict[str, object] = {
        "origin": "武汉",
        "destination": "上海",
        "departure_date": "2026-12-25",
        "passenger_count": 2,
    }
    payload_data.update(overrides)
    try:
        return service.search_trains(SearchTrainsInput.model_validate(payload_data))
    finally:
        database.dispose()


def test_search_city_scope_returns_sorted_trains_with_complete_fields(
    settings: Settings,
) -> None:
    result = _search(settings)

    assert result.status is ToolStatus.SUCCESS
    assert result.error is None
    assert result.missing_fields == []
    assert result.data is not None
    assert result.data.source is DataSource.LOCAL_SIMULATED
    assert result.data.queried_at == FIXED_NOW
    assert result.data.departure_date == "2026-12-25"
    assert result.data.passenger_count == 2
    trains = result.data.items
    assert [train.train_number for train in trains] == ["G2368", "D3012", "G1022", "D3096"]

    g2368 = trains[0]
    assert g2368.train_type is TrainType.G
    assert g2368.train_type_name == "高铁"
    assert g2368.origin_station.name == "汉口"
    assert g2368.origin_station.station_code == "HKN"
    assert g2368.origin_station.city == "武汉"
    assert g2368.destination_station.name == "上海虹桥"
    assert g2368.destination_station.station_code == "AOH"
    assert g2368.departure_at == datetime(2026, 12, 25, 7, 38, tzinfo=SHANGHAI)
    assert g2368.arrival_at == datetime(2026, 12, 25, 13, 2, tzinfo=SHANGHAI)
    assert g2368.arrival_at.tzinfo is not None
    assert g2368.duration_minutes == 324
    assert g2368.source is DataSource.LOCAL_SIMULATED
    assert g2368.queried_at == FIXED_NOW
    assert [seat.seat_type for seat in g2368.seats] == [
        SeatType.BUSINESS_CLASS,
        SeatType.FIRST_CLASS,
        SeatType.SECOND_CLASS,
        SeatType.NO_SEAT,
    ]
    second = next(seat for seat in g2368.seats if seat.seat_type is SeatType.SECOND_CLASS)
    assert second.seat_type_name == "二等座"
    assert second.price_fen == 37100
    assert second.remaining == 2
    assert second.required_passengers == 2
    assert second.availability is AvailabilityStatus.AVAILABLE
    no_seat = next(seat for seat in g2368.seats if seat.seat_type is SeatType.NO_SEAT)
    assert no_seat.remaining is None
    assert no_seat.price_fen == 37100
    assert no_seat.availability is AvailabilityStatus.UNKNOWN

    assert [str(train.candidate_id) for train in trains] == [
        str(train.candidate_id) for train in trains
    ]
    assert len({train.candidate_id for train in trains}) == 4

    d3012 = trains[1]
    assert d3012.train_type is TrainType.D
    assert d3012.origin_station.name == "武汉东"
    assert d3012.origin_station.station_code == "WDN"
    assert d3012.destination_station.name == "上海南"
    assert d3012.destination_station.station_code == "SNH"
    assert d3012.duration_minutes == 365

    g1022 = trains[2]
    assert g1022.origin_station.name == "武汉"
    assert g1022.destination_station.name == "上海虹桥"
    business = next(seat for seat in g1022.seats if seat.seat_type is SeatType.BUSINESS_CLASS)
    assert business.price_fen is None
    assert business.remaining is None
    assert business.availability is AvailabilityStatus.UNKNOWN
    first = next(seat for seat in g1022.seats if seat.seat_type is SeatType.FIRST_CLASS)
    assert first.remaining == 0
    assert first.availability is AvailabilityStatus.INSUFFICIENT


def test_search_cross_midnight_arrival_and_duration(settings: Settings) -> None:
    result = _search(settings)

    assert result.data is not None
    overnight = next(train for train in result.data.items if train.train_number == "D3096")
    assert overnight.departure_at.astimezone(SHANGHAI) == datetime(
        2026, 12, 25, 22, 30, tzinfo=SHANGHAI
    )
    assert overnight.arrival_at.astimezone(SHANGHAI) == datetime(
        2026, 12, 26, 6, 30, tzinfo=SHANGHAI
    )
    assert overnight.arrival_at.astimezone(SHANGHAI).date() == date(2026, 12, 26)
    assert overnight.duration_minutes == 480
    assert overnight.arrival_at > overnight.departure_at


def test_search_departure_date_uses_asia_shanghai_business_day(settings: Settings) -> None:
    next_day = _search(settings, departure_date="2026-12-26")
    assert next_day.status is ToolStatus.SUCCESS
    assert next_day.data is not None
    assert [train.train_number for train in next_day.data.items] == [
        "G2368",
        "D3012",
        "G1022",
        "D3096",
    ]

    outside = _search(settings, departure_date="2027-01-05")
    assert outside.status is ToolStatus.NO_RESULT
    assert outside.data is not None
    assert outside.data.items == []
    assert outside.error is None
    assert outside.data.queried_at == FIXED_NOW


def test_search_specific_stations_filter_to_that_station_only(settings: Settings) -> None:
    exact = _search(settings, origin="汉口", destination="上海虹桥")
    assert exact.status is ToolStatus.SUCCESS
    assert exact.data is not None
    assert [train.train_number for train in exact.data.items] == ["G2368"]

    wuhan_station = _search(settings, origin="武汉站", destination="上海虹桥")
    assert wuhan_station.status is ToolStatus.SUCCESS
    assert wuhan_station.data is not None
    assert [train.train_number for train in wuhan_station.data.items] == ["G1022"]

    partial_unique = _search(settings, origin="汉口", destination="虹桥")
    assert partial_unique.status is ToolStatus.SUCCESS
    assert partial_unique.data is not None
    assert [train.train_number for train in partial_unique.data.items] == ["G2368"]

    no_route = _search(settings, origin="汉口", destination="上海南")
    assert no_route.status is ToolStatus.NO_RESULT
    assert no_route.data is not None
    assert no_route.data.items == []


def test_search_filters_train_types_and_seat_types(settings: Settings) -> None:
    high_speed = _search(settings, train_types=["G"])
    assert high_speed.data is not None
    assert [train.train_number for train in high_speed.data.items] == ["G2368", "G1022"]
    assert all(train.train_type is TrainType.G for train in high_speed.data.items)

    d_trains = _search(settings, train_types=["D"])
    assert d_trains.data is not None
    assert [train.train_number for train in d_trains.data.items] == ["D3012", "D3096"]

    none_type = _search(settings, train_types=["Z"])
    assert none_type.status is ToolStatus.NO_RESULT
    assert none_type.data is not None
    assert none_type.data.items == []

    business = _search(settings, seat_types=["BUSINESS_CLASS"])
    assert business.status is ToolStatus.SUCCESS
    assert business.data is not None
    assert [train.train_number for train in business.data.items] == ["G2368", "G1022"]
    for train in business.data.items:
        assert [seat.seat_type for seat in train.seats] == [SeatType.BUSINESS_CLASS]

    sleeper = _search(settings, seat_types=["SOFT_SLEEPER"])
    assert sleeper.data is not None
    assert [train.train_number for train in sleeper.data.items] == ["D3096"]
    assert [seat.seat_type for seat in sleeper.data.items[0].seats] == [
        SeatType.SOFT_SLEEPER
    ]

    combined = _search(settings, train_types=["D"], seat_types=["SECOND_CLASS"])
    assert combined.data is not None
    assert [train.train_number for train in combined.data.items] == ["D3012", "D3096"]


def test_search_departure_after_and_arrival_before_are_comparable_across_timezones(
    settings: Settings,
) -> None:
    after_2200 = _search(
        settings,
        departure_after="2026-12-25T22:00:00+08:00",
    )
    assert after_2200.data is not None
    assert [train.train_number for train in after_2200.data.items] == ["D3096"]

    boundary_after = _search(
        settings,
        departure_after="2026-12-25T22:30:00+08:00",
    )
    assert boundary_after.data is not None
    assert [train.train_number for train in boundary_after.data.items] == ["D3096"]

    after_utc = _search(settings, departure_after="2026-12-25T14:30:00Z")
    assert after_utc.data is not None
    assert [train.train_number for train in after_utc.data.items] == ["D3096"]

    before_early_afternoon = _search(
        settings,
        arrival_before="2026-12-25T13:10:00+08:00",
    )
    assert before_early_afternoon.data is not None
    assert [train.train_number for train in before_early_afternoon.data.items] == ["G2368"]

    before_too_early = _search(
        settings,
        arrival_before="2026-12-25T13:00:00+08:00",
    )
    assert before_too_early.status is ToolStatus.NO_RESULT
    assert before_too_early.data is not None
    assert before_too_early.data.items == []

    before_overnight = _search(
        settings,
        arrival_before="2026-12-26T06:30:00+08:00",
    )
    assert before_overnight.data is not None
    assert "D3096" in [train.train_number for train in before_overnight.data.items]

    before_overnight_too_early = _search(
        settings,
        arrival_before="2026-12-26T06:29:00+08:00",
    )
    assert before_overnight_too_early.data is not None
    assert "D3096" not in [
        train.train_number for train in before_overnight_too_early.data.items
    ]

    empty_window = _search(settings, departure_after="2026-12-26T00:00:00+08:00")
    assert empty_window.status is ToolStatus.NO_RESULT
    assert empty_window.data is not None
    assert empty_window.data.items == []


def test_search_three_passengers_with_two_remaining_tickets_is_not_feasible(
    settings: Settings,
) -> None:
    result = _search(settings, passenger_count=3)
    assert result.status is ToolStatus.SUCCESS
    assert result.data is not None
    g2368 = next(train for train in result.data.items if train.train_number == "G2368")
    second = next(seat for seat in g2368.seats if seat.seat_type is SeatType.SECOND_CLASS)
    assert second.remaining == 2
    assert second.required_passengers == 3
    assert second.availability is AvailabilityStatus.INSUFFICIENT
    no_seat = next(seat for seat in g2368.seats if seat.seat_type is SeatType.NO_SEAT)
    assert no_seat.availability is AvailabilityStatus.UNKNOWN

    for count in (1, 5):
        boundary = _search(settings, passenger_count=count)
        assert boundary.status is ToolStatus.SUCCESS
        assert boundary.data is not None
        assert boundary.data.passenger_count == count

    five = _search(settings, passenger_count=5)
    assert five.data is not None
    g2368_five = next(train for train in five.data.items if train.train_number == "G2368")
    second_five = next(
        seat for seat in g2368_five.seats if seat.seat_type is SeatType.SECOND_CLASS
    )
    assert second_five.availability is AvailabilityStatus.INSUFFICIENT


def test_search_validates_passenger_count_and_date_and_naive_times() -> None:
    base: dict[str, object] = {
        "origin": "武汉",
        "destination": "上海",
        "departure_date": "2026-12-25",
        "passenger_count": 2,
    }
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "passenger_count": 0})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "passenger_count": 6})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "passenger_count": True})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "departure_date": "2026/12/25"})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "departure_date": "2026-02-30"})
    with pytest.raises(ValidationError) as naive_departure:
        SearchTrainsInput.model_validate({**base, "departure_after": "2026-12-25T09:00:00"})
    assert "时区" in str(naive_departure.value)
    with pytest.raises(ValidationError) as naive_arrival:
        SearchTrainsInput.model_validate({**base, "arrival_before": "2026-12-25 12:00:00"})
    assert "时区" in str(naive_arrival.value)
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "extra_field": "x"})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "origin": "   "})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "train_types": ["X"]})
    with pytest.raises(ValidationError):
        SearchTrainsInput.model_validate({**base, "seat_types": ["VIP"]})


def test_search_ambiguous_location_returns_needs_input_candidates(settings: Settings) -> None:
    origin_ambiguous = _search(settings, origin="南")
    assert origin_ambiguous.status is ToolStatus.NEEDS_INPUT
    assert origin_ambiguous.missing_fields == ["origin"]
    assert origin_ambiguous.data is not None
    assert origin_ambiguous.data.items == []
    assert len(origin_ambiguous.data.location_candidates) >= 2
    assert origin_ambiguous.error is None

    destination_ambiguous = _search(settings, destination="州")
    assert destination_ambiguous.status is ToolStatus.NEEDS_INPUT
    assert destination_ambiguous.missing_fields == ["destination"]
    assert destination_ambiguous.data is not None
    assert len(destination_ambiguous.data.location_candidates) >= 2

    both_ambiguous = _search(settings, origin="南", destination="州")
    assert both_ambiguous.status is ToolStatus.NEEDS_INPUT
    assert both_ambiguous.missing_fields == ["origin", "destination"]
    assert both_ambiguous.data is not None
    assert len(both_ambiguous.data.location_candidates) >= 4


def test_search_unknown_location_is_no_result_not_unavailable(settings: Settings) -> None:
    result = _search(settings, origin="纽约")
    assert result.status is ToolStatus.NO_RESULT
    assert result.data is not None
    assert result.data.items == []
    assert result.error is None


def test_search_uninitialized_or_failing_database_is_unavailable(settings: Settings) -> None:
    database = Database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            )
        )
    finally:
        database.dispose()
    assert result.status is ToolStatus.UNAVAILABLE
    assert result.data is None
    assert result.error is not None
    assert result.error.retryable is True

    class _FailingSessions:
        def session(self):  # noqa: ANN201
            raise OperationalError("SELECT secret FROM /private.db", {}, Exception("secret"))

    failing = RailwayQueryService(_FailingSessions(), clock=lambda: FIXED_NOW)
    failed = failing.search_trains(
        SearchTrainsInput(
            origin="武汉",
            destination="上海",
            departure_date="2026-12-25",
            passenger_count=2,
        )
    )
    assert failed.status is ToolStatus.UNAVAILABLE
    assert failed.data is None
    assert "secret" not in failed.model_dump_json().lower()
    assert "/private.db" not in failed.model_dump_json()
