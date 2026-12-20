from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select

from app.core.config import Settings
from app.core.time import SHANGHAI_TZ
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, TrainType
from app.trips.enums import TripStatus, TripType
from app.trips.models import Passenger
from app.trips.schemas import (
    PlanLeg,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    ServiceSnapshot,
    StationSnapshot,
    TripDraft,
)
from app.trips.seed import seed_passengers

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
STATIONS = {
    "HKN": ("汉口", "武汉"),
    "WHN": ("武汉", "武汉"),
    "AOH": ("上海虹桥", "上海"),
    "SHH": ("上海", "上海"),
    "NKH": ("南京南", "南京"),
    "VNP": ("北京南", "北京"),
}


def _station(code: str) -> StationSnapshot:
    name, city = STATIONS[code]
    return StationSnapshot(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"station:{code}"),
        station_code=code,
        name=name,
        city=city,
    )


def _city_location(city: str) -> SegmentLocation:
    return SegmentLocation(kind="CITY", city=city)


def _station_location(code: str) -> SegmentLocation:
    name, city = STATIONS[code]
    return SegmentLocation(
        kind="STATION",
        city=city,
        station_id=uuid.uuid5(uuid.NAMESPACE_URL, f"station:{code}"),
        station_code=code,
        station_name=name,
    )


def _local(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=SHANGHAI_TZ)


def _leg(
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
    arrival_at: datetime,
    *,
    position: int = 1,
    seat_type: SeatType = SeatType.SECOND_CLASS,
    price_fen: int | None = 10000,
    remaining: int | None = 5,
    availability: AvailabilityStatus = AvailabilityStatus.AVAILABLE,
    queried_at: datetime = NOW,
) -> PlanLeg:
    snapshot = ServiceSnapshot(
        candidate_id=uuid.uuid4(),
        train_number="G1",
        train_type=TrainType.G,
        origin_station=_station(origin_code),
        destination_station=_station(destination_code),
        departure_at=departure_at,
        arrival_at=arrival_at,
        duration_minutes=int((arrival_at - departure_at).total_seconds() // 60),
        remaining=remaining,
        availability=availability,
        queried_at=queried_at,
    )
    return PlanLeg(
        position=position,
        service_snapshot=snapshot,
        seat_type=seat_type,
        price_fen=price_fen,
        source=DataSource.LOCAL_SIMULATED,
    )


def _constraints(
    departure_date: date = date(2026, 12, 25),
    **overrides: object,
) -> SegmentConstraints:
    return SegmentConstraints(departure_date=departure_date, **overrides)


def _segment(
    position: int,
    origin: SegmentLocation,
    destination: SegmentLocation,
    departure_date: date = date(2026, 12, 25),
    legs: list[PlanLeg] | None = None,
    **constraint_overrides: object,
) -> PlanSegment:
    return PlanSegment(
        position=position,
        origin=origin,
        destination=destination,
        constraints=_constraints(departure_date, **constraint_overrides),
        legs=legs or [],
    )


def _draft(
    *passenger_ids: uuid.UUID,
    segments: list[PlanSegment] | None = None,
    trip_type: TripType = TripType.ONE_WAY,
    **overrides: object,
) -> TripDraft:
    payload: dict[str, object] = {
        "title": "武汉到上海",
        "trip_type": trip_type,
        "status": TripStatus.DRAFT,
        "passenger_ids": list(passenger_ids),
        "segments": segments
        if segments is not None
        else [_segment(1, _city_location("武汉"), _city_location("上海"))],
    }
    payload.update(overrides)
    return TripDraft.model_validate(payload)


def _seed_passenger_ids(settings: Settings) -> tuple[Database, list[uuid.UUID]]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_passengers(session)
    with database.session() as session:
        ids = list(session.scalars(select(Passenger.id).order_by(Passenger.position)))
    return database, ids
