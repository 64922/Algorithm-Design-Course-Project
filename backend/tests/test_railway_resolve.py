from __future__ import annotations

import socket
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, LocationKind, ToolStatus
from app.railway.schemas import ResolveStationInput
from app.railway.seed import seed_simulated_railway
from app.railway.service import RailwayQueryService

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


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


def test_resolve_city_lists_all_same_city_stations(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        result = service.resolve_station(ResolveStationInput(name="武汉"))
    finally:
        database.dispose()

    assert result.status is ToolStatus.SUCCESS
    assert result.error is None
    assert result.missing_fields == []
    assert result.degraded is False
    assert result.data is not None
    assert result.data.match is not None
    assert result.data.match.kind is LocationKind.CITY
    assert result.data.match.city == "武汉"
    assert result.data.match.station is None
    assert result.data.match.canonical_query == "武汉"
    station_names = {station.name for station in result.data.match.stations}
    assert station_names == {"武汉", "汉口", "武汉东"}
    assert all(station.city == "武汉" for station in result.data.match.stations)
    assert result.data.source is DataSource.LOCAL_SIMULATED
    assert result.data.queried_at == FIXED_NOW


def test_resolve_exact_station_and_suffix_and_station_code(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        by_name = service.resolve_station(ResolveStationInput(name="汉口"))
        by_suffix = service.resolve_station(ResolveStationInput(name="汉口站"))
        by_city_station_suffix = service.resolve_station(ResolveStationInput(name="武汉站"))
        by_code = service.resolve_station(ResolveStationInput(name="HKN"))
    finally:
        database.dispose()

    for result in (by_name, by_suffix, by_code):
        assert result.status is ToolStatus.SUCCESS
        assert result.data is not None and result.data.match is not None
        assert result.data.match.kind is LocationKind.STATION
        assert result.data.match.station is not None
        assert result.data.match.station.name == "汉口"
        assert result.data.match.station.station_code == "HKN"
        assert result.data.match.city == "武汉"
        assert result.data.match.canonical_query == "HKN"

    assert by_city_station_suffix.status is ToolStatus.SUCCESS
    assert by_city_station_suffix.data is not None
    assert by_city_station_suffix.data.match is not None
    assert by_city_station_suffix.data.match.kind is LocationKind.STATION
    assert by_city_station_suffix.data.match.station is not None
    assert by_city_station_suffix.data.match.station.name == "武汉"


def test_resolve_city_filter_disambiguates_within_city(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        city_suffix = service.resolve_station(ResolveStationInput(name="上海市"))
        partial = service.resolve_station(ResolveStationInput(name="虹桥", city="上海"))
        south = service.resolve_station(ResolveStationInput(name="南", city="上海"))
        mismatched = service.resolve_station(ResolveStationInput(name="汉口", city="上海"))
    finally:
        database.dispose()

    assert city_suffix.status is ToolStatus.SUCCESS
    assert city_suffix.data is not None and city_suffix.data.match is not None
    assert city_suffix.data.match.kind is LocationKind.CITY
    assert city_suffix.data.match.city == "上海"

    assert partial.status is ToolStatus.SUCCESS
    assert partial.data is not None and partial.data.match is not None
    assert partial.data.match.station is not None
    assert partial.data.match.station.name == "上海虹桥"

    assert south.status is ToolStatus.SUCCESS
    assert south.data is not None and south.data.match is not None
    assert south.data.match.station is not None
    assert south.data.match.station.name == "上海南"

    assert mismatched.status is ToolStatus.NO_RESULT
    assert mismatched.data is not None
    assert mismatched.data.match is None
    assert mismatched.data.candidates == []


def test_resolve_ambiguous_abbreviation_returns_candidates_without_choosing(
    settings: Settings,
) -> None:
    database, service = _service(settings)
    try:
        result = service.resolve_station(ResolveStationInput(name="南"))
    finally:
        database.dispose()

    assert result.status is ToolStatus.NEEDS_INPUT
    assert result.error is None
    assert result.missing_fields == ["name"]
    assert result.data is not None
    assert result.data.match is None
    assert len(result.data.candidates) >= 2
    candidate_labels = {candidate.label for candidate in result.data.candidates}
    assert any("南京" in label for label in candidate_labels)
    assert any("北京南" in label for label in candidate_labels)
    assert result.data.queried_at == FIXED_NOW
    assert result.data.source is DataSource.LOCAL_SIMULATED


def test_resolve_unknown_returns_no_result(settings: Settings) -> None:
    database, service = _service(settings)
    try:
        result = service.resolve_station(ResolveStationInput(name="纽约"))
    finally:
        database.dispose()

    assert result.status is ToolStatus.NO_RESULT
    assert result.error is None
    assert result.data is not None
    assert result.data.match is None
    assert result.data.candidates == []
    assert result.data.queried_at == FIXED_NOW


def test_contract_enums_cover_documented_statuses() -> None:
    assert {status.value for status in ToolStatus} == {
        "SUCCESS",
        "NO_RESULT",
        "NEEDS_INPUT",
        "UNAVAILABLE",
        "CONFLICT",
        "FAILED",
    }
    assert {status.value for status in AvailabilityStatus} == {
        "AVAILABLE",
        "INSUFFICIENT",
        "UNKNOWN",
        "NOT_OFFERED",
    }


def test_resolve_input_rejects_unknown_fields_and_blank_values() -> None:
    with pytest.raises(ValidationError) as unknown_field:
        ResolveStationInput.model_validate({"name": "武汉", "unexpected": True})
    assert "unexpected" in str(unknown_field.value)

    with pytest.raises(ValidationError):
        ResolveStationInput(name="   ")
    with pytest.raises(ValidationError):
        ResolveStationInput(name="武汉", city="   ")


def test_resolve_uninitialized_database_is_unavailable_not_no_result(settings: Settings) -> None:
    # 不执行迁移，表不存在必须报 UNAVAILABLE 而不是 NO_RESULT。
    database = Database(settings)
    service = RailwayQueryService(database, clock=lambda: FIXED_NOW)
    try:
        result = service.resolve_station(ResolveStationInput(name="武汉"))
    finally:
        database.dispose()

    assert result.status is ToolStatus.UNAVAILABLE
    assert result.data is None
    assert result.error is not None
    assert result.error.retryable is True
    assert "sqlite" not in result.error.message.lower()
    assert "stations" not in result.error.message.lower()


class _FailingSessionProvider:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def session(self):  # noqa: ANN201
        raise self.error


def test_resolve_database_failure_is_sanitized_unavailable() -> None:
    secret_error = OperationalError(
        "SELECT * FROM /secret/path/railmind.db RAILWAY_JISU_APPKEY=super-secret",
        {},
        Exception("super-secret internal stack"),
    )
    service = RailwayQueryService(
        _FailingSessionProvider(secret_error),
        clock=lambda: FIXED_NOW,
    )
    result = service.resolve_station(ResolveStationInput(name="武汉"))
    assert result.status is ToolStatus.UNAVAILABLE
    assert result.data is None
    assert result.error is not None
    serialized = result.model_dump_json()
    for forbidden in ("/secret/path", "super-secret", "RAILWAY_JISU_APPKEY", "SELECT *"):
        assert forbidden not in serialized
    assert result.error.retryable is True


def test_resolve_unexpected_failure_is_failed_and_sanitized() -> None:
    service = RailwayQueryService(
        _FailingSessionProvider(RuntimeError("secret stack trace C:\\Users\\secret")),
        clock=lambda: FIXED_NOW,
    )
    result = service.resolve_station(ResolveStationInput(name="武汉"))
    assert result.status is ToolStatus.FAILED
    assert result.data is None
    assert result.error is not None
    assert result.error.retryable is False
    serialized = result.model_dump_json()
    assert "secret" not in serialized
    assert "Traceback" not in serialized


def test_resolve_makes_no_network_calls(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _forbidden_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("本地模拟铁路查询不得触网")

    monkeypatch.setattr(socket.socket, "connect", _forbidden_connect)
    monkeypatch.setattr(socket, "create_connection", _forbidden_connect)
    database, service = _service(settings)
    try:
        result = service.resolve_station(ResolveStationInput(name="武汉"))
        assert result.status is ToolStatus.SUCCESS
    finally:
        database.dispose()
