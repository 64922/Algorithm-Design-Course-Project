from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from planning_support import city_location, make_passengers, make_plan, make_segment
from sqlalchemy import select

from app.agent.tool_registry import AgentContext, create_tool_registry
from app.agent.tool_schemas import (
    CheckAvailabilityInput,
    GetTrainDetailsInput,
    GetTripInput,
    PlanTripInput,
    ResolveStationInput,
    SearchTrainsInput,
)
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import ToolStatus
from app.railway.seed import seed_simulated_railway
from app.trips import service as trips_service
from app.trips.models import Passenger
from app.trips.seed import seed_passengers

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _context() -> AgentContext:
    return AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4())


def test_delivered_handlers_return_real_domain_results_without_faking(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 27),
            )
            seed_passengers(session)
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        context = _context()

        resolve_spec = registry.spec("resolve_station")
        assert resolve_spec is not None and resolve_spec.handler is not None
        resolved = resolve_spec.handler(ResolveStationInput(name="武汉"), context)
        assert resolved.status is ToolStatus.SUCCESS
        assert resolved.data.match.kind.value == "CITY"

        search_spec = registry.spec("search_trains")
        assert search_spec is not None and search_spec.handler is not None
        searched = search_spec.handler(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-25",
                passenger_count=2,
            ),
            context,
        )
        assert searched.status is ToolStatus.SUCCESS
        train = searched.data.items[0]
        assert train.train_number == "G2368"

        details_spec = registry.spec("get_train_details")
        assert details_spec is not None and details_spec.handler is not None
        details = details_spec.handler(
            GetTrainDetailsInput(candidate_id=train.candidate_id), context
        )
        assert details.status is ToolStatus.SUCCESS
        assert details.data.train.train_number == "G2368"

        availability_spec = registry.spec("check_availability")
        assert availability_spec is not None and availability_spec.handler is not None
        availability = availability_spec.handler(
            CheckAvailabilityInput(
                candidate_id=train.candidate_id,
                seat_type="SECOND_CLASS",
                passenger_count=2,
            ),
            context,
        )
        assert availability.status is ToolStatus.SUCCESS
        assert availability.data.price_fen == 37100
        assert availability.data.remaining == 2

        plan_spec = registry.spec("plan_trip")
        assert plan_spec is not None and plan_spec.handler is not None
        plan = make_plan(
            [
                make_segment(
                    1,
                    city_location("武汉"),
                    city_location("上海"),
                    date(2026, 12, 25),
                )
            ],
            passengers=make_passengers(2),
        )
        planned = plan_spec.handler(PlanTripInput(plan=plan), context)
        assert planned.status is ToolStatus.SUCCESS
        planning_data = planned.data
        assert isinstance(planning_data.result_set_id, uuid.UUID)
        assert planning_data.planning_result.feasible

        with database.session() as session:
            passenger_ids = list(
                session.scalars(
                    select(Passenger.id).order_by(Passenger.position).limit(1)
                )
            )
            from trips_test_support import _draft

            saved = trips_service.create_trip(
                session, _draft(passenger_ids[0])
            )
        get_trip_spec = registry.spec("get_trip")
        assert get_trip_spec is not None and get_trip_spec.handler is not None
        loaded = get_trip_spec.handler(GetTripInput(trip_id=saved.id), context)
        assert loaded.status is ToolStatus.SUCCESS
        assert loaded.data.id == saved.id

        missing = get_trip_spec.handler(GetTripInput(trip_id=uuid.uuid4()), context)
        assert missing.status is ToolStatus.NO_RESULT
        assert missing.data is None
        assert missing.error is None
    finally:
        database.dispose()
