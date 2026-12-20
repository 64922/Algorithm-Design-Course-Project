"""固定模拟候选树构建器（Issue #16）。

全部车次、时间、价格与 UUID 均为固定值，不访问网络或外部服务，不调用模型生成。
"""

from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.time import SHANGHAI_TZ, to_utc  # noqa: E402
from app.railway.enums import (  # noqa: E402
    AvailabilityStatus,
    DataSource,
    LocationKind,
    SeatType,
    train_type_from_number,
)
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType  # noqa: E402
from app.trips.schemas import (  # noqa: E402
    BudgetSpec,
    PassengerRecord,
    PlanConstraints,
    PlanLeg,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    ServiceSnapshot,
    StationSnapshot,
    TripPlan,
)

FIXED_QUERY_AT = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
FIXED_PLAN_TIME = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
STATIONS: dict[str, tuple[str, str]] = {
    "HKN": ("汉口", "武汉"),
    "WHN": ("武汉", "武汉"),
    "AOH": ("上海虹桥", "上海"),
    "SHH": ("上海", "上海"),
    "NKH": ("南京南", "南京"),
    "NJH": ("南京", "南京"),
}


@dataclass(frozen=True)
class PlanningScenario:
    name: str
    title: str
    boundaries: tuple[str, ...]
    plan: TripPlan
    options_by_segment: dict[int, list[list[PlanLeg]]]
    notes: str = ""


def sh_dt(day: int, hour: int, minute: int = 0, *, month: int = 12) -> datetime:
    return to_utc(datetime(2026, month, day, hour, minute, tzinfo=SHANGHAI_TZ))


def _station_snapshot(code: str) -> StationSnapshot:
    name, city = STATIONS[code]
    return StationSnapshot(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"railmind:planning-exp:station:{code}"),
        station_code=code,
        name=name,
        city=city,
    )


def station_location(code: str) -> SegmentLocation:
    name, city = STATIONS[code]
    return SegmentLocation(
        kind=LocationKind.STATION,
        city=city,
        station_id=_station_snapshot(code).id,
        station_code=code,
        station_name=name,
    )


def city_location(city: str) -> SegmentLocation:
    return SegmentLocation(kind=LocationKind.CITY, city=city)


def leg(
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
    arrival_at: datetime,
    *,
    position: int = 1,
    train_number: str = "G1",
    seat_type: SeatType = SeatType.SECOND_CLASS,
    price_fen: int | None = 10000,
    remaining: int | None = 5,
    availability: AvailabilityStatus | None = None,
) -> PlanLeg:
    origin = _station_snapshot(origin_code)
    destination = _station_snapshot(destination_code)
    duration = int((to_utc(arrival_at) - to_utc(departure_at)).total_seconds() // 60)
    resolved_availability = availability
    if resolved_availability is None:
        resolved_availability = (
            AvailabilityStatus.AVAILABLE
            if remaining is not None
            else AvailabilityStatus.UNKNOWN
        )
    candidate_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        (
            f"railmind:planning-exp:leg:{train_number}:{position}:"
            f"{origin_code}:{destination_code}:{to_utc(departure_at).isoformat()}"
        ),
    )
    snapshot = ServiceSnapshot(
        candidate_id=candidate_id,
        train_number=train_number,
        train_type=train_type_from_number(train_number),
        origin_station=origin,
        destination_station=destination,
        departure_at=to_utc(departure_at),
        arrival_at=to_utc(arrival_at),
        duration_minutes=duration,
        remaining=remaining,
        availability=resolved_availability,
        queried_at=FIXED_QUERY_AT,
    )
    return PlanLeg(
        position=position,
        service_snapshot=snapshot,
        seat_type=seat_type,
        price_fen=price_fen,
        source=DataSource.LOCAL_SIMULATED,
    )


def passengers(count: int) -> list[PassengerRecord]:
    names = ["本人", "小王", "小李", "小张", "小陈"]
    return [
        PassengerRecord(
            id=uuid.uuid5(
                uuid.NAMESPACE_URL, f"railmind:planning-exp:passenger:{index + 1}"
            ),
            display_name=names[index],
            position=index + 1,
        )
        for index in range(count)
    ]


def budget(
    amount_fen: int,
    scope: BudgetScope,
    *,
    mode: BudgetMode = BudgetMode.HARD,
    segment_position: int | None = None,
) -> BudgetSpec:
    return BudgetSpec(
        amount_fen=amount_fen,
        scope=scope,
        mode=mode,
        segment_position=segment_position,
    )


def segment(
    position: int,
    origin: SegmentLocation,
    destination: SegmentLocation,
    departure_date: date,
    *,
    legs: list[PlanLeg] | None = None,
    min_stay_minutes: int | None = None,
) -> PlanSegment:
    return PlanSegment(
        position=position,
        origin=origin,
        destination=destination,
        constraints=SegmentConstraints(
            departure_date=departure_date,
            min_stay_minutes=min_stay_minutes,
        ),
        legs=legs or [],
    )


def plan(
    name: str,
    segments: list[PlanSegment],
    *,
    passenger_count: int = 1,
    hard_budget: BudgetSpec | None = None,
    preferred_budget: BudgetSpec | None = None,
) -> TripPlan:
    return TripPlan(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"railmind:planning-exp:plan:{name}"),
        title=f"固定实验：{name}",
        trip_type=TripType.ONE_WAY if len(segments) == 1 else TripType.MULTI_CITY,
        status=TripStatus.DRAFT,
        passengers=passengers(passenger_count),
        segments=segments,
        hard_budget=hard_budget,
        preferred_budget=preferred_budget,
        constraints=PlanConstraints(direct_only=False),
        revision=1,
        created_at=FIXED_PLAN_TIME,
        updated_at=FIXED_PLAN_TIME,
    )


def two_segment_plan(
    name: str,
    *,
    passenger_count: int = 1,
    hard_budget: BudgetSpec | None = None,
    preferred_budget: BudgetSpec | None = None,
    min_stay: int | None = None,
    second_date: date = date(2026, 12, 25),
    locked_first: PlanLeg | None = None,
) -> TripPlan:
    return plan(
        name,
        [
            segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                legs=[locked_first] if locked_first is not None else None,
                min_stay_minutes=min_stay,
            ),
            segment(
                2,
                city_location("上海"),
                city_location("武汉"),
                second_date,
            ),
        ],
        passenger_count=passenger_count,
        hard_budget=hard_budget,
        preferred_budget=preferred_budget,
    )


__all__ = [
    "FIXED_PLAN_TIME",
    "FIXED_QUERY_AT",
    "STATIONS",
    "PlanningScenario",
    "budget",
    "city_location",
    "leg",
    "passengers",
    "plan",
    "segment",
    "sh_dt",
    "station_location",
    "two_segment_plan",
]
