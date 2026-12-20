from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.startup import inspect_runtime
from app.database.base import Base
from app.database.migrate import alembic_config, current_revision, head_revision, upgrade_database
from app.database.session import Database
from app.trips import models as _trips_models  # noqa: F401

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _insert_passenger(connection, passenger_id: uuid.UUID, position: int = 1) -> None:
    connection.execute(
        text(
            "INSERT INTO passengers (id, display_name, position) "
            "VALUES (:id, '本人', :position)"
        ),
        {"id": passenger_id.hex, "position": position},
    )


def _insert_trip(
    connection,
    trip_id: uuid.UUID,
    *,
    status: str = "SAVED",
    trip_type: str = "ONE_WAY",
    budget_amount_fen: int | None = 100000,
    budget_scope: str | None = "TRIP_TOTAL",
    revision: int = 1,
) -> None:
    connection.execute(
        text(
            "INSERT INTO trips (id, title, trip_type, status, budget_amount_fen, "
            "budget_scope, constraints, preferences, revision, created_at, updated_at) "
            "VALUES (:id, '武汉到上海', :trip_type, :status, :budget_amount_fen, "
            ":budget_scope, '{}', '{}', :revision, :now, :now)"
        ),
        {
            "id": trip_id.hex,
            "status": status,
            "trip_type": trip_type,
            "budget_amount_fen": budget_amount_fen,
            "budget_scope": budget_scope,
            "revision": revision,
            "now": NOW,
        },
    )


def _insert_segment(
    connection,
    segment_id: uuid.UUID,
    trip_id: uuid.UUID,
    *,
    position: int = 1,
) -> None:
    connection.execute(
        text(
            "INSERT INTO trip_segments (id, trip_id, position, origin, destination, constraints) "
            "VALUES (:id, :trip_id, :position, '{}', '{}', '{}')"
        ),
        {"id": segment_id.hex, "trip_id": trip_id.hex, "position": position},
    )


def _insert_leg(
    connection,
    leg_id: uuid.UUID,
    segment_id: uuid.UUID,
    *,
    position: int = 1,
    price_fen: int | None = 10000,
) -> None:
    connection.execute(
        text(
            "INSERT INTO trip_legs (id, segment_id, position, service_snapshot, seat_type, "
            "price_fen, source) VALUES (:id, :segment_id, :position, '{}', 'SECOND_CLASS', "
            ":price_fen, 'LOCAL_SIMULATED')"
        ),
        {
            "id": leg_id.hex,
            "segment_id": segment_id.hex,
            "position": position,
            "price_fen": price_fen,
        },
    )


def test_trips_migration_creates_contract_tables_columns_constraints_and_head(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        assert current_revision(database.engine) == head_revision()
        assert head_revision() == "0005_trips_passengers"
        tables = set(inspector.get_table_names())
        assert {"passengers", "trips", "trip_segments", "trip_legs", "trip_passengers"} <= tables

        columns = {
            table: {column["name"] for column in inspector.get_columns(table)}
            for table in ("passengers", "trips", "trip_segments", "trip_legs", "trip_passengers")
        }
        assert columns["passengers"] == {"id", "display_name", "position"}
        assert columns["trips"] == {
            "id",
            "title",
            "trip_type",
            "status",
            "budget_amount_fen",
            "budget_scope",
            "constraints",
            "preferences",
            "revision",
            "created_at",
            "updated_at",
        }
        assert columns["trip_segments"] == {
            "id",
            "trip_id",
            "position",
            "origin",
            "destination",
            "constraints",
        }
        assert columns["trip_legs"] == {
            "id",
            "segment_id",
            "position",
            "service_snapshot",
            "seat_type",
            "price_fen",
            "source",
        }
        assert columns["trip_passengers"] == {"trip_id", "passenger_id"}

        uniques = {
            table: {item["name"] for item in inspector.get_unique_constraints(table)}
            for table in ("passengers", "trip_segments", "trip_legs")
        }
        assert "uq_passengers_position" in uniques["passengers"]
        assert "uq_trip_segments_trip_id_position" in uniques["trip_segments"]
        assert "uq_trip_legs_segment_id_position" in uniques["trip_legs"]

        checks = {
            table: {item["name"] for item in inspector.get_check_constraints(table)}
            for table in ("passengers", "trips", "trip_segments", "trip_legs")
        }
        assert "ck_passengers_position_nonnegative" in checks["passengers"]
        assert {
            "ck_trips_revision_positive",
            "ck_trips_budget_nonnegative",
            "ck_trips_trip_type_valid",
            "ck_trips_status_valid",
            "ck_trips_budget_scope_valid",
            "ck_trips_budget_pair",
        } <= checks["trips"]
        assert "ck_trip_segments_position_range" in checks["trip_segments"]
        assert {
            "ck_trip_legs_position_range",
            "ck_trip_legs_price_nonnegative",
        } <= checks["trip_legs"]

        fks = {
            table: {
                item["name"]: item["options"].get("ondelete")
                for item in inspector.get_foreign_keys(table)
            }
            for table in ("trip_segments", "trip_legs", "trip_passengers")
        }
        assert fks["trip_segments"]["fk_trip_segments_trip_id_trips"] == "CASCADE"
        assert fks["trip_legs"]["fk_trip_legs_segment_id_trip_segments"] == "CASCADE"
        assert fks["trip_passengers"]["fk_trip_passengers_trip_id_trips"] == "CASCADE"
        assert fks["trip_passengers"]["fk_trip_passengers_passenger_id_passengers"] == "RESTRICT"
    finally:
        database.dispose()


def test_model_metadata_declares_trip_constraints_for_runtime_checks() -> None:
    tables = set(Base.metadata.tables)
    assert {"passengers", "trips", "trip_segments", "trip_legs", "trip_passengers"} <= tables
    trip_checks = {
        constraint.name for constraint in Base.metadata.tables["trips"].constraints
    }
    assert {
        "ck_trips_revision_positive",
        "ck_trips_budget_nonnegative",
        "ck_trips_trip_type_valid",
        "ck_trips_status_valid",
        "ck_trips_budget_scope_valid",
        "ck_trips_budget_pair",
    } <= trip_checks


def test_trip_delete_cascades_segments_legs_and_links_but_keeps_passengers(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        passenger_id = uuid.uuid4()
        trip_id = uuid.uuid4()
        segment_id = uuid.uuid4()
        leg_id = uuid.uuid4()
        with database.engine.begin() as connection:
            _insert_passenger(connection, passenger_id)
            _insert_trip(connection, trip_id)
            _insert_segment(connection, segment_id, trip_id)
            _insert_leg(connection, leg_id, segment_id)
            connection.execute(
                text(
                    "INSERT INTO trip_passengers (trip_id, passenger_id) "
                    "VALUES (:trip_id, :passenger_id)"
                ),
                {"trip_id": trip_id.hex, "passenger_id": passenger_id.hex},
            )

        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM trips WHERE id = :id"), {"id": trip_id.hex})
            assert connection.execute(text("SELECT COUNT(*) FROM trip_segments")).scalar_one() == 0
            assert connection.execute(text("SELECT COUNT(*) FROM trip_legs")).scalar_one() == 0
            assert (
                connection.execute(text("SELECT COUNT(*) FROM trip_passengers")).scalar_one() == 0
            )
            assert connection.execute(text("SELECT COUNT(*) FROM passengers")).scalar_one() == 1

        with database.engine.begin() as connection:
            _insert_passenger(connection, uuid.uuid4(), position=2)
            _insert_trip(connection, trip_id)
            connection.execute(
                text(
                    "INSERT INTO trip_passengers (trip_id, passenger_id) "
                    "VALUES (:trip_id, :passenger_id)"
                ),
                {"trip_id": trip_id.hex, "passenger_id": passenger_id.hex},
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text("DELETE FROM passengers WHERE id = :id"),
                    {"id": passenger_id.hex},
                )
    finally:
        database.dispose()


def test_database_constraints_reject_invalid_trip_rows(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        passenger_id = uuid.uuid4()
        with database.engine.begin() as connection:
            _insert_passenger(connection, passenger_id)
            with pytest.raises(IntegrityError):
                _insert_passenger(connection, uuid.uuid4(), position=1)
            with pytest.raises(IntegrityError):
                _insert_passenger(connection, uuid.uuid4(), position=-1)

        invalid_trips = [
            {"status": "CANCELLED"},
            {"trip_type": "UNKNOWN"},
            {"budget_scope": "UNKNOWN", "budget_amount_fen": 100},
            {"budget_amount_fen": 100, "budget_scope": None},
            {"budget_amount_fen": None, "budget_scope": "TRIP_TOTAL"},
            {"budget_amount_fen": -1},
            {"revision": 0},
        ]
        for overrides in invalid_trips:
            trip_id = uuid.uuid4()
            with pytest.raises(IntegrityError), database.engine.begin() as connection:
                _insert_trip(connection, trip_id, **overrides)  # type: ignore[arg-type]

        trip_id = uuid.uuid4()
        segment_id = uuid.uuid4()
        with database.engine.begin() as connection:
            _insert_trip(connection, trip_id)
            _insert_segment(connection, segment_id, trip_id)
            with pytest.raises(IntegrityError):
                _insert_segment(connection, uuid.uuid4(), trip_id, position=1)
            with pytest.raises(IntegrityError):
                _insert_segment(connection, uuid.uuid4(), trip_id, position=5)
            with pytest.raises(IntegrityError):
                _insert_segment(connection, uuid.uuid4(), uuid.uuid4(), position=2)
            _insert_leg(connection, uuid.uuid4(), segment_id)
            with pytest.raises(IntegrityError):
                _insert_leg(connection, uuid.uuid4(), segment_id, position=1)
            with pytest.raises(IntegrityError):
                _insert_leg(connection, uuid.uuid4(), segment_id, position=3)
            with pytest.raises(IntegrityError):
                _insert_leg(connection, uuid.uuid4(), segment_id, position=2, price_fen=-1)
            with pytest.raises(IntegrityError):
                _insert_leg(connection, uuid.uuid4(), uuid.uuid4(), position=2)
            connection.execute(
                text(
                    "INSERT INTO trip_passengers (trip_id, passenger_id) "
                    "VALUES (:trip_id, :passenger_id)"
                ),
                {"trip_id": trip_id.hex, "passenger_id": passenger_id.hex},
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        "INSERT INTO trip_passengers (trip_id, passenger_id) "
                        "VALUES (:trip_id, :passenger_id)"
                    ),
                    {"trip_id": trip_id.hex, "passenger_id": passenger_id.hex},
                )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        "INSERT INTO trip_passengers (trip_id, passenger_id) "
                        "VALUES (:trip_id, :missing)"
                    ),
                    {"trip_id": trip_id.hex, "missing": uuid.uuid4().hex},
                )
    finally:
        database.dispose()


def test_repeated_migration_preserves_trip_data_and_downgrade_upgrade_round_trip(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        passenger_id = uuid.uuid4()
        trip_id = uuid.uuid4()
        with database.engine.begin() as connection:
            _insert_passenger(connection, passenger_id)
            _insert_trip(connection, trip_id, budget_amount_fen=123456)
        upgrade_database(settings.database_url)
        upgrade_database(settings.database_url)
        with database.engine.connect() as connection:
            budget = connection.execute(
                text("SELECT budget_amount_fen FROM trips WHERE id = :id"),
                {"id": trip_id.hex},
            ).scalar_one()
        assert budget == 123456
        assert current_revision(database.engine) == "0005_trips_passengers"

        command.downgrade(alembic_config(settings.database_url), "0004_knowledge_base")
        inspector = inspect(database.engine)
        assert current_revision(database.engine) == "0004_knowledge_base"
        assert "trips" not in set(inspector.get_table_names())
        assert "passengers" not in set(inspector.get_table_names())

        command.upgrade(alembic_config(settings.database_url), "head")
        inspector = inspect(database.engine)
        assert "trips" in set(inspector.get_table_names())
        assert current_revision(database.engine) == head_revision()
    finally:
        database.dispose()


def test_startup_checks_cover_trip_tables(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        ready = inspect_runtime(database, settings)
        assert ready.ready is True
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE trip_legs")
        missing = inspect_runtime(database, settings)
        assert missing.ready is False
        assert missing.checks["models"] == "FAILED"
    finally:
        database.dispose()
