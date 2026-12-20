"""模拟车次/席别/经停的领域对象转换辅助函数。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time, timedelta

from app.core.time import SHANGHAI_TZ, to_utc
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    SEAT_TYPE_ORDER,
    SOURCE_LOCAL_SIMULATED,
    TRAIN_TYPE_NAMES,
    AvailabilityStatus,
    SeatType,
    train_type_from_number,
)
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.railway.schemas import (
    SeatOffer,
    StationInfo,
    Train,
    TrainStop,
    validate_stored_stops,
)


def evaluate_availability(
    remaining: int | None,
    passenger_count: int,
) -> AvailabilityStatus:
    if remaining is None:
        return AvailabilityStatus.UNKNOWN
    if remaining >= passenger_count:
        return AvailabilityStatus.AVAILABLE
    return AvailabilityStatus.INSUFFICIENT


def _seat_offer(
    inventory: SimulatedInventory,
    passenger_count: int,
) -> SeatOffer:
    seat_type = SeatType(inventory.seat_type)
    remaining = inventory.remaining
    return SeatOffer(
        seat_type=seat_type,
        seat_type_name=SEAT_TYPE_NAMES[seat_type],
        price_fen=inventory.price_fen,
        availability=evaluate_availability(remaining, passenger_count),
        remaining=remaining,
        required_passengers=passenger_count,
    )


def build_train(
    service: SimulatedService,
    *,
    stations_by_id: dict[uuid.UUID, StationInfo],
    passenger_count: int,
    queried_at: datetime,
    seat_filter: set[SeatType] | None,
) -> Train | None:
    inventory_rows = list(service.inventory_rows)
    if seat_filter is not None:
        inventory_rows = [row for row in inventory_rows if SeatType(row.seat_type) in seat_filter]
    if seat_filter is not None and not inventory_rows:
        return None
    origin_info = stations_by_id.get(service.origin_station_id)
    destination_info = stations_by_id.get(service.destination_station_id)
    if origin_info is None or destination_info is None:
        return None
    train_type = train_type_from_number(service.train_number)
    departure_at = to_utc(service.departure_at)
    arrival_at = to_utc(service.arrival_at)
    duration_minutes = int((arrival_at - departure_at).total_seconds() // 60)
    inventory_rows.sort(key=lambda row: SEAT_TYPE_ORDER[SeatType(row.seat_type)])
    seats = [_seat_offer(row, passenger_count) for row in inventory_rows]
    return Train(
        candidate_id=service.id,
        train_number=service.train_number,
        train_type=train_type,
        train_type_name=TRAIN_TYPE_NAMES[train_type],
        origin_station=origin_info,
        destination_station=destination_info,
        departure_at=departure_at,
        arrival_at=arrival_at,
        duration_minutes=duration_minutes,
        seats=seats,
        source=SOURCE_LOCAL_SIMULATED,
        queried_at=queried_at,
    )


def build_stops(service: SimulatedService) -> list[TrainStop] | None:
    if service.stops is None:
        return None
    validated = validate_stored_stops(service.stops)
    business_date = to_utc(service.departure_at).astimezone(SHANGHAI_TZ).date()

    def _timestamp(day_offset: int, value: str | None) -> datetime | None:
        if value is None:
            return None
        stop_date = business_date + timedelta(days=day_offset)
        local_dt = datetime.combine(stop_date, time.fromisoformat(value), tzinfo=SHANGHAI_TZ)
        return local_dt.astimezone(UTC)

    return [
        TrainStop(
            sequence=index + 1,
            station_name=stop.station_name,
            station_code=stop.station_code,
            day_offset=stop.day_offset,
            arrival_at=_timestamp(stop.day_offset, stop.arrival_time),
            departure_at=_timestamp(stop.day_offset, stop.departure_time),
        )
        for index, stop in enumerate(validated)
    ]


def station_info(station: Station) -> StationInfo:
    return StationInfo(
        id=station.id,
        station_code=station.station_code,
        name=station.name,
        city=station.city,
    )



__all__ = [
    "build_stops",
    "build_train",
    "evaluate_availability",
    "station_info",
]
