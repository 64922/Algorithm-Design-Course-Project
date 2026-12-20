from __future__ import annotations

import json
import socket
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.core.config import Settings

BACKEND = Path(__file__).resolve().parents[1]


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_offline_demo_reproduces_fixed_clock_chain_and_makes_no_network_calls(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.railway.demo import FIXED_DEMO_CLOCK, run_demo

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
    assert _parse_iso(report["queried_at"]) == FIXED_DEMO_CLOCK
    assert report["seed"]["stations_inserted"] == 32
    assert report["seed"]["services_inserted"] > 0

    origin = report["resolve_origin"]
    assert origin["status"] == "SUCCESS"
    assert origin["match"]["kind"] == "CITY"
    assert origin["match"]["city"] == "武汉"
    assert {station["station_code"] for station in origin["match"]["stations"]} == {
        "WHN",
        "HKN",
        "WDN",
    }
    destination = report["resolve_destination"]
    assert destination["status"] == "SUCCESS"
    assert destination["match"]["kind"] == "CITY"
    assert destination["match"]["city"] == "上海"

    search = report["search"]
    assert search["status"] == "SUCCESS"
    assert search["departure_date"] == "2026-12-25"
    assert search["passenger_count"] == 2
    assert search["train_count"] >= 4
    selected = search["selected"]
    assert selected["train_number"] == "G2368"
    candidate_id = selected["candidate_id"]
    assert candidate_id == "03c5438b-5978-5c19-a7eb-d32b1cbbc327"
    assert report["selected_candidate_id"] == candidate_id
    assert selected["origin_station"]["station_code"] == "HKN"
    assert selected["destination_station"]["station_code"] == "AOH"
    assert selected["duration_minutes"] == 324

    details = report["train_details"]
    assert details["status"] == "SUCCESS"
    assert details["train"]["candidate_id"] == candidate_id
    assert details["stops_known"] is True
    assert details["stop_count"] == 12
    assert [stop["station_name"] for stop in details["stops"]][:2] == ["汉口", "红安西"]
    assert details["stops"][-1]["station_name"] == "上海虹桥"
    assert details["stops"][0]["arrival_at"] is None
    assert _parse_iso(details["stops"][0]["departure_at"]) == datetime(
        2026, 12, 25, 7, 38, tzinfo=ZoneInfo("Asia/Shanghai")
    )
    assert details["source"] == "LOCAL_SIMULATED"
    assert _parse_iso(details["queried_at"]) == FIXED_DEMO_CLOCK

    availability = report["availability"]
    assert availability["status"] == "SUCCESS"
    assert availability["candidate_id"] == candidate_id
    assert availability["seat_type"] == "SECOND_CLASS"
    assert availability["seat_type_name"] == "二等座"
    assert availability["passenger_count"] == 2
    assert availability["remaining"] == 2
    assert availability["price_fen"] == 37100
    assert availability["availability"] == "AVAILABLE"
    assert availability["source"] == "LOCAL_SIMULATED"
    assert _parse_iso(availability["queried_at"]) == FIXED_DEMO_CLOCK


def test_demo_cli_prints_reproducible_json_without_network_credentials() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.railway.demo",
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
    assert payload["selected_candidate_id"] == "03c5438b-5978-5c19-a7eb-d32b1cbbc327"
    assert payload["availability"]["candidate_id"] == payload["selected_candidate_id"]
    assert payload["availability"]["remaining"] == 2
    assert payload["availability"]["price_fen"] == 37100
    serialized = result.stdout.lower()
    for forbidden in ("appkey", "railway_jisu", "deepseek_api_key", ".env"):
        assert forbidden not in serialized
