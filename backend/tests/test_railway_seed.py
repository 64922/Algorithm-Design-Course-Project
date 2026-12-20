from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import select, text

from app.core.config import Settings
from app.database.migrate import upgrade_database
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
