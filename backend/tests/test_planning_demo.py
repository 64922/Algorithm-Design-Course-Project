from __future__ import annotations

import json
import socket
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.core.config import Settings

BACKEND = Path(__file__).resolve().parents[1]
FIXED_CLOCK = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _trains(evaluation: dict[str, object]) -> tuple[str, ...]:
    option = evaluation["option"]
    assert isinstance(option, dict)
    segments = option["segments"]
    assert isinstance(segments, list)
    return tuple(
        leg["service_snapshot"]["train_number"]
        for segment in segments
        for leg in segment["legs"]
    )


def _codes(evaluation: dict[str, object]) -> set[str]:
    issues = evaluation["conflicts"]
    assert isinstance(issues, list)
    return {issue["code"] for issue in issues}


def _pending_codes(evaluation: dict[str, object]) -> set[str]:
    issues = evaluation["pending"]
    assert isinstance(issues, list)
    return {issue["code"] for issue in issues}


def test_offline_demo_reproduces_fixed_samples_without_network(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.planning.demo import FIXED_DEMO_CLOCK, run_demo

    def _forbidden_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("离线演示不得触网")

    monkeypatch.setattr(socket.socket, "connect", _forbidden_connect)
    monkeypatch.setattr(socket, "create_connection", _forbidden_connect)
    report = run_demo(
        database_url=settings.database_url,
        clock=FIXED_DEMO_CLOCK,
        seed_start_date=date(2026, 12, 20),
        seed_end_date=date(2026, 12, 27),
    )
    assert report["source"] == "LOCAL_SIMULATED"
    assert report["queried_at"] == "2026-12-20T02:00:00Z"
    seed = report["seed"]
    assert seed["passengers_inserted"] == 5
    assert seed["stations_inserted"] == 32
    assert seed["services_inserted"] > 0
    scenarios = report["scenarios"]

    budget = scenarios["budget_and_feasible"]
    assert [item["option"]["total_price_fen"] for item in budget["feasible"]] == [48000]
    assert _trains(budget["feasible"][0]) == ("D3096",)
    conflict_by_train = {
        _trains(item): _codes(item) for item in budget["conflicts"]
    }
    assert "HARD_BUDGET_EXCEEDED" in conflict_by_train[("G2368",)]
    assert "HARD_BUDGET_EXCEEDED" in conflict_by_train[("D3012",)]
    assert budget["search_scope"]["coverage_mode"] == "DIRECT_ONLY"
    assert budget["search_scope"]["source"] == "LOCAL_SIMULATED"
    assert budget["search_scope"]["queried_at"] == "2026-12-20T02:00:00Z"
    assert budget["search_scope"]["optimality_claim"] == "NOT_GLOBAL_OPTIMUM"
    assert "不宣称全网最优" in budget["search_scope"]["coverage_note"]
    assert budget["feasible"][0]["option"]["segments"][0]["legs"][0]["source"] == (
        "LOCAL_SIMULATED"
    )
    assert budget["feasible"][0]["option"]["segments"][0]["legs"][0][
        "service_snapshot"
    ]["queried_at"] == "2026-12-20T02:00:00Z"

    availability = scenarios["availability"]
    conflict_by_train = {_trains(item): _codes(item) for item in availability["conflicts"]}
    assert "INSUFFICIENT_AVAILABILITY" in conflict_by_train[("G2368",)]
    assert {_trains(item) for item in availability["feasible"]} == {
        ("G1022",),
        ("D3012",),
        ("D3096",),
    }

    unknown = scenarios["unknown_price_and_remaining"]
    assert _trains(unknown["feasible"][0]) == ("G2368",)
    assert _trains(unknown["unverified"][0]) == ("G1022",)
    assert _pending_codes(unknown["unverified"][0]) == {
        "PRICE_UNKNOWN",
        "AVAILABILITY_UNKNOWN",
    }

    location = scenarios["station_location_mismatch"]["evaluation"]
    assert _codes(location) == {"LOCATION_MISMATCH"}
    assert location["verdict"] == "CONFLICT"

    station = scenarios["same_city_different_station"]["evaluation"]
    assert _codes(station) == {"TRANSFER_STATION_MISMATCH"}
    assert station["verdict"] == "CONFLICT"
    message = " ".join(issue["message"] for issue in station["conflicts"])
    assert "同一车站" in message and "同城异站" in message
    assert station["transfer_wait_minutes"] is None

    transfer = scenarios["transfer_compare"]
    transfer_scope = transfer["search_scope"]
    assert transfer_scope["coverage_mode"] == "DIRECT_PLUS_TRANSFER"
    hubs_checked = transfer_scope["segments"][0]["transfer_hubs_checked"]
    assert [hub["station_code"] for hub in hubs_checked] == ["HKN", "WHN"]
    assert any(
        _trains(item) == ("G531",) for item in transfer["feasible"]
    )
    unverified_transfer = [
        item for item in transfer["unverified"] if _trains(item) == ("D901", "G2368")
    ]
    assert unverified_transfer
    assert "AVAILABILITY_UNKNOWN" in _pending_codes(unverified_transfer[0])
    assert unverified_transfer[0]["transfer_wait_minutes"] == 98
    assert any(
        "TRANSFER_WAIT_TOO_LONG" in _codes(item) for item in transfer["conflicts"]
    )

    direct_only = scenarios["direct_only_uncovered"]
    direct_scope = direct_only["search_scope"]
    assert direct_scope["direct_only"] is True
    assert direct_scope["coverage_mode"] == "DIRECT_ONLY"
    assert direct_scope["expanded_segment_positions"] == []
    assert direct_scope["segments"][0]["transfer_hubs_checked"] == []
    assert direct_only["feasible"] == []
    assert any(
        gap["code"] == "DIRECT_ONLY_UNAVAILABLE" and "仅查直达" in gap["message"]
        for gap in direct_only["coverage_gaps"]
    )
    assert any("TIME_WINDOW_VIOLATION" in _codes(item) for item in direct_only["conflicts"])


def test_demo_cli_prints_reproducible_json_without_network_credentials() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.planning.demo",
            "--seed-start",
            "2026-12-20",
            "--seed-end",
            "2026-12-27",
        ],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["source"] == "LOCAL_SIMULATED"
    assert payload["queried_at"] == "2026-12-20T02:00:00Z"
    assert payload["scenarios"]["budget_and_feasible"]["feasible"][0]["option"][
        "total_price_fen"
    ] == 48000
    serialized = result.stdout.lower()
    for forbidden in (
        "appkey",
        "railway_jisu",
        "deepseek_api_key",
        ".env",
        "c:\\",
        "railmind-demo.db",
        "traceback",
    ):
        assert forbidden not in serialized
