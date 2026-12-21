from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from planning_support import make_train, offer, sh_dt
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ
from app.planning.service import PlanningService
from app.railway.enums import SeatType
from app.railway.schemas import Train
from app.railway.seed import seed_simulated_railway
from app.trips import service as trips_service
from app.trips.enums import TripType
from app.trips.models import Passenger
from app.trips.schemas import (
    PassengerRecord,
    PlanConstraints,
    PlanSegment,
    TripDraft,
    TripPlan,
)
from app.trips.seed import seed_passengers

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


class CountingLookup:
    """受控 TrainLookup：记录查询调用，只返回指定路线/日期的合成车次。"""

    def __init__(
        self,
        routes: dict[tuple[str, str], tuple[str, int, int]],
        *,
        allowed_dates: set[date] | None = None,
    ) -> None:
        self.routes = routes
        self.allowed_dates = allowed_dates
        self.calls: list[tuple[str, str, str]] = []

    def find_trains_between(
        self,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        train_types: list[Any] | None = None,
        seat_types: list[Any] | None = None,
    ) -> list[Train]:
        local_day = departure_from.astimezone(SHANGHAI_TZ).date()
        self.calls.append((origin, destination, local_day.isoformat()))
        if self.allowed_dates is not None and local_day not in self.allowed_dates:
            return []
        spec = self.routes.get((origin, destination))
        if spec is None:
            return []
        train_number, depart_hour, duration_hours = spec
        codes = {
            ("武汉", "南京"): ("WHN", "NKH"),
            ("南京", "上海"): ("NKH", "SHH"),
            ("上海", "杭州"): ("AOH", "HGH"),
            ("杭州", "上海"): ("HGH", "AOH"),
            ("上海", "武汉"): ("AOH", "HKN"),
            ("武汉", "上海"): ("WHN", "AOH"),
        }
        origin_code, destination_code = codes.get(
            (origin, destination), ("WHN", "SHH")
        )
        departure = datetime.combine(
            local_day, time(depart_hour, 0), tzinfo=SHANGHAI_TZ
        ).astimezone(UTC)
        arrival = departure + timedelta(hours=duration_hours)
        if not departure_from <= departure < departure_to:
            return []
        return [
            make_train(
                train_number,
                origin_code,
                destination_code,
                departure,
                arrival,
                seats=[
                    offer(
                        SeatType.SECOND_CLASS,
                        10000,
                        10,
                        passenger_count=passenger_count,
                    ),
                    offer(
                        SeatType.FIRST_CLASS,
                        16000,
                        8,
                        passenger_count=passenger_count,
                    ),
                ],
                queried_at=FIXED_NOW,
            )
        ]


DEFAULT_ROUTES = {
    ("武汉", "上海"): ("G100", 8, 4),
    ("上海", "武汉"): ("G200", 14, 4),
    ("武汉", "南京"): ("G300", 8, 2),
    ("南京", "上海"): ("G400", 11, 2),
    ("上海", "杭州"): ("G500", 8, 1),
}


def prepare_database(settings: Any) -> None:
    from app.database.migrate import upgrade_database
    from app.database.session import Database

    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=date(2026, 12, 25),
                end_date=date(2026, 12, 27),
            )
            seed_passengers(session)
    finally:
        database.dispose()


def seeded_passengers(session: Session, count: int) -> list[PassengerRecord]:
    rows = list(
        session.query(Passenger).order_by(Passenger.position).limit(count)
    )
    return [
        PassengerRecord(
            id=row.id, display_name=row.display_name, position=row.position
        )
        for row in rows
    ]


def fake_plan(
    session: Session,
    *,
    trip_type: TripType,
    segments: list[tuple[str, str, date]],
    passenger_count: int = 2,
    plan_id: Any = None,
    windows: dict[int, dict[str, Any]] | None = None,
) -> TripPlan:
    from app.trips.location_matching import station_matches_location  # noqa: F401

    passengers = seeded_passengers(session, passenger_count)
    plan_segments: list[PlanSegment] = []
    for index, (origin, destination, day) in enumerate(segments, start=1):
        from app.railway.enums import LocationKind
        from app.trips.schemas import SegmentConstraints, SegmentLocation

        plan_segments.append(
            PlanSegment(
                position=index,
                origin=SegmentLocation(kind=LocationKind.CITY, city=origin),
                destination=SegmentLocation(kind=LocationKind.CITY, city=destination),
                constraints=SegmentConstraints(
                    departure_date=day,
                    **(windows or {}).get(index, {}),
                ),
            )
        )
    import uuid

    plan = TripPlan(
        id=plan_id or uuid.uuid4(),
        title="合成计划",
        trip_type=trip_type,
        status="DRAFT",
        passengers=passengers,
        segments=plan_segments,
        constraints=PlanConstraints(),
        revision=1,
        created_at=FIXED_NOW,
        updated_at=FIXED_NOW,
    )
    return plan


def create_planned_trip(
    session: Session,
    plan: TripPlan,
    lookup: CountingLookup,
) -> TripPlan:
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    result = service.plan_trip(plan)
    assert result.feasible, result.coverage_gaps
    evaluation = (
        result.recommendation.recommended[0].evaluation
        if result.recommendation is not None and result.recommendation.recommended
        else result.feasible[0]
    )
    legs_by_position = {
        segment.segment_position: segment.legs
        for segment in evaluation.option.segments
    }
    segments = [
        segment.model_copy(
            update={"legs": legs_by_position.get(segment.position, [])}
        )
        for segment in plan.segments
    ]
    draft = TripDraft(
        title=plan.title,
        trip_type=plan.trip_type,
        status=plan.status,
        passenger_ids=[item.id for item in plan.passengers],
        segments=segments,
        hard_budget=plan.hard_budget,
        preferred_budget=plan.preferred_budget,
        constraints=plan.constraints,
    )
    return trips_service.create_trip(
        session, draft, trip_id=plan.id, now=FIXED_NOW
    )


__all__ = [
    "CountingLookup",
    "DEFAULT_ROUTES",
    "FIXED_NOW",
    "create_planned_trip",
    "fake_plan",
    "make_train",
    "offer",
    "prepare_database",
    "seeded_passengers",
    "sh_dt",
]
