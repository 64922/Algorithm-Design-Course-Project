from __future__ import annotations

import socket
import uuid
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus
from app.railway.models import SimulatedInventory, SimulatedService
from app.railway.schemas import (
    CheckAvailabilityInput,
    SearchTrainsInput,
)
from app.railway.seed import seed_simulated_railway
from app.railway.service import RailwayQueryService

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
LATER_NOW = datetime(2026, 12, 20, 3, 30, tzinfo=UTC)


def _seeded_database(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    return database


def _candidate_ids(settings: Settings) -> dict[str, uuid.UUID]:
    database = _seeded_database(settings)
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
        assert result.data is not None
        return {train.train_number: train.candidate_id for train in result.data.items}
    finally:
        database.dispose()


def test_check_availability_returns_refreshed_offer_for_requested_passengers(
    settings: Settings,
) -> None:
    candidate_ids = _candidate_ids(settings)
    database = _seeded_database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=2,
            )
        )
    finally:
        database.dispose()

    assert result.status is ToolStatus.SUCCESS
    assert result.error is None
    assert result.missing_fields == []
    assert result.data is not None
    assert result.data.candidate_id == candidate_ids["G2368"]
    assert result.data.train_number == "G2368"
    assert result.data.seat_type is SeatType.SECOND_CLASS
    assert result.data.seat_type_name == "二等座"
    assert result.data.passenger_count == 2
    assert result.data.price_fen == 37100
    assert result.data.remaining == 2
    assert result.data.availability is AvailabilityStatus.AVAILABLE
    assert result.data.source is DataSource.LOCAL_SIMULATED
    assert result.data.queried_at == FIXED_NOW


def test_check_availability_three_passengers_two_tickets_is_insufficient(
    settings: Settings,
) -> None:
    candidate_ids = _candidate_ids(settings)
    database = _seeded_database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        three = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=3,
            )
        )
        one = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=1,
            )
        )
        unknown_remaining = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.NO_SEAT,
                passenger_count=1,
            )
        )
        sold_out = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G1022"],
                seat_type=SeatType.FIRST_CLASS,
                passenger_count=1,
            )
        )
        unknown_price_and_remaining = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G1022"],
                seat_type=SeatType.BUSINESS_CLASS,
                passenger_count=1,
            )
        )
    finally:
        database.dispose()

    assert three.status is ToolStatus.SUCCESS
    assert three.data is not None
    assert three.data.remaining == 2
    assert three.data.availability is AvailabilityStatus.INSUFFICIENT
    assert three.data.price_fen == 37100

    assert one.status is ToolStatus.SUCCESS
    assert one.data is not None
    assert one.data.availability is AvailabilityStatus.AVAILABLE

    assert unknown_remaining.status is ToolStatus.SUCCESS
    assert unknown_remaining.data is not None
    assert unknown_remaining.data.remaining is None
    assert unknown_remaining.data.availability is AvailabilityStatus.UNKNOWN
    assert unknown_remaining.data.price_fen == 37100

    assert sold_out.status is ToolStatus.SUCCESS
    assert sold_out.data is not None
    assert sold_out.data.remaining == 0
    assert sold_out.data.availability is AvailabilityStatus.INSUFFICIENT

    assert unknown_price_and_remaining.status is ToolStatus.SUCCESS
    assert unknown_price_and_remaining.data is not None
    assert unknown_price_and_remaining.data.price_fen is None
    assert unknown_price_and_remaining.data.remaining is None
    assert unknown_price_and_remaining.data.availability is AvailabilityStatus.UNKNOWN


def test_check_availability_refreshes_changed_inventory_and_uses_injected_clock(
    settings: Settings,
) -> None:
    candidate_ids = _candidate_ids(settings)
    database = _seeded_database(settings)
    current_time = [FIXED_NOW]
    service = RailwayQueryService(database, clock=lambda: current_time[0])
    try:
        before = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=3,
            )
        )
        assert before.status is ToolStatus.SUCCESS
        assert before.data is not None
        assert before.data.remaining == 2
        assert before.data.availability is AvailabilityStatus.INSUFFICIENT
        assert before.data.queried_at == FIXED_NOW

        with database.session() as session:
            service_row = session.scalar(
                select(SimulatedService).where(SimulatedService.id == candidate_ids["G2368"])
            )
            assert service_row is not None
            inventory = session.scalar(
                select(SimulatedInventory).where(
                    SimulatedInventory.service_id == service_row.id,
                    SimulatedInventory.seat_type == SeatType.SECOND_CLASS.value,
                )
            )
            assert inventory is not None
            inventory.remaining = 5
            inventory.price_fen = 36800

        current_time[0] = LATER_NOW
        after = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=3,
            )
        )
    finally:
        database.dispose()

    assert after.status is ToolStatus.SUCCESS
    assert after.data is not None
    assert after.data.remaining == 5
    assert after.data.price_fen == 36800
    assert after.data.availability is AvailabilityStatus.AVAILABLE
    assert after.data.queried_at == LATER_NOW
    assert after.data.source is DataSource.LOCAL_SIMULATED


def test_check_availability_unknown_candidate_or_seat_is_no_result(
    settings: Settings,
) -> None:
    candidate_ids = _candidate_ids(settings)
    database = _seeded_database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        unknown_candidate = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=uuid.uuid4(),
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=1,
            )
        )
        unknown_seat_for_candidate = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.HARD_SLEEPER,
                passenger_count=1,
            )
        )
    finally:
        database.dispose()

    assert unknown_candidate.status is ToolStatus.NO_RESULT
    assert unknown_candidate.data is None
    assert unknown_candidate.error is None
    assert unknown_seat_for_candidate.status is ToolStatus.NO_RESULT
    assert unknown_seat_for_candidate.data is None
    assert unknown_seat_for_candidate.error is None


def test_check_availability_input_validation() -> None:
    candidate_id = uuid.uuid4()
    base: dict[str, object] = {
        "candidate_id": str(candidate_id),
        "seat_type": "SECOND_CLASS",
        "passenger_count": 2,
    }
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "extra": "x"})
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "candidate_id": "bad"})
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "seat_type": "VIP"})
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "passenger_count": 0})
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "passenger_count": 6})
    with pytest.raises(ValidationError):
        CheckAvailabilityInput.model_validate({**base, "passenger_count": True})


def test_check_availability_uninitialized_or_failing_database_is_unavailable(
    settings: Settings,
) -> None:
    database = Database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    payload = CheckAvailabilityInput(
        candidate_id=uuid.uuid4(),
        seat_type=SeatType.SECOND_CLASS,
        passenger_count=2,
    )
    try:
        result = service.check_availability(payload)
    finally:
        database.dispose()
    assert result.status is ToolStatus.UNAVAILABLE
    assert result.data is None
    assert result.error is not None and result.error.retryable is True

    class _FailingSessions:
        def session(self):  # noqa: ANN201
            raise OperationalError("SELECT secret FROM /private.db", {}, Exception("secret"))

    failing = RailwayQueryService(_FailingSessions(), clock=lambda: FIXED_NOW)
    failed = failing.check_availability(payload)
    assert failed.status is ToolStatus.UNAVAILABLE
    assert failed.data is None
    serialized = failed.model_dump_json()
    assert "secret" not in serialized.lower()
    assert "/private.db" not in serialized


def test_check_availability_unexpected_error_is_failed() -> None:
    class _BrokenSessions:
        def session(self):  # noqa: ANN201
            raise RuntimeError("secret traceback C:\\Users\\secret")

    service = RailwayQueryService(_BrokenSessions(), clock=lambda: FIXED_NOW)
    result = service.check_availability(
        CheckAvailabilityInput(
            candidate_id=uuid.uuid4(),
            seat_type=SeatType.SECOND_CLASS,
            passenger_count=2,
        )
    )
    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None and result.error.retryable is False
    assert "secret" not in result.model_dump_json().lower()


def test_check_availability_makes_no_network_calls(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate_ids = _candidate_ids(settings)

    def _forbidden_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("本地模拟铁路查询不得触网")

    monkeypatch.setattr(socket.socket, "connect", _forbidden_connect)
    monkeypatch.setattr(socket, "create_connection", _forbidden_connect)
    database = _seeded_database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.check_availability(
            CheckAvailabilityInput(
                candidate_id=candidate_ids["G2368"],
                seat_type=SeatType.SECOND_CLASS,
                passenger_count=2,
            )
        )
    finally:
        database.dispose()
    assert result.status is ToolStatus.SUCCESS
