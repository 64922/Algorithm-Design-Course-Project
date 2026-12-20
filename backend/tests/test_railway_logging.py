from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import OperationalError

from app.railway.enums import SeatType, ToolStatus
from app.railway.schemas import (
    CheckAvailabilityInput,
    GetTrainDetailsInput,
    ResolveStationInput,
    SearchTrainsInput,
)
from app.railway.service import RailwayQueryService

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
SECRET_VALUE = "乘客秘密姓名-杭州-123456"
SECRET_SQL = "SELECT secret FROM /private/railmind.db"


class _FailingSessions:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def session(self):  # noqa: ANN201
        raise self._error


CASES = [
    (
        "resolve_station",
        ResolveStationInput(name=SECRET_VALUE),
    ),
    (
        "search_trains",
        SearchTrainsInput(
            origin=SECRET_VALUE,
            destination="上海",
            departure_date="2026-12-25",
            passenger_count=2,
        ),
    ),
    (
        "get_train_details",
        GetTrainDetailsInput(candidate_id=uuid.uuid4()),
    ),
    (
        "check_availability",
        CheckAvailabilityInput(
            candidate_id=uuid.uuid4(),
            seat_type=SeatType.SECOND_CLASS,
            passenger_count=2,
        ),
    ),
]


@pytest.mark.parametrize(
    ("operation", "payload"),
    CASES,
)
@pytest.mark.parametrize(
    ("error", "expected_status", "level"),
    [
        (
            OperationalError(SECRET_SQL, {}, Exception("secret-db-detail")),
            ToolStatus.UNAVAILABLE,
            logging.WARNING,
        ),
        (
            RuntimeError(f"secret runtime detail at C:\\Users\\secret {SECRET_VALUE}"),
            ToolStatus.FAILED,
            logging.ERROR,
        ),
    ],
)
def test_railway_tool_failures_log_redacted_context(
    caplog: pytest.LogCaptureFixture,
    operation: str,
    payload: object,
    error: Exception,
    expected_status: ToolStatus,
    level: int,
) -> None:
    service = RailwayQueryService(_FailingSessions(error), clock=lambda: FIXED_NOW)
    with caplog.at_level(logging.INFO, logger="railmind.railway"):
        result = getattr(service, operation)(payload)

    assert result.status is expected_status
    assert result.data is None
    records = [item for item in caplog.records if item.name == "railmind.railway"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == level
    message = record.getMessage()
    assert operation in message
    assert type(error).__name__ in message
    combined = message.lower()
    for forbidden in (
        "secret",
        "private",
        "railmind.db",
        "c:\\",
        "traceback",
        SECRET_VALUE.lower(),
    ):
        assert forbidden not in combined
    assert not record.exc_info
