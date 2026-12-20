from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.trips import seed as passenger_seed
from app.trips.models import Passenger
from app.trips.seed import seed_passengers

BACKEND = Path(__file__).resolve().parents[1]


def _passengers(database: Database) -> list[tuple[str, int]]:
    with database.session() as session:
        rows = list(session.scalars(select(Passenger).order_by(Passenger.position)))
        return [(row.display_name, row.position) for row in rows]


def test_passenger_seed_initializes_five_fixed_adults_idempotently(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            first = seed_passengers(session)
        assert first.inserted == 5
        assert first.existing == 0
        assert _passengers(database) == [
            ("本人", 1),
            ("小王", 2),
            ("小李", 3),
            ("小张", 4),
            ("小陈", 5),
        ]

        with database.session() as session:
            second = seed_passengers(session)
        assert second.inserted == 0
        assert second.existing == 5
        assert seed_passengers is passenger_seed.seed_passengers
    finally:
        database.dispose()


def test_passenger_seed_preserves_modified_display_name(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_passengers(session)
            passenger = session.scalar(select(Passenger).where(Passenger.position == 2))
            assert passenger is not None
            original_id = passenger.id
            passenger.display_name = "王同学"

        with database.session() as session:
            summary = seed_passengers(session)
        assert summary.inserted == 0
        assert summary.existing == 5
        with database.session() as session:
            renamed = session.scalar(select(Passenger).where(Passenger.position == 2))
            assert renamed is not None
            assert renamed.id == original_id
            assert renamed.display_name == "王同学"
    finally:
        database.dispose()


def test_passenger_table_has_no_real_identity_or_contact_columns(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        columns = {column["name"] for column in inspector.get_columns("passengers")}
        assert columns == {"id", "display_name", "position"}
        uniques = {
            constraint["name"] for constraint in inspector.get_unique_constraints("passengers")
        }
        assert "uq_passengers_position" in uniques
    finally:
        database.dispose()


def test_passenger_cli_reports_idempotent_seed(settings: Settings, tmp_path: Path) -> None:
    upgrade_database(settings.database_url)
    env = os.environ.copy()
    env["RAILMIND_DATABASE_URL"] = settings.database_url
    command = [sys.executable, "-m", "app.trips.seed"]
    first = subprocess.run(
        command,
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert "新增 5" in first.stdout
    second = subprocess.run(
        command,
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "新增 0" in second.stdout
    assert "已有 5" in second.stdout


def test_passengers_api_lists_orders_and_renames_and_survives_restart(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)
    with TestClient(app) as client:
        listed = client.get("/api/passengers")
        assert listed.status_code == 200
        body = listed.json()
        assert [item["display_name"] for item in body["items"]] == [
            "本人",
            "小王",
            "小李",
            "小张",
            "小陈",
        ]
        assert [item["position"] for item in body["items"]] == [1, 2, 3, 4, 5]
        assert all(set(item) == {"id", "display_name", "position"} for item in body["items"])
        waiting = body["items"][1]
        patched = client.patch(
            f"/api/passengers/{waiting['id']}",
            json={"display_name": "  小王同学  "},
        )
        assert patched.status_code == 200
        assert patched.json()["display_name"] == "小王同学"
        assert patched.json()["id"] == waiting["id"]
        assert patched.json()["position"] == 2
    app.state.database.dispose()

    restarted = create_app(settings)
    with TestClient(restarted) as client:
        after_restart = client.get("/api/passengers")
        assert after_restart.status_code == 200
        items = after_restart.json()["items"]
        assert items[1]["display_name"] == "小王同学"
        assert len(items) == 5
    restarted.state.database.dispose()


def test_passengers_api_rejects_invalid_patch_and_hides_paths(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)
    with TestClient(app) as client:
        listed = client.get("/api/passengers").json()["items"]
        passenger_id = listed[0]["id"]

        for payload in (
            {"display_name": ""},
            {"display_name": "   "},
            {"display_name": "名" * 65},
            {"display_name": "小王", "id_number": "420101199001011234"},
            {"display_name": "小王", "phone": "13800000000"},
            {"display_name": "小王", "position": 9},
        ):
            response = client.patch(f"/api/passengers/{passenger_id}", json=payload)
            assert response.status_code == 422, payload
            error = response.json()["error"]
            assert set(error) == {"code", "message", "retryable", "request_id"}
            assert error["code"] == "VALIDATION_ERROR"
            assert "railmind-test.db" not in response.text
            assert "C:" not in response.text

        unknown = client.patch(
            "/api/passengers/00000000-0000-0000-0000-000000000000",
            json={"display_name": "新名字"},
        )
        assert unknown.status_code == 404
        error = unknown.json()["error"]
        assert error["code"] == "NOT_FOUND"
        assert error["retryable"] is False
        assert "request_id" in error

        malformed = client.patch("/api/passengers/not-a-uuid", json={"display_name": "新名字"})
        assert malformed.status_code == 422
        assert malformed.json()["error"]["code"] == "VALIDATION_ERROR"

        still = client.get("/api/passengers").json()["items"]
        assert still[0]["display_name"] == "本人"
    app.state.database.dispose()


def test_lifespan_does_not_crash_when_database_is_unmigrated(settings: Settings) -> None:
    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    settings.sqlite_path.touch()
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 503
    app.state.database.dispose()


def test_lifespan_seeds_after_migration_without_manual_seed(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)
    with TestClient(app):
        pass
    app.state.database.dispose()
    with sqlite3.connect(settings.sqlite_path) as connection:
        rows = connection.execute(
            "SELECT position, display_name FROM passengers ORDER BY position"
        ).fetchall()
    assert rows == [(1, "本人"), (2, "小王"), (3, "小李"), (4, "小张"), (5, "小陈")]
