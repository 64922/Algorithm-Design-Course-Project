from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from w08_plan_canvas_support import FIXED_NOW, prepare_database, seeded_passengers

from app.agent.tool_registry import AgentContext, create_tool_registry
from app.agent.tool_schemas import ModifyTripInput, PlanTripInput
from app.core.time import to_utc
from app.planning.service import PlanningService
from app.railway.seed import seed_simulated_railway
from app.trips import service as trips_service
from app.trips.enums import BudgetScope, TripStatus, TripType
from app.trips.models import Trip
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    PlanConstraints,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripDraft,
    TripPlan,
)


def _real_plan(passengers: list[PassengerRecord], budget_fen: int | None = 200000) -> TripPlan:
    from app.railway.enums import LocationKind

    created = to_utc(FIXED_NOW)
    return TripPlan(
        id=uuid.uuid4(),
        title="武汉往返上海",
        trip_type=TripType.ROUND_TRIP,
        status=TripStatus.DRAFT,
        passengers=passengers,
        hard_budget=(
            BudgetSpec(
                amount_fen=budget_fen, scope=BudgetScope.TRIP_TOTAL
            )
            if budget_fen is not None
            else None
        ),
        constraints=PlanConstraints(),
        segments=[
            PlanSegment(
                position=1,
                origin=SegmentLocation(kind=LocationKind.CITY, city="武汉"),
                destination=SegmentLocation(kind=LocationKind.CITY, city="上海"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 25)),
            ),
            PlanSegment(
                position=2,
                origin=SegmentLocation(kind=LocationKind.CITY, city="上海"),
                destination=SegmentLocation(kind=LocationKind.CITY, city="武汉"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 26)),
            ),
        ],
        revision=1,
        created_at=created,
        updated_at=created,
    )


def _create_real_trip(database, *, passenger_count: int = 3, budget_fen: int = 200000):
    service = PlanningService(database, clock=lambda: FIXED_NOW)
    with database.session() as session:
        passengers = seeded_passengers(session, passenger_count)
        plan = _real_plan(passengers, budget_fen)
        selection = service.plan_trip(plan.model_copy(update={"hard_budget": None}))
        assert selection.feasible
        evaluation = selection.recommendation.recommended[0].evaluation
        legs = {
            segment.segment_position: segment.legs
            for segment in evaluation.option.segments
        }
        segments = [
            segment.model_copy(update={"legs": legs.get(segment.position, [])})
            for segment in plan.segments
        ]
        draft = TripDraft(
            title=plan.title,
            trip_type=plan.trip_type,
            status=plan.status,
            passenger_ids=[item.id for item in passengers],
            segments=segments,
            hard_budget=plan.hard_budget,
            preferred_budget=plan.preferred_budget,
            constraints=plan.constraints,
        )
        return trips_service.create_trip(
            session, draft, trip_id=plan.id, now=FIXED_NOW
        )


def test_trip_get_and_patch_rest_contract_conflict_and_validation(
    api_app, client, settings
) -> None:
    database = api_app.state.database
    with database.session() as session:
        seed_simulated_railway(
            session, start_date=date(2026, 12, 25), end_date=date(2026, 12, 27)
        )
    created = _create_real_trip(database)

    fetched = client.get(f"/api/trips/{created.id}")
    assert fetched.status_code == 200, fetched.text
    body = fetched.json()
    assert body["revision"] == 1
    assert body["plan"]["id"] == str(created.id)
    canvas = body["canvas"]
    assert canvas["plan_id"] == str(created.id)
    assert canvas["revision"] == 1
    assert canvas["source"] == "LOCAL_SIMULATED"
    assert canvas["total_price_fen"] == 222600
    assert canvas["per_passenger_fen"] == 74200
    assert canvas["budget_difference_fen"] == -22600
    assert any(item["code"] == "HARD_BUDGET_EXCEEDED" for item in canvas["conflicts"])
    assert any("226.00" in item["message"] for item in canvas["conflicts"])
    assert len(canvas["segments"]) == 2
    leg = canvas["segments"][0]["legs"][0]
    assert leg["source"] == "LOCAL_SIMULATED"
    assert "queried_at" in leg and "stops" in leg
    assert client.get(f"/api/trips/{uuid.uuid4()}").status_code == 404
    assert client.get("/api/trips/not-a-uuid").status_code == 422

    patched = client.patch(
        f"/api/trips/{created.id}",
        json={
            "expected_revision": 1,
            "changes": {
                "title": "周末三人行",
                "budget": {"amount_fen": 200000, "scope": "TRIP_TOTAL"},
            },
        },
    )
    assert patched.status_code == 200, patched.text
    payload = patched.json()
    assert payload["revision"] == 2
    assert payload["plan"]["revision"] == 2
    assert payload["plan"]["title"] == "周末三人行"
    assert payload["affected_segments"] == []
    assert payload["changes"]["title"] == "周末三人行"
    assert payload["planning"]["feasible"]
    assert payload["canvas"]["revision"] == 2
    assert payload["canvas"]["budget_difference_fen"] == -22600

    stale = client.patch(
        f"/api/trips/{created.id}",
        json={"expected_revision": 1, "changes": {"title": "旧版本覆盖"}},
    )
    assert stale.status_code == 409, stale.text
    error = stale.json()["error"]
    assert error["code"] == "REVISION_CONFLICT"
    assert error["latest_trip_id"] == str(created.id)
    assert error["latest_revision"] == 2
    assert "2" in error["message"]
    assert error["retryable"] is True
    assert error["request_id"]
    with database.session() as session:
        assert trips_service.get_trip(session, created.id).title == "周末三人行"

    flattened = client.patch(
        f"/api/trips/{created.id}",
        json={
            "revision": 2,
            "title": "两人一等座",
            "passenger_count": 2,
            "seat_type": "FIRST_CLASS",
        },
    )
    assert flattened.status_code == 200, flattened.text
    flat_body = flattened.json()
    assert flat_body["revision"] == 3
    assert len(flat_body["plan"]["passengers"]) == 2
    assert flat_body["affected_segments"] == [1, 2]
    assert flat_body["changes"]["passenger_count"] == 2
    assert flat_body["changes"]["seat_type"] == "FIRST_CLASS"
    assert flat_body["canvas"]["total_price_fen"] != 222600
    assert all(
        leg["seat_type"] == "FIRST_CLASS"
        for segment in flat_body["canvas"]["segments"]
        for leg in segment["legs"]
    )

    for bad in (
        {"expected_revision": 3, "bogus": 1},
        {"expected_revision": 3, "changes": {"unknown_change": 1}},
        {"expected_revision": 3, "changes": {"title": "   "}},
        {"expected_revision": 3},
        {"expected_revision": 3, "changes": {"budget": None}, "title": "重叠"},
        {"expected_revision": 3, "revision": 4, "title": "不一致"},
        {"changes": {"title": "缺少版本"}},
        {"title": "缺少版本"},
        {"expected_revision": None, "title": "空版本"},
    ):
        response = client.patch(f"/api/trips/{created.id}", json=bad)
        assert response.status_code == 422, (bad, response.text)

    infeasible = client.patch(
        f"/api/trips/{created.id}",
        json={
            "expected_revision": 3,
            "changes": {"dates": ["2026-12-29", "2026-12-29"]},
        },
    )
    assert infeasible.status_code == 409, infeasible.text
    assert infeasible.json()["error"]["code"] == "PLAN_CONFLICT"
    with database.session() as session:
        saved = trips_service.get_trip(session, created.id)
        assert saved.revision == 3
        assert saved.title == "两人一等座"
        assert all(segment.legs for segment in saved.segments)
    assert (
        client.patch(
            f"/api/trips/{uuid.uuid4()}",
            json={"expected_revision": 1, "title": "x"},
        ).status_code
        == 404
    )
    assert str(settings.database_url).startswith("sqlite:///")


def test_plan_trip_and_modify_trip_handlers_persist_and_report_conflicts(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        registry = create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)
        plan_spec = registry.spec("plan_trip")
        modify_spec = registry.spec("modify_trip")
        assert plan_spec is not None and plan_spec.available and plan_spec.handler
        assert modify_spec is not None and modify_spec.available and modify_spec.handler
        with database.session() as session:
            passengers = seeded_passengers(session, 3)
        draft_id = uuid.uuid4()
        plan = _real_plan(passengers, 200000).model_copy(update={"id": draft_id})
        context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({draft_id}),
            trip_revisions={draft_id: 1},
            draft_trip_id=draft_id,
        )
        planned = plan_spec.handler(PlanTripInput(plan=plan), context)
        assert planned.status.value == "SUCCESS"
        assert planned.data.plan is not None
        assert planned.data.canvas is not None
        assert planned.data.plan.id == draft_id
        assert planned.data.plan.revision == 1
        assert planned.data.canvas.total_price_fen == 222600
        assert planned.data.canvas.budget_difference_fen == -22600
        assert all(segment.legs for segment in planned.data.plan.segments)
        with database.session() as session:
            saved = trips_service.get_trip(session, draft_id)
            assert saved.revision == 1 and saved.status is TripStatus.DRAFT
            assert session.scalar(select(func.count()).select_from(Trip)) == 1
            passengers_from_db = seeded_passengers(session, 3)
        assert [item.id for item in saved.passengers] == [item.id for item in passengers_from_db]

        modify_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({draft_id}),
            trip_revisions={draft_id: 1},
        )
        modified = modify_spec.handler(
            ModifyTripInput(
                trip_id=draft_id, revision=1, changes={"passenger_count": 2}
            ),
            modify_context,
        )
        assert modified.status.value == "SUCCESS"
        data = modified.data
        assert data.revision == 2
        assert data.plan is not None and data.plan.revision == 2
        assert data.canvas is not None and data.canvas.revision == 2
        assert data.canvas.total_price_fen == 148400
        assert data.canvas.budget_difference_fen == 51600
        assert data.affected_segments == [1, 2]
        assert data.result_set_id is not None
        assert len(data.plan.passengers) == 2

        stale_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({draft_id}),
            trip_revisions={draft_id: 1},
        )
        stale = modify_spec.handler(
            ModifyTripInput(
                trip_id=draft_id, revision=1, changes={"title": "过期覆盖"}
            ),
            stale_context,
        )
        assert stale.status.value == "CONFLICT"
        assert stale.error is not None and stale.error.code == "REVISION_CONFLICT"
        assert "2" in stale.error.message
        assert stale.data is None

        mismatch_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({draft_id}),
            trip_revisions={draft_id: 9},
        )
        mismatch = modify_spec.handler(
            ModifyTripInput(trip_id=draft_id, revision=1, changes={"title": "x"}),
            mismatch_context,
        )
        assert mismatch.status.value == "CONFLICT"
        assert mismatch.error is not None and mismatch.error.code == "REVISION_CONFLICT"
        assert "2" in mismatch.error.message

        unauthorized = modify_spec.handler(
            ModifyTripInput(trip_id=draft_id, revision=2, changes={"title": "x"}),
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        assert unauthorized.status.value == "CONFLICT"
        assert unauthorized.error is not None
        assert unauthorized.error.code == "UNAUTHORIZED_OBJECT"

        feasible_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({draft_id}),
            trip_revisions={draft_id: 2},
        )
        infeasible = modify_spec.handler(
            ModifyTripInput(
                trip_id=draft_id,
                revision=2,
                changes={"dates": ["2026-12-29", "2026-12-29"]},
            ),
            feasible_context,
        )
        assert infeasible.status.value == "CONFLICT"
        assert infeasible.error is not None and infeasible.error.code == "PLAN_CONFLICT"
        unknown_city = modify_spec.handler(
            ModifyTripInput(
                trip_id=draft_id,
                revision=2,
                changes={"stay_extension": {"city": "火星", "extra_days": 1}},
            ),
            feasible_context,
        )
        assert unknown_city.status.value == "CONFLICT"
        assert unknown_city.error is not None
        assert unknown_city.error.code == "PLAN_CONFLICT"
        with database.session() as session:
            unchanged = trips_service.get_trip(session, draft_id)
            assert unchanged.revision == 2
            assert unchanged.title == "武汉往返上海"

        random_id = uuid.uuid4()
        random_passengers = [
            PassengerRecord(
                id=uuid.uuid4(), display_name=f"测试{index}", position=index
            )
            for index in range(1, 3)
        ]
        random_plan = _real_plan(random_passengers, None).model_copy(
            update={"id": random_id}
        )
        random_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({random_id}),
            trip_revisions={random_id: 1},
            draft_trip_id=random_id,
        )
        ephemeral = plan_spec.handler(PlanTripInput(plan=random_plan), random_context)
        assert ephemeral.status.value == "SUCCESS"
        assert ephemeral.data.canvas is not None
        with database.session() as session:
            assert session.scalar(select(func.count()).select_from(Trip)) == 1
            assert session.get(Trip, random_id) is None
    finally:
        database.dispose()
