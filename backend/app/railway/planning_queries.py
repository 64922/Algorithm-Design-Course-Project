"""规划内部共享的车次窗口查询实现（非新增工具协议）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.railway.enums import LocationKind, SeatType, TrainType, train_type_from_number
from app.railway.locations import resolve_location_matches
from app.railway.models import SimulatedService, Station
from app.railway.queries import build_train, station_info
from app.railway.schemas import StationInfo, Train


def query_trains_between(
    session: Session,
    *,
    origin: str,
    destination: str,
    departure_from: datetime,
    departure_to: datetime,
    passenger_count: int,
    train_types: list[TrainType] | None,
    seat_types: list[SeatType] | None,
    queried_at: datetime,
) -> list[Train]:
    station_rows = list(
        session.scalars(select(Station).order_by(Station.city, Station.station_code))
    )
    stations = [station_info(station) for station in station_rows]
    stations_by_id: dict[uuid.UUID, StationInfo] = {info.id: info for info in stations}
    origin_matches = resolve_location_matches(stations, origin)
    destination_matches = resolve_location_matches(stations, destination)
    if len(origin_matches) != 1 or len(destination_matches) != 1:
        raise ValueError("规划查询地点无法唯一解析")
    origin_match = origin_matches[0]
    destination_match = destination_matches[0]
    if origin_match.kind is LocationKind.CITY:
        origin_ids = {station.id for station in origin_match.stations}
    else:
        assert origin_match.station is not None
        origin_ids = {origin_match.station.id}
    if destination_match.kind is LocationKind.CITY:
        destination_ids = {station.id for station in destination_match.stations}
    else:
        assert destination_match.station is not None
        destination_ids = {destination_match.station.id}
    statement = (
        select(SimulatedService)
        .options(selectinload(SimulatedService.inventory_rows))
        .where(
            SimulatedService.origin_station_id.in_(origin_ids),
            SimulatedService.destination_station_id.in_(destination_ids),
            SimulatedService.departure_at >= departure_from,
            SimulatedService.departure_at < departure_to,
        )
    )
    services = list(session.scalars(statement))
    train_type_filter = set(train_types) if train_types else None
    seat_filter = set(seat_types) if seat_types else None
    trains: list[Train] = []
    for service in services:
        train_type = train_type_from_number(service.train_number)
        if train_type_filter is not None and train_type not in train_type_filter:
            continue
        train = build_train(
            service,
            stations_by_id=stations_by_id,
            passenger_count=passenger_count,
            queried_at=queried_at,
            seat_filter=seat_filter,
        )
        if train is not None:
            trains.append(train)
    trains.sort(
        key=lambda train: (
            train.departure_at,
            train.train_number,
            str(train.candidate_id),
        )
    )
    return trains


__all__ = ["query_trains_between"]
