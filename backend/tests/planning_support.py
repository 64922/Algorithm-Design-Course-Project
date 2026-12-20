from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime

from app.core.time import SHANGHAI_TZ, to_utc
from app.planning.schemas import OptionSegment
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    AvailabilityStatus,
    DataSource,
    LocationKind,
    SeatType,
    TrainType,
    train_type_from_number,
)
from app.railway.schemas import SeatOffer, StationInfo, Train
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.schemas import (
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

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
STATIONS: dict[str, tuple[str, str]] = {
    "BJP": ("北京", "北京"),
    "VNP": ("北京南", "北京"),
    "BXP": ("北京西", "北京"),
    "SHH": ("上海", "上海"),
    "AOH": ("上海虹桥", "上海"),
    "SNH": ("上海南", "上海"),
    "WHN": ("武汉", "武汉"),
    "HKN": ("汉口", "武汉"),
    "WDN": ("武汉东", "武汉"),
    "NKH": ("南京南", "南京"),
    "NJH": ("南京", "南京"),
    "HGH": ("杭州东", "杭州"),
    "GZQ": ("广州", "广州"),
    "IZQ": ("广州南", "广州"),
    "IOQ": ("深圳北", "深圳"),
    "CWQ": ("长沙南", "长沙"),
    "CSQ": ("长沙", "长沙"),
    "ICW": ("成都东", "成都"),
    "CUW": ("重庆北", "重庆"),
    "EAY": ("西安北", "西安"),
}


def station_snapshot(code: str) -> StationSnapshot:
    name, city = STATIONS[code]
    return StationSnapshot(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"station:{code}"),
        station_code=code,
        name=name,
        city=city,
    )


def station_info(code: str) -> StationInfo:
    snapshot = station_snapshot(code)
    return StationInfo(
        id=snapshot.id,
        station_code=snapshot.station_code,
        name=snapshot.name,
        city=snapshot.city,
    )


def city_location(city: str) -> SegmentLocation:
    return SegmentLocation(kind=LocationKind.CITY, city=city)


def station_location(code: str) -> SegmentLocation:
    name, city = STATIONS[code]
    return SegmentLocation(
        kind=LocationKind.STATION,
        city=city,
        station_id=station_snapshot(code).id,
        station_code=code,
        station_name=name,
    )


def sh_dt(day: int, hour: int, minute: int = 0, *, month: int = 12, year: int = 2026) -> datetime:
    return to_utc(datetime(year, month, day, hour, minute, tzinfo=SHANGHAI_TZ))


def offer(
    seat_type: SeatType,
    price_fen: int | None,
    remaining: int | None,
    *,
    passenger_count: int = 1,
) -> SeatOffer:
    if remaining is None:
        availability = AvailabilityStatus.UNKNOWN
    elif remaining >= passenger_count:
        availability = AvailabilityStatus.AVAILABLE
    else:
        availability = AvailabilityStatus.INSUFFICIENT
    return SeatOffer(
        seat_type=seat_type,
        seat_type_name=SEAT_TYPE_NAMES[seat_type],
        price_fen=price_fen,
        availability=availability,
        remaining=remaining,
        required_passengers=passenger_count,
    )


def make_train(
    train_number: str,
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
    arrival_at: datetime,
    *,
    seats: Iterable[SeatOffer] | None = None,
    queried_at: datetime = NOW,
    candidate_id: uuid.UUID | None = None,
) -> Train:
    origin = station_info(origin_code)
    destination = station_info(destination_code)
    duration = int((to_utc(arrival_at) - to_utc(departure_at)).total_seconds() // 60)
    return Train(
        candidate_id=candidate_id or uuid.uuid4(),
        train_number=train_number,
        train_type=train_type_from_number(train_number),
        train_type_name="测试车型",
        origin_station=origin,
        destination_station=destination,
        departure_at=to_utc(departure_at),
        arrival_at=to_utc(arrival_at),
        duration_minutes=duration,
        seats=list(
            seats
            if seats is not None
            else [offer(SeatType.SECOND_CLASS, 10000, 10, passenger_count=1)]
        ),
        source=DataSource.LOCAL_SIMULATED,
        queried_at=queried_at,
    )


def leg_from_train(
    train: Train,
    seat_type: SeatType,
    *,
    position: int = 1,
    queried_at: datetime | None = None,
) -> PlanLeg:
    selected = next(item for item in train.seats if item.seat_type is seat_type)
    snapshot = ServiceSnapshot(
        candidate_id=train.candidate_id,
        train_number=train.train_number,
        train_type=train.train_type,
        origin_station=StationSnapshot(
            id=train.origin_station.id,
            station_code=train.origin_station.station_code,
            name=train.origin_station.name,
            city=train.origin_station.city,
        ),
        destination_station=StationSnapshot(
            id=train.destination_station.id,
            station_code=train.destination_station.station_code,
            name=train.destination_station.name,
            city=train.destination_station.city,
        ),
        departure_at=train.departure_at,
        arrival_at=train.arrival_at,
        duration_minutes=train.duration_minutes,
        remaining=selected.remaining,
        availability=selected.availability,
        queried_at=queried_at or train.queried_at,
    )
    return PlanLeg(
        position=position,
        service_snapshot=snapshot,
        seat_type=selected.seat_type,
        price_fen=selected.price_fen,
        source=train.source,
    )


def make_leg(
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
    train_type: TrainType | None = None,
) -> PlanLeg:
    train = make_train(
        train_number,
        origin_code,
        destination_code,
        departure_at,
        arrival_at,
        seats=[
            offer(
                seat_type,
                price_fen,
                remaining,
                passenger_count=1,
            )
        ],
    )
    leg = leg_from_train(train, seat_type, position=position)
    if train_type is not None and train.train_type is not train_type:
        leg.service_snapshot.train_type = train_type
    return leg


def make_segment(
    position: int,
    origin: SegmentLocation,
    destination: SegmentLocation,
    departure_date: date,
    legs: list[PlanLeg] | None = None,
    *,
    departure_after: datetime | None = None,
    arrival_before: datetime | None = None,
    train_types: list[TrainType] | None = None,
    seat_types: list[SeatType] | None = None,
    direct_only: bool = False,
    min_stay_minutes: int | None = None,
) -> PlanSegment:
    return PlanSegment(
        position=position,
        origin=origin,
        destination=destination,
        constraints=SegmentConstraints(
            departure_date=departure_date,
            departure_after=departure_after,
            arrival_before=arrival_before,
            train_types=train_types,
            seat_types=seat_types,
            direct_only=direct_only,
            min_stay_minutes=min_stay_minutes,
        ),
        legs=legs or [],
    )


def make_passengers(count: int) -> list[PassengerRecord]:
    names = ["本人", "小王", "小李", "小张", "小陈"]
    return [
        PassengerRecord(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"passenger:{index + 1}"),
            display_name=names[index],
            position=index + 1,
        )
        for index in range(count)
    ]


def make_plan(
    segments: list[PlanSegment],
    *,
    passengers: list[PassengerRecord] | None = None,
    trip_type: TripType = TripType.ONE_WAY,
    hard_budget: BudgetSpec | None = None,
    preferred_budget: BudgetSpec | None = None,
    direct_only: bool = False,
    plan_id: uuid.UUID | None = None,
) -> TripPlan:
    return TripPlan(
        id=plan_id or uuid.uuid5(uuid.NAMESPACE_URL, "plan:test"),
        title="测试计划",
        trip_type=trip_type,
        status=TripStatus.DRAFT,
        passengers=passengers or make_passengers(1),
        segments=segments,
        hard_budget=hard_budget,
        preferred_budget=preferred_budget,
        constraints=PlanConstraints(direct_only=direct_only),
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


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


def single_option(leg, segment=None):
    plan = make_plan(
        [
            segment
            or make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            )
        ],
        passengers=make_passengers(1),
    )
    return plan, [OptionSegment(segment_position=1, legs=[leg])]
