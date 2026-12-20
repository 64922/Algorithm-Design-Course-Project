from __future__ import annotations

from typing import Protocol

from app.railway.enums import LocationKind
from app.trips.primitives import SegmentLocation


class StationLike(Protocol):
    city: str
    station_code: str


def station_matches_location(station: StationLike, location: SegmentLocation) -> bool:
    if location.kind is LocationKind.CITY:
        return station.city == location.city
    return station.station_code == location.station_code


__all__ = ["StationLike", "station_matches_location"]
