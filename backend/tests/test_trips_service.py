from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text
from trips_test_support import (
    NOW,
    _city_location,
    _draft,
    _leg,
    _local,
    _seed_passenger_ids,
    _segment,
    _station_location,
)

from app.core.config import Settings
from app.railway.enums import SeatType
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.models import TripLeg, TripPassenger, TripSegment
from app.trips.schemas import BudgetSpec, PlanConstraints
from app.trips.service import create_trip, get_trip, save_trip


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
