from __future__ import annotations

from app.railway.schemas import SeatOffer, StationInfo, Train
from app.trips.schemas import PlanLeg, ServiceSnapshot, StationSnapshot


def station_snapshot(station: StationInfo) -> StationSnapshot:
    return StationSnapshot(
        id=station.id,
        station_code=station.station_code,
        name=station.name,
        city=station.city,
    )


def snapshot_from_train(train: Train, offer: SeatOffer) -> ServiceSnapshot:
    return ServiceSnapshot(
        candidate_id=train.candidate_id,
        train_number=train.train_number,
        train_type=train.train_type,
        origin_station=station_snapshot(train.origin_station),
        destination_station=station_snapshot(train.destination_station),
        departure_at=train.departure_at,
        arrival_at=train.arrival_at,
        duration_minutes=train.duration_minutes,
        remaining=offer.remaining,
        availability=offer.availability,
        queried_at=train.queried_at,
    )


def leg_from_train(train: Train, offer: SeatOffer, position: int) -> PlanLeg:
    return PlanLeg(
        position=position,
        service_snapshot=snapshot_from_train(train, offer),
        seat_type=offer.seat_type,
        price_fen=offer.price_fen,
        source=train.source,
    )


__all__ = ["leg_from_train", "snapshot_from_train", "station_snapshot"]
