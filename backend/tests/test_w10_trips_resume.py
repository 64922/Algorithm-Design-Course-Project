from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from run_support import (
    ControlledModel,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import func, select
from tools_api_support import FIXED_NOW, app_with_tools
from w08_plan_canvas_support import seeded_passengers

from app.core.config import Settings
from app.planning.service import PlanningService
from app.trips import service as trips_service
from app.trips.enums import BudgetScope, TripStatus, TripType
from app.trips.models import TripLeg, TripPassenger, TripSegment
from app.trips.schemas import (
    BudgetSpec,
    PlanConstraints,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripDraft,
    TripPlan,
)


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _real_plan(passengers: list[Any], *, title: str, budget_fen: int = 200000) -> TripPlan:
    created = FIXED_NOW
    return TripPlan(
        id=uuid.uuid4(),
        title=title,
        trip_type=TripType.ROUND_TRIP,
        status=TripStatus.SAVED,
        passengers=passengers,
        hard_budget=BudgetSpec(amount_fen=budget_fen, scope=BudgetScope.TRIP_TOTAL),
        constraints=PlanConstraints(),
        segments=[
            PlanSegment(
                position=1,
                origin=SegmentLocation(kind="CITY", city="武汉"),
                destination=SegmentLocation(kind="CITY", city="上海"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 25)),
            ),
            PlanSegment(
                position=2,
                origin=SegmentLocation(kind="CITY", city="上海"),
                destination=SegmentLocation(kind="CITY", city="武汉"),
                constraints=SegmentConstraints(departure_date=date(2026, 12, 26)),
            ),
        ],
        revision=1,
        created_at=created,
        updated_at=created,
    )


def _create_real_saved_trip(database: Any) -> TripPlan:
    with database.session() as session:
        passengers = seeded_passengers(session, 3)
    service = PlanningService(database, clock=lambda: FIXED_NOW)
    with database.session() as session:
        plan = _real_plan(passengers, title="真实往返")
        result = service.plan_trip(plan.model_copy(update={"hard_budget": None}))
        assert result.feasible
        evaluation = result.recommendation.recommended[0].evaluation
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
            status=TripStatus.SAVED,
            passenger_ids=[item.id for item in plan.passengers],
            segments=segments,
            hard_budget=plan.hard_budget,
            constraints=plan.constraints,
        )
        return trips_service.create_trip(session, draft, trip_id=plan.id, now=FIXED_NOW)


def test_resumed_conversation_followup_modify_resets_saved_plan_to_draft_then_save(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已改成两个人"]])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        trip = _create_real_saved_trip(database)
        assert trip.status is TripStatus.SAVED and trip.revision == 1
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        posted = post_message(
            client,
            conversation_id,
            "改成两个人",
            client_message_id="w10-followup-1",
        )
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, posted["run_id"])
        assert any(
            event["type"] == "task.completed"
            and event["payload"].get("tool") == "modify_trip"
            for event in events
        )
        assert len([e for e in events if e["type"] == "canvas.updated"]) == 1
        updated = client.get(f"/api/trips/{trip.id}").json()
        assert updated["revision"] == 2
        assert updated["plan"]["status"] == "DRAFT"
        assert len(updated["plan"]["passengers"]) == 2
        state = _state(client, conversation_id)
        assert state["focus"]["active_plan"] == {
            "trip_id": str(trip.id),
            "revision": 2,
        }
        assert state["focus"]["last_canvas"]["status"] == "DRAFT"

        saved = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 2, "status": "SAVED"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["plan"]["status"] == "SAVED"
        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"]["revision"] == 3
        assert state2["focus"]["last_canvas"]["status"] == "SAVED"
        renamed = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 3, "title": "改名保留保存态"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["plan"]["status"] == "SAVED"
        assert (
            client.get(f"/api/trips/{trip.id}").json()["plan"]["status"] == "SAVED"
        )
        with database.session() as session:
            assert session.scalar(select(func.count()).select_from(TripSegment)) == 2
            assert session.scalar(select(func.count()).select_from(TripLeg)) == 2
            assert session.scalar(select(func.count()).select_from(TripPassenger)) == 2
