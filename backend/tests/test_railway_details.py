from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus
from app.railway.models import SimulatedService
from app.railway.schemas import (
    GetTrainDetailsInput,
    SearchTrainsInput,
    validate_stored_stops,
)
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


def _candidate_id(settings: Settings, train_number: str) -> uuid.UUID:
    database, service = _service(settings)
    try:
        result = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            )
        )
        assert result.data is not None
        return next(
            train.candidate_id
            for train in result.data.items
            if train.train_number == train_number
        )
    finally:
        database.dispose()


def test_get_train_details_returns_train_and_ordered_stops(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        search_result = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            )
        )
        assert search_result.data is not None
        candidate = next(
            train
            for train in search_result.data.items
            if train.train_number == "G2368"
        )
        details = service.get_train_details(
            GetTrainDetailsInput(candidate_id=candidate.candidate_id)
        )
    finally:
        database.dispose()

    assert details.status is ToolStatus.SUCCESS
    assert details.error is None
    assert details.data is not None
    assert details.data.source is DataSource.LOCAL_SIMULATED
    assert details.data.queried_at == FIXED_NOW
    assert details.data.train.candidate_id == candidate.candidate_id
    assert details.data.train.train_number == "G2368"
    assert details.data.train.departure_at == candidate.departure_at
    assert details.data.train.arrival_at == candidate.arrival_at
    assert details.data.train.duration_minutes == 324
    assert details.data.train.queried_at == FIXED_NOW
    assert details.data.train.origin_station.station_code == "HKN"
    assert details.data.train.destination_station.station_code == "AOH"
    second = next(
        seat for seat in details.data.train.seats if seat.seat_type is SeatType.SECOND_CLASS
    )
    assert second.required_passengers == 1
    assert second.remaining == 2
    assert second.availability is AvailabilityStatus.AVAILABLE
    assert second.price_fen == 37100

    stops = details.data.stops
    assert stops is not None
    assert len(stops) == 12
    assert [stop.sequence for stop in stops] == list(range(1, 13))
    assert [stop.station_name for stop in stops] == [
        "汉口",
        "红安西",
        "麻城北",
        "六安",
        "合肥南",
        "南京南",
        "镇江",
        "常州",
        "无锡",
        "苏州",
        "昆山南",
        "上海虹桥",
    ]
    assert all(stop.day_offset == 0 for stop in stops)
    assert stops[0].arrival_at is None
    assert stops[0].departure_at == datetime(2026, 12, 25, 7, 38, tzinfo=SHANGHAI)
    assert stops[0].station_code == "HKN"
    nanjing = stops[5]
    assert nanjing.station_name == "南京南"
    assert nanjing.arrival_at == datetime(2026, 12, 25, 10, 45, tzinfo=SHANGHAI)
    assert nanjing.departure_at == datetime(2026, 12, 25, 10, 47, tzinfo=SHANGHAI)
    assert stops[-1].arrival_at == datetime(2026, 12, 25, 13, 2, tzinfo=SHANGHAI)
    assert stops[-1].departure_at == datetime(2026, 12, 25, 13, 2, tzinfo=SHANGHAI)
    assert stops[-1].station_code == "AOH"
    for stop in stops:
        for value in (stop.arrival_at, stop.departure_at):
            if value is not None:
                assert value.tzinfo is not None


def test_get_train_details_missing_stops_is_null_not_fabricated(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        search_result = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            )
        )
        assert search_result.data is not None
        g1022 = next(
            train for train in search_result.data.items if train.train_number == "G1022"
        )
        details = service.get_train_details(GetTrainDetailsInput(candidate_id=g1022.candidate_id))
    finally:
        database.dispose()

    assert details.status is ToolStatus.SUCCESS
    assert details.data is not None
    assert details.data.stops is None
    business = next(
        seat for seat in details.data.train.seats if seat.seat_type is SeatType.BUSINESS_CLASS
    )
    assert business.price_fen is None
    assert business.remaining is None
    assert business.availability is AvailabilityStatus.UNKNOWN


def test_get_train_details_cross_midnight_stops_include_day_offset(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        search_result = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            )
        )
        assert search_result.data is not None
        overnight = next(
            train for train in search_result.data.items if train.train_number == "D3096"
        )
        details = service.get_train_details(
            GetTrainDetailsInput(candidate_id=overnight.candidate_id)
        )
    finally:
        database.dispose()

    assert details.status is ToolStatus.SUCCESS
    assert details.data is not None
    stops = details.data.stops
    assert stops is not None
    assert [stop.station_name for stop in stops] == ["武汉东", "合肥南", "南京南", "上海南"]
    assert [stop.day_offset for stop in stops] == [0, 1, 1, 1]
    assert stops[0].departure_at == datetime(2026, 12, 25, 22, 30, tzinfo=SHANGHAI)
    assert stops[1].arrival_at == datetime(2026, 12, 26, 1, 10, tzinfo=SHANGHAI)
    assert stops[-1].arrival_at == datetime(2026, 12, 26, 6, 30, tzinfo=SHANGHAI)
    assert stops[-1].departure_at is None


def test_get_train_details_unknown_candidate_is_no_result(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        result = service.get_train_details(GetTrainDetailsInput(candidate_id=uuid.uuid4()))
    finally:
        database.dispose()

    assert result.status is ToolStatus.NO_RESULT
    assert result.data is None
    assert result.error is None
    assert result.missing_fields == []


def test_get_train_details_input_validation() -> None:
    with pytest.raises(ValidationError):
        GetTrainDetailsInput.model_validate({"candidate_id": "not-a-uuid"})
    with pytest.raises(ValidationError):
        GetTrainDetailsInput.model_validate({"candidate_id": str(uuid.uuid4()), "extra": 1})


def test_stored_stops_json_validation_rejects_invalid_shapes() -> None:
    with pytest.raises(ValidationError):
        validate_stored_stops([{"station_name": "汉口", "day_offset": 0}])
    with pytest.raises(ValidationError):
        validate_stored_stops(
            [{"station_name": "汉口", "day_offset": 0, "departure_time": "25:00"}]
        )
    with pytest.raises(ValidationError):
        validate_stored_stops(
            [
                {
                    "station_name": "汉口",
                    "day_offset": 0,
                    "departure_time": "07:38",
                    "extra": "x",
                }
            ]
        )
    validated = validate_stored_stops(
        [{"station_name": "汉口", "day_offset": 0, "departure_time": "07:38"}]
    )
    assert validated[0].departure_time == "07:38"


def test_get_train_details_rejects_corrupt_stored_stops(settings: Settings) -> None:
    database, service = _service(settings)
    candidate_id = _candidate_id(settings, "G2368")
    try:
        with database.session() as session:
            service_row = session.scalar(
                select(SimulatedService).where(SimulatedService.id == candidate_id)
            )
            assert service_row is not None
            service_row.stops = [{"station_name": "汉口"}]  # 缺少 day_offset 与时刻
        result = service.get_train_details(GetTrainDetailsInput(candidate_id=candidate_id))
    finally:
        database.dispose()

    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None
    assert "汉口" not in result.error.message
    assert "day_offset" not in result.error.message


def test_get_train_details_uninitialized_or_failing_database_is_unavailable(
    settings: Settings,
) -> None:
    database = Database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.get_train_details(GetTrainDetailsInput(candidate_id=uuid.uuid4()))
    finally:
        database.dispose()
    assert result.status is ToolStatus.UNAVAILABLE
    assert result.data is None
    assert result.error is not None and result.error.retryable is True

    class _FailingSessions:
        def session(self):  # noqa: ANN201
            raise OperationalError("SELECT secret", {}, Exception("secret"))

    failing = RailwayQueryService(_FailingSessions(), clock=lambda: FIXED_NOW)
    failed = failing.get_train_details(GetTrainDetailsInput(candidate_id=uuid.uuid4()))
    assert failed.status is ToolStatus.UNAVAILABLE
    assert failed.data is None
    assert "secret" not in failed.model_dump_json().lower()
