from __future__ import annotations

from enum import StrEnum


class ToolStatus(StrEnum):
    SUCCESS = "SUCCESS"
    NO_RESULT = "NO_RESULT"
    NEEDS_INPUT = "NEEDS_INPUT"
    UNAVAILABLE = "UNAVAILABLE"
    CONFLICT = "CONFLICT"
    FAILED = "FAILED"


class LocationKind(StrEnum):
    CITY = "CITY"
    STATION = "STATION"


class TrainType(StrEnum):
    G = "G"
    D = "D"
    C = "C"
    Z = "Z"
    T = "T"
    K = "K"
    OTHER = "OTHER"


TRAIN_TYPE_NAMES: dict[TrainType, str] = {
    TrainType.G: "高铁",
    TrainType.D: "动车",
    TrainType.C: "城际",
    TrainType.Z: "直达特快",
    TrainType.T: "特快",
    TrainType.K: "快速",
    TrainType.OTHER: "其他",
}


def train_type_from_number(train_number: str) -> TrainType:
    prefix = train_number.strip().upper()[:1]
    for candidate in TrainType:
        if candidate is not TrainType.OTHER and candidate.value == prefix:
            return candidate
    return TrainType.OTHER


class SeatType(StrEnum):
    BUSINESS_CLASS = "BUSINESS_CLASS"
    FIRST_CLASS = "FIRST_CLASS"
    SECOND_CLASS = "SECOND_CLASS"
    SOFT_SLEEPER = "SOFT_SLEEPER"
    HARD_SLEEPER = "HARD_SLEEPER"
    HARD_SEAT = "HARD_SEAT"
    NO_SEAT = "NO_SEAT"


SEAT_TYPE_NAMES: dict[SeatType, str] = {
    SeatType.BUSINESS_CLASS: "商务座",
    SeatType.FIRST_CLASS: "一等座",
    SeatType.SECOND_CLASS: "二等座",
    SeatType.SOFT_SLEEPER: "软卧",
    SeatType.HARD_SLEEPER: "硬卧",
    SeatType.HARD_SEAT: "硬座",
    SeatType.NO_SEAT: "无座",
}

SEAT_TYPE_ORDER: dict[SeatType, int] = {
    seat_type: index for index, seat_type in enumerate(SeatType)
}


class AvailabilityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    INSUFFICIENT = "INSUFFICIENT"
    UNKNOWN = "UNKNOWN"
    NOT_OFFERED = "NOT_OFFERED"


class DataSource(StrEnum):
    LOCAL_SIMULATED = "LOCAL_SIMULATED"


SOURCE_LOCAL_SIMULATED = DataSource.LOCAL_SIMULATED
