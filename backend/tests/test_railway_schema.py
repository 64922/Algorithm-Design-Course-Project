from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.startup import inspect_runtime
from app.database.base import Base
from app.database.migrate import current_revision, head_revision, upgrade_database
from app.database.session import Database
from app.railway.enums import SeatType
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.railway.seed import (
    DEFAULT_SEED_END_DATE,
    DEFAULT_SEED_START_DATE,
    PLANNED_CITIES,
    seed_simulated_railway,
)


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


def test_railway_migration_creates_contract_tables_constraints_and_indexes(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        tables = set(inspector.get_table_names())
        assert {"stations", "simulated_services", "simulated_inventory"} <= tables
        assert current_revision(database.engine) == head_revision()
        assert head_revision() == "0003_simulated_railway"

        station_columns = {column["name"] for column in inspector.get_columns("stations")}
        assert {"id", "station_code", "name", "city"} <= station_columns
        station_indexes = {index["name"] for index in inspector.get_indexes("stations")}
        assert "ix_stations_city" in station_indexes
        station_uniques = {
            constraint["name"] for constraint in inspector.get_unique_constraints("stations")
        }
        assert "uq_stations_station_code" in station_uniques

        service_columns = {
            column["name"] for column in inspector.get_columns("simulated_services")
        }
        assert {
            "id",
            "train_number",
            "origin_station_id",
            "destination_station_id",
            "departure_at",
            "arrival_at",
            "stops",
        } <= service_columns
        service_indexes = {
            index["name"] for index in inspector.get_indexes("simulated_services")
        }
        assert {
            "ix_simulated_services_origin_departure",
            "ix_simulated_services_departure_at",
        } <= service_indexes
        service_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("simulated_services")
        }
        assert "uq_simulated_services_train_origin_destination_departure" in service_uniques

        inventory_columns = {
            column["name"] for column in inspector.get_columns("simulated_inventory")
        }
        assert {
            "id",
            "service_id",
            "seat_type",
            "capacity",
            "remaining",
            "price_fen",
        } <= inventory_columns
        inventory_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("simulated_inventory")
        }
        assert "uq_simulated_inventory_service_seat" in inventory_uniques
        inventory_checks = {
            constraint["name"]
            for constraint in inspector.get_check_constraints("simulated_inventory")
        }
        assert {
            "ck_simulated_inventory_capacity_positive",
            "ck_simulated_inventory_remaining_range",
            "ck_simulated_inventory_price_nonnegative",
        } <= inventory_checks
    finally:
        database.dispose()


def test_model_metadata_matches_railway_migration() -> None:
    table_names = set(Base.metadata.tables)
    assert {
        "stations",
        "simulated_services",
        "simulated_inventory",
    } <= table_names
    assert "ix_stations_city" in {
        index.name for index in Base.metadata.tables["stations"].indexes
    }
    assert "uq_simulated_services_train_origin_destination_departure" in {
        constraint.name
        for constraint in Base.metadata.tables["simulated_services"].constraints
    }
    assert {
        "ck_simulated_inventory_capacity_positive",
        "ck_simulated_inventory_remaining_range",
        "ck_simulated_inventory_price_nonnegative",
    } <= {
        constraint.name
        for constraint in Base.metadata.tables["simulated_inventory"].constraints
    }


def test_repeated_migrations_preserve_railway_data(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        station_id = uuid.uuid4()
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO stations (id, station_code, name, city) "
                    "VALUES (:id, 'TST', '测试站', '测试城')"
                ),
                {"id": station_id.hex},
            )
        upgrade_database(settings.database_url)
        upgrade_database(settings.database_url)
        with database.engine.connect() as connection:
            row = connection.execute(
                text("SELECT station_code, name, city FROM stations WHERE id = :id"),
                {"id": station_id.hex},
            ).one()
        assert tuple(row) == ("TST", "测试站", "测试城")
        assert current_revision(database.engine) == head_revision()
    finally:
        database.dispose()


def test_seed_covers_twelve_cities_and_same_city_multiple_stations(
    settings: Settings,
) -> None:
    database = _seeded_database(settings)
    try:
        with database.session() as session:
            stations = list(session.scalars(select(Station).order_by(Station.city)))
            codes = [station.station_code for station in stations]
            cities = {station.city for station in stations}
            by_city: dict[str, list[str]] = {}
            for station in stations:
                by_city.setdefault(station.city, []).append(station.name)

        assert len(codes) == len(set(codes))
        assert cities == set(PLANNED_CITIES)
        assert len(cities) == 12
        for city in PLANNED_CITIES:
            assert len(by_city[city]) >= 2
        assert {"武汉", "汉口", "武汉东"} <= set(by_city["武汉"])
        assert {"上海", "上海虹桥", "上海南"} <= set(by_city["上海"])
        assert {"北京", "北京南", "北京西"} <= set(by_city["北京"])
        verified_names = {
            "汉口", "上海虹桥", "北京南", "杭州东",
            "广州", "深圳东", "成都东", "重庆北",
        }
        all_names = {
            name
            for names in by_city.values()
            for name in names
        }
        assert verified_names <= all_names
    finally:
        database.dispose()


def test_seed_is_idempotent_and_preserves_modified_inventory_and_candidate_ids(
    settings: Settings,
) -> None:
    database = _seeded_database(settings)
    try:
        with database.session() as session:
            service = session.scalar(
                select(SimulatedService).where(SimulatedService.train_number == "G2368")
            )
            assert service is not None
            original_id = service.id
            inventory = session.scalar(
                select(SimulatedInventory).where(
                    SimulatedInventory.service_id == service.id,
                    SimulatedInventory.seat_type == SeatType.SECOND_CLASS.value,
                )
            )
            assert inventory is not None
            assert inventory.remaining == 2
            assert inventory.price_fen == 37100
            inventory.remaining = 7
            station = session.scalar(select(Station).where(Station.station_code == "HKN"))
            assert station is not None
            station.name = "汉口站用户改名"
            counts_before = (
                session.scalar(select(text("COUNT(*)")).select_from(Station)),
                session.scalar(select(text("COUNT(*)")).select_from(SimulatedService)),
                session.scalar(select(text("COUNT(*)")).select_from(SimulatedInventory)),
            )

        with database.session() as session:
            summary = seed_simulated_railway(
                session,
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 27),
            )
        assert summary.stations_inserted == 0
        assert summary.services_inserted == 0
        assert summary.inventory_inserted == 0
        assert summary.services_existing > 0
        assert summary.inventory_existing > 0

        with database.session() as session:
            again = session.scalar(
                select(SimulatedService).where(SimulatedService.train_number == "G2368")
            )
            assert again is not None
            assert again.id == original_id
            refreshed = session.scalar(
                select(SimulatedInventory).where(
                    SimulatedInventory.service_id == original_id,
                    SimulatedInventory.seat_type == SeatType.SECOND_CLASS.value,
                )
            )
            assert refreshed is not None
            assert refreshed.remaining == 7
            station = session.scalar(select(Station).where(Station.station_code == "HKN"))
            assert station is not None
            assert station.name == "汉口站用户改名"
            counts_after = (
                session.scalar(select(text("COUNT(*)")).select_from(Station)),
                session.scalar(select(text("COUNT(*)")).select_from(SimulatedService)),
                session.scalar(select(text("COUNT(*)")).select_from(SimulatedInventory)),
            )
        assert counts_after == counts_before
    finally:
        database.dispose()


def test_default_seed_window_reaches_both_endpoints_and_extends_idempotently(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            narrow = seed_simulated_railway(
                session,
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 27),
            )
            first_id = session.scalar(
                select(SimulatedService.id).where(SimulatedService.train_number == "G2368")
            )
        assert narrow.services_inserted > 0

        with database.session() as session:
            full = seed_simulated_railway(session)
            assert full.services_inserted > 0
            assert full.stations_inserted == 0
        with database.session() as session:
            first_count = session.scalar(select(text("COUNT(*)")).select_from(SimulatedService))
            assert session.scalar(
                select(SimulatedService.id).where(SimulatedService.train_number == "G2368")
            ) == first_id
            start_utc = datetime(2026, 12, 19, 16, 0, tzinfo=UTC)
            assert (
                session.scalar(
                    select(text("COUNT(*)"))
                    .select_from(SimulatedService)
                    .where(SimulatedService.departure_at >= start_utc)
                )
                > 0
            )
            assert (
                session.scalar(
                    select(text("COUNT(*)"))
                    .select_from(SimulatedService)
                    .where(
                        SimulatedService.departure_at
                        < datetime(2027, 6, 30, 16, 0, tzinfo=UTC)
                    )
                )
                > 0
            )
            assert full.end_date == DEFAULT_SEED_END_DATE
            assert full.start_date == DEFAULT_SEED_START_DATE

        with database.session() as session:
            repeat = seed_simulated_railway(session)
        assert repeat.services_inserted == 0
        assert repeat.inventory_inserted == 0
        with database.session() as session:
            assert (
                session.scalar(select(text("COUNT(*)")).select_from(SimulatedService))
                == first_count
            )
    finally:
        database.dispose()


def test_seeded_cross_midnight_service_and_missing_stop_metadata(settings: Settings) -> None:
    database = _seeded_database(settings)
    try:
        with database.session() as session:
            overnight = session.scalar(
                select(SimulatedService).where(SimulatedService.train_number == "D3096")
            )
            assert overnight is not None
            assert overnight.stops is not None
            assert overnight.arrival_at > overnight.departure_at
            assert (overnight.arrival_at - overnight.departure_at).total_seconds() == 480 * 60
            missing = session.scalar(
                select(SimulatedService).where(SimulatedService.train_number == "G1022")
            )
            assert missing is not None
            assert missing.stops is None
            g2368 = session.scalar(
                select(SimulatedService).where(SimulatedService.train_number == "G2368")
            )
            assert g2368 is not None
            assert g2368.stops is not None
            assert len(g2368.stops) == 12
            assert g2368.stops[0]["station_name"] == "汉口"
            assert g2368.stops[-1]["station_name"] == "上海虹桥"
    finally:
        database.dispose()


def test_database_constraints_reject_invalid_railway_rows(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        station_a = uuid.uuid4()
        station_b = uuid.uuid4()
        service_id = uuid.uuid4()
        departure = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
        arrival = datetime(2026, 12, 25, 4, 0, tzinfo=UTC)

        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO stations (id, station_code, name, city) "
                    "VALUES (:id, :code, :name, :city)"
                ),
                [
                    {"id": station_a.hex, "code": "AAA", "name": "甲站", "city": "甲城"},
                    {"id": station_b.hex, "code": "BBB", "name": "乙站", "city": "乙城"},
                ],
            )

        def _insert_service(
            *,
            service_uuid: uuid.UUID,
            origin: uuid.UUID = station_a,
            destination: uuid.UUID = station_b,
            dep: datetime = departure,
        ) -> None:
            with database.engine.begin() as connection:
                connection.execute(
                    insert(SimulatedService.__table__).values(
                        id=service_uuid,
                        train_number="G9999",
                        origin_station_id=origin,
                        destination_station_id=destination,
                        departure_at=dep,
                        arrival_at=arrival,
                        stops=None,
                    )
                )

        _insert_service(service_uuid=service_id)

        with pytest.raises(IntegrityError):
            _insert_service(service_uuid=uuid.uuid4())

        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO stations (id, station_code, name, city) "
                        "VALUES (:id, 'AAA', '重复站', '甲城')"
                    ),
                    {"id": uuid.uuid4().hex},
                )

        with pytest.raises(IntegrityError):
            _insert_service(
                service_uuid=uuid.uuid4(),
                origin=uuid.uuid4(),
                dep=datetime(2026, 12, 26, 0, 0, tzinfo=UTC),
            )

        def _insert_inventory(
            *,
            service_uuid: uuid.UUID = service_id,
            seat_type: str = "SECOND_CLASS",
            capacity: int = 10,
            remaining: int | None = 5,
            price_fen: int | None = 10000,
        ) -> None:
            with database.engine.begin() as connection:
                connection.execute(
                    insert(SimulatedInventory.__table__).values(
                        id=uuid.uuid4(),
                        service_id=service_uuid,
                        seat_type=seat_type,
                        capacity=capacity,
                        remaining=remaining,
                        price_fen=price_fen,
                    )
                )

        _insert_inventory()
        # 未知余票/未知价格允许为 NULL。
        _insert_inventory(seat_type="FIRST_CLASS", remaining=None, price_fen=None)

        with pytest.raises(IntegrityError):
            _insert_inventory()
        with pytest.raises(IntegrityError):
            _insert_inventory(seat_type="NO_SEAT", capacity=0)
        with pytest.raises(IntegrityError):
            _insert_inventory(seat_type="HARD_SEAT", remaining=-1)
        with pytest.raises(IntegrityError):
            _insert_inventory(seat_type="HARD_SEAT", remaining=11)
        with pytest.raises(IntegrityError):
            _insert_inventory(seat_type="HARD_SEAT", price_fen=-1)
        with pytest.raises(IntegrityError):
            _insert_inventory(seat_type="HARD_SEAT", service_uuid=uuid.uuid4())

        with database.engine.connect() as connection:
            remaining = connection.execute(
                text(
                    "SELECT remaining FROM simulated_inventory "
                    "WHERE service_id = :service_id AND seat_type = 'FIRST_CLASS'"
                ),
                {"service_id": service_id.hex},
            ).scalar_one()
        assert remaining is None
    finally:
        database.dispose()


def test_seed_summary_type_has_expected_defaults(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            summary = seed_simulated_railway(
                session,
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 20),
            )
        assert summary.start_date == date(2026, 12, 20)
        assert summary.end_date == date(2026, 12, 20)
        assert summary.stations_inserted == 32
    finally:
        database.dispose()


def test_startup_checks_cover_railway_tables_and_indexes(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        ready = inspect_runtime(database, settings)
        assert ready.ready is True
        assert ready.checks == {
            "configuration": "OK",
            "database": "OK",
            "migrations": "OK",
            "models": "OK",
            "indexes": "OK",
        }

        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX ix_stations_city")
        missing_index = inspect_runtime(database, settings)
        assert missing_index.ready is False
        assert missing_index.checks["indexes"] == "FAILED"
        assert "indexes_missing" in {issue.code for issue in missing_index.issues}

        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE simulated_inventory")
        missing_table = inspect_runtime(database, settings)
        assert missing_table.ready is False
        assert missing_table.checks["models"] == "FAILED"
        assert "models_missing" in {issue.code for issue in missing_table.issues}
    finally:
        database.dispose()
