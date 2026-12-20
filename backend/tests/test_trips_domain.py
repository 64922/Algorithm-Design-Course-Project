from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from app.core.config import Settings
from app.core.time import SHANGHAI_TZ, to_utc
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, TrainType
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.models import Passenger, TripLeg, TripPassenger, TripSegment
from app.trips.schemas import (
    BudgetSpec,
    PlanConstraints,
    PlanLeg,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    ServiceSnapshot,
    StationSnapshot,
    TripDraft,
)
from app.trips.seed import seed_passengers
from app.trips.service import create_trip, get_trip, save_trip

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


def test_trip_draft_rejects_boundary_and_unknown_field_violations() -> None:
    pid = uuid.uuid4()
    with pytest.raises(ValidationError, match="1～5"):
        _draft()
    with pytest.raises(ValidationError, match="1～5"):
        _draft(*[uuid.uuid4() for _ in range(6)])
    with pytest.raises(ValidationError, match="重复"):
        _draft(pid, pid)
    with pytest.raises(ValidationError, match="1～4"):
        _draft(pid, segments=[])
    with pytest.raises(ValidationError, match="1～4"):
        _draft(
            pid,
            segments=[
                _segment(index, _city_location("武汉"), _city_location("上海"))
                for index in range(1, 6)
            ],
        )
    with pytest.raises(ValidationError, match="有序"):
        _draft(
            pid,
            segments=[
                _segment(2, _city_location("武汉"), _city_location("上海")),
                _segment(1, _city_location("上海"), _city_location("武汉")),
            ],
        )
    with pytest.raises(ValidationError, match="1～4"):
        _segment(5, _city_location("武汉"), _city_location("上海"))

    base_segment = _segment(1, _city_location("武汉"), _city_location("上海"))
    three_legs = [
        _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=1),
        _leg("NKH", "AOH", _local(25, 11), _local(25, 12), position=2),
    ]
    with pytest.raises(ValidationError, match="最多两个"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                *three_legs,
                PlanLeg.model_construct(
                    position=3,
                    service_snapshot=three_legs[0].service_snapshot,
                    seat_type=SeatType.SECOND_CLASS,
                    price_fen=1,
                    source=DataSource.LOCAL_SIMULATED,
                ),
            ],
        )
    with pytest.raises(ValidationError, match="有序"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=2),
                _leg("NKH", "AOH", _local(25, 11), _local(25, 12), position=1),
            ],
        )

    with pytest.raises(ValidationError):
        TripDraft(
            title="x",
            trip_type=TripType.ONE_WAY,
            passenger_ids=[pid],
            segments=[base_segment],
            unknown_field=1,
        )
    with pytest.raises(ValidationError):
        SegmentConstraints(departure_date=date(2026, 12, 25), unknown=1)
    with pytest.raises(ValidationError):
        _draft(pid, segments=[base_segment], hard_budget={"amount_fen": 100})
    for bad_amount in (True, 1.5, "100", -1):
        with pytest.raises(ValidationError):
            BudgetSpec(amount_fen=bad_amount, scope=BudgetScope.TRIP_TOTAL)  # type: ignore[arg-type]


def test_trip_types_model_one_way_round_trip_and_multi_city() -> None:
    pid = uuid.uuid4()
    one_way = _segment(1, _city_location("武汉"), _city_location("上海"))
    assert _draft(pid, segments=[one_way], trip_type=TripType.ONE_WAY).trip_type is TripType.ONE_WAY

    outbound = _segment(1, _city_location("武汉"), _city_location("上海"))
    inbound = _segment(2, _city_location("上海"), _city_location("武汉"))
    round_trip = _draft(
        pid,
        segments=[outbound, inbound],
        trip_type=TripType.ROUND_TRIP,
    )
    assert [segment.position for segment in round_trip.segments] == [1, 2]
    with pytest.raises(ValidationError, match="往返"):
        _draft(pid, segments=[outbound], trip_type=TripType.ROUND_TRIP)
    with pytest.raises(ValidationError, match="往返"):
        _draft(
            pid,
            segments=[outbound, _segment(2, _city_location("上海"), _city_location("南京"))],
            trip_type=TripType.ROUND_TRIP,
        )

    multi = _draft(
        pid,
        segments=[
            _segment(1, _city_location("武汉"), _city_location("南京")),
            _segment(2, _city_location("南京"), _city_location("上海")),
            _segment(3, _city_location("上海"), _city_location("北京")),
        ],
        trip_type=TripType.MULTI_CITY,
    )
    assert len(multi.segments) == 3
    with pytest.raises(ValidationError, match="衔接"):
        _draft(
            pid,
            segments=[
                _segment(1, _city_location("武汉"), _city_location("南京")),
                _segment(2, _city_location("上海"), _city_location("北京")),
            ],
            trip_type=TripType.MULTI_CITY,
        )


def test_segment_legs_validate_stations_same_station_transfer_and_cross_midnight() -> None:
    with pytest.raises(ValidationError, match="换乘"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "WHN", _local(25, 7), _local(25, 9), position=1),
                _leg("HKN", "AOH", _local(25, 10), _local(25, 12), position=2),
            ],
        )
    with pytest.raises(ValidationError, match="区间时间"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            legs=[
                _leg("HKN", "NKH", _local(25, 7), _local(25, 10), position=1),
                _leg("NKH", "AOH", _local(25, 9), _local(25, 12), position=2),
            ],
        )
    with pytest.raises(ValidationError, match="站点"):
        _segment(
            1,
            _station_location("HKN"),
            _city_location("上海"),
            legs=[_leg("WHN", "AOH", _local(25, 9), _local(25, 13))],
        )
    with pytest.raises(ValidationError, match="日期"):
        _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            departure_date=date(2026, 12, 26),
            legs=[_leg("HKN", "AOH", _local(25, 7), _local(25, 12))],
        )

    cross_midnight = _leg(
        "HKN",
        "AOH",
        _local(25, 22, 30),
        _local(26, 6, 30),
    )
    assert cross_midnight.service_snapshot.arrival_at == to_utc(_local(26, 6, 30))
    cross_segment = _segment(
        1,
        _station_location("HKN"),
        _station_location("AOH"),
        legs=[cross_midnight],
    )
    assert cross_segment.legs[0].service_snapshot.arrival_at > (
        cross_segment.legs[0].service_snapshot.departure_at
    )

    with pytest.raises(ValidationError, match="时区"):
        SegmentConstraints(
            departure_date=date(2026, 12, 25),
            departure_after=datetime(2026, 12, 25, 7, 0),
        )


def test_segments_validate_cross_day_active_stay_and_min_stay() -> None:
    pid = uuid.uuid4()
    outbound = _segment(
        1,
        _city_location("武汉"),
        _city_location("上海"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("HKN", "AOH", _local(25, 7, 38), _local(25, 13, 2))],
    )
    stay_return = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 27),
        legs=[_leg("AOH", "HKN", _local(27, 14, 30), _local(27, 20))],
    )
    round_trip = _draft(pid, segments=[outbound, stay_return], trip_type=TripType.ROUND_TRIP)
    assert round_trip.segments[1].constraints.departure_date == date(2026, 12, 27)

    too_early = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 12, 0), _local(25, 18))],
    )
    with pytest.raises(ValidationError, match="时间顺序"):
        _draft(pid, segments=[outbound, too_early], trip_type=TripType.ROUND_TRIP)

    short_stay_outbound = _segment(
        1,
        _city_location("武汉"),
        _city_location("上海"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("HKN", "AOH", _local(25, 7, 38), _local(25, 13, 2))],
        min_stay_minutes=120,
    )
    too_short = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 14, 30), _local(25, 20))],
    )
    with pytest.raises(ValidationError, match="停留"):
        _draft(
            pid,
            segments=[short_stay_outbound, too_short],
            trip_type=TripType.ROUND_TRIP,
        )
    exact_stay = _segment(
        2,
        _city_location("上海"),
        _city_location("武汉"),
        departure_date=date(2026, 12, 25),
        legs=[_leg("AOH", "HKN", _local(25, 15, 2), _local(25, 20))],
    )
    accepted = _draft(
        pid,
        segments=[short_stay_outbound, exact_stay],
        trip_type=TripType.ROUND_TRIP,
    )
    assert len(accepted.segments) == 2


def test_budgets_validate_scope_mode_and_segment_position() -> None:
    pid = uuid.uuid4()
    segment = _segment(1, _city_location("武汉"), _city_location("上海"))
    hard = BudgetSpec(amount_fen=74200, scope=BudgetScope.TRIP_TOTAL, mode=BudgetMode.HARD)
    preferred = BudgetSpec(
        amount_fen=50000,
        scope=BudgetScope.TRIP_PER_PERSON,
        mode=BudgetMode.PREFERRED,
    )
    draft = _draft(
        pid,
        segments=[segment],
        hard_budget=hard,
        preferred_budget=preferred,
    )
    assert draft.hard_budget == hard
    assert draft.preferred_budget == preferred
    with pytest.raises(ValidationError, match="HARD"):
        _draft(
            pid,
            segments=[segment],
            hard_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.TRIP_TOTAL,
                mode=BudgetMode.PREFERRED,
            ),
        )
    with pytest.raises(ValidationError, match="PREFERRED"):
        _draft(
            pid,
            segments=[segment],
            preferred_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.TRIP_TOTAL,
                mode=BudgetMode.HARD,
            ),
        )
    for scope in (
        BudgetScope.TRIP_TOTAL,
        BudgetScope.TRIP_PER_PERSON,
        BudgetScope.SEGMENT_TOTAL,
        BudgetScope.SEGMENT_PER_PERSON,
    ):
        budget = BudgetSpec(amount_fen=100, scope=scope)
        assert budget.scope is scope
    segment_budget = BudgetSpec(
        amount_fen=100,
        scope=BudgetScope.SEGMENT_TOTAL,
        segment_position=1,
    )
    assert _draft(pid, segments=[segment], hard_budget=segment_budget).hard_budget is not None
    with pytest.raises(ValidationError, match="单段"):
        BudgetSpec(amount_fen=100, scope=BudgetScope.TRIP_TOTAL, segment_position=1)
    with pytest.raises(ValidationError, match="行程段"):
        _draft(
            pid,
            segments=[segment],
            hard_budget=BudgetSpec(
                amount_fen=100,
                scope=BudgetScope.SEGMENT_PER_PERSON,
                segment_position=2,
            ),
        )
    with pytest.raises(ValidationError):
        PlanConstraints(unknown=True)


def test_trip_create_read_save_revision_conflict_and_persistence_mapping(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        first, second = passenger_ids[0], passenger_ids[1]
        outbound = _segment(
            1,
            _station_location("HKN"),
            _station_location("AOH"),
            departure_date=date(2026, 12, 25),
            legs=[
                _leg(
                    "HKN",
                    "AOH",
                    _local(25, 7, 38),
                    _local(25, 13, 2),
                    seat_type=SeatType.SECOND_CLASS,
                    price_fen=37100,
                    remaining=2,
                )
            ],
        )
        inbound = _segment(
            2,
            _station_location("AOH"),
            _station_location("HKN"),
            departure_date=date(2026, 12, 27),
            legs=[_leg("AOH", "HKN", _local(27, 14, 30), _local(27, 20))],
        )
        hard = BudgetSpec(amount_fen=90000, scope=BudgetScope.TRIP_TOTAL, mode=BudgetMode.HARD)
        preferred = BudgetSpec(
            amount_fen=70000,
            scope=BudgetScope.TRIP_PER_PERSON,
            mode=BudgetMode.PREFERRED,
        )
        draft = _draft(
            first,
            second,
            segments=[outbound, inbound],
            trip_type=TripType.ROUND_TRIP,
            status=TripStatus.SAVED,
            hard_budget=hard,
            preferred_budget=preferred,
            constraints=PlanConstraints(direct_only=True),
        )
        with database.session() as session:
            created = create_trip(session, draft, now=NOW)
            trip_id = created.id

        assert created.revision == 1
        assert created.title == "武汉到上海"
        assert created.trip_type is TripType.ROUND_TRIP
        assert created.status is TripStatus.SAVED
        assert created.hard_budget == hard
        assert created.preferred_budget == preferred
        assert created.constraints.direct_only is True
        assert [item.position for item in created.passengers] == [1, 2]
        assert [segment.position for segment in created.segments] == [1, 2]
        assert created.segments[0].legs[0].price_fen == 37100
        assert created.segments[0].legs[0].seat_type is SeatType.SECOND_CLASS
        assert created.segments[0].legs[0].service_snapshot.queried_at == NOW
        assert created.created_at == NOW and created.updated_at == NOW
        assert created.segments[0].id is not None
        assert created.segments[0].legs[0].id is not None

        with database.session() as session:
            loaded = get_trip(session, trip_id)
        assert loaded == created

        later = NOW + timedelta(minutes=5)
        changed_segment = _segment(
            1,
            _city_location("武汉"),
            _city_location("上海"),
            departure_date=date(2026, 12, 25),
            legs=[_leg("HKN", "AOH", _local(25, 7, 38), _local(25, 13, 2), price_fen=37000)],
        )
        updated_draft = _draft(
            second,
            segments=[changed_segment],
            status=TripStatus.SAVED,
            hard_budget=BudgetSpec(
                amount_fen=80000, scope=BudgetScope.TRIP_PER_PERSON
            ),
        )
        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as conflict:
                save_trip(
                    session,
                    trip_id,
                    updated_draft,
                    expected_revision=99,
                    now=later,
                )
            assert conflict.value.current_revision == 1

        with database.session() as session:
            saved = save_trip(
                session,
                trip_id,
                updated_draft,
                expected_revision=1,
                now=later,
            )
        assert saved.revision == 2
        assert saved.created_at == NOW
        assert saved.updated_at == later
        assert saved.preferred_budget is None
        assert [item.id for item in saved.passengers] == [second]
        assert len(saved.segments) == 1
        assert saved.segments[0].position == 1
        assert saved.segments[0].legs[0].price_fen == 37000

        with database.session() as session:
            segment_count = len(list(session.scalars(select(TripSegment))))
            leg_count = len(list(session.scalars(select(TripLeg))))
            link_count = len(list(session.scalars(select(TripPassenger))))
            trip_row = session.execute(
                text(
                    "SELECT budget_amount_fen, budget_scope, revision, constraints, preferences "
                    "FROM trips WHERE id = :id"
                ),
                {"id": trip_id.hex},
            ).one()
        assert (segment_count, leg_count, link_count) == (1, 1, 1)
        assert trip_row.budget_amount_fen == 80000
        assert trip_row.budget_scope == "TRIP_PER_PERSON"
        assert trip_row.revision == 2
        assert "\"direct_only\"" in trip_row.constraints or trip_row.constraints == "{}"
        assert trip_row.preferences == "{}"

        with database.session() as session:
            with pytest.raises(TripNotFound):
                get_trip(session, uuid.uuid4())
        with database.session() as session:
            with pytest.raises(TripRevisionConflict):
                save_trip(
                    session,
                    trip_id,
                    updated_draft,
                    expected_revision=1,
                    now=later,
                )
        with database.session() as session:
            with pytest.raises(TripNotFound):
                save_trip(
                    session,
                    uuid.uuid4(),
                    updated_draft,
                    expected_revision=1,
                    now=later,
                )
    finally:
        database.dispose()


def test_trip_service_rejects_unknown_passenger_and_corrupted_json(settings: Settings) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            with pytest.raises(TripValidationError, match="乘车人"):
                create_trip(session, _draft(uuid.uuid4()), now=NOW)

        with database.session() as session:
            created = create_trip(
                session,
                _draft(
                    passenger_ids[0],
                    preferred_budget=BudgetSpec(
                        amount_fen=50000,
                        scope=BudgetScope.TRIP_TOTAL,
                        mode=BudgetMode.PREFERRED,
                    ),
                ),
                now=NOW,
            )
        with database.engine.begin() as connection:
            connection.execute(
                text("UPDATE trips SET preferences = :value WHERE id = :id"),
                {"value": '{"preferred_budget": {"amount_fen": 1}}', "id": created.id.hex},
            )
        with database.session() as session:
            with pytest.raises(TripValidationError, match="校验"):
                get_trip(session, created.id)
    finally:
        database.dispose()
