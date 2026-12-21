"""W08 审查修复回归：REST 来源一致、在线失败保留、在线经停、修改后新候选经停与会话同步。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
from online_railway_support import (
    FAKE_APPKEY,
    FIXED_NOW,
    RecordingTransport,
    line_live_payload,
    make_client,
    make_online_settings,
    seeded_database,
    ticket_live_payload,
)
from run_support import ControlledModel, create_conversation
from sqlalchemy import select
from tools_api_support import app_with_tools
from w08_plan_canvas_support import prepare_database, seeded_passengers

from app.agent.tool_registry import AgentContext, create_tool_registry
from app.agent.tool_schemas import ModifyTripInput
from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state
from app.planning.service import PlanningService
from app.railway.enums import DataSource, LocationKind
from app.railway.schemas import SearchTrainsInput
from app.railway.seed import seed_simulated_railway
from app.railway.service import RailwayQueryService
from app.trips import service as trips_service
from app.trips.enums import TripStatus, TripType
from app.trips.schemas import (
    PassengerRecord,
    PlanConstraints,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripDraft,
    TripPlan,
)


def _online_handler(state: dict[str, Any]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/train/line":
            if state.get("line_fail"):
                raise httpx.ReadTimeout("slow line")
            return httpx.Response(200, json=line_live_payload())
        if state.get("ticket_fail"):
            raise httpx.ReadTimeout("slow ticket")
        return httpx.Response(200, json=ticket_live_payload())

    return handler


def _plan(date_text: date) -> TripPlan:
    created = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
    return TripPlan(
        id=uuid.uuid4(),
        title="武汉至上海",
        trip_type=TripType.ONE_WAY,
        status=TripStatus.DRAFT,
        passengers=[
            PassengerRecord(id=uuid.uuid4(), display_name="测试", position=1)
        ],
        segments=[
            PlanSegment(
                position=1,
                origin=SegmentLocation(kind=LocationKind.CITY, city="武汉"),
                destination=SegmentLocation(kind=LocationKind.CITY, city="上海"),
                constraints=SegmentConstraints(departure_date=date_text),
            )
        ],
        constraints=PlanConstraints(),
        revision=1,
        created_at=created,
        updated_at=created,
    )


def _create_trip(database: Any, registry: Any, day: date, *, online: bool) -> TripPlan:
    with database.session() as session:
        passengers = seeded_passengers(session, 1)
        plan = _plan(day).model_copy(
            update={"passengers": passengers}
        )
        service = PlanningService(
            database, railway=registry.railway, clock=lambda: FIXED_NOW
        )
        result = service.plan_trip(
            plan,
            source=DataSource.ONLINE_JISU if online else DataSource.LOCAL_SIMULATED,
        )
        assert result.feasible, result.coverage_gaps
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
            status=plan.status,
            passenger_ids=[item.id for item in plan.passengers],
            segments=segments,
            hard_budget=plan.hard_budget,
            preferred_budget=plan.preferred_budget,
            constraints=plan.constraints,
        )
        return trips_service.create_trip(session, draft, trip_id=plan.id, now=FIXED_NOW)


def _seed_local(database: Any) -> None:
    with database.session() as session:
        seed_simulated_railway(
            session, start_date=date(2026, 12, 20), end_date=date(2026, 12, 27)
        )
        from app.trips.seed import seed_passengers

        seed_passengers(session)


def _bind_conversation(
    database: Any, conversation_id: str, trip_id: uuid.UUID, *, simulated: bool
) -> None:
    focus: dict[str, Any] = {
        "active_plan": {"trip_id": str(trip_id), "revision": 1},
    }
    if simulated:
        focus["railway_source"] = {
            "mode": "SIMULATED",
            "pending_switch": False,
            "updated_at": "2026-12-20T02:00:00+00:00",
        }
    with database.session() as session:
        update_conversation_state(
            session,
            uuid.UUID(conversation_id),
            focus=focus,
            result_refs=[{"kind": "trip", "id": str(trip_id), "revision": 1}],
        )


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def test_rest_get_and_patch_follow_online_source_and_conversation_simulation(
    settings,
) -> None:
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    state: dict[str, Any] = {}
    transport = RecordingTransport(_online_handler(state))
    client = make_client(transport)

    def factory(database: Any) -> Any:
        return create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=client,
        )

    with app_with_tools(
        online_settings,
        ControlledModel(answers=[["ok"]]),
        registry_factory=factory,
    ) as (database, registry, _app, api):
        trip = _create_trip(database, registry, date(2026, 12, 24), online=True)
        fetched = api.get(f"/api/trips/{trip.id}")
        assert fetched.status_code == 200, fetched.text
        canvas = fetched.json()["canvas"]
        assert canvas["source"] == "ONLINE_JISU"
        assert "ONLINE_JISU" in canvas["coverage_note"]
        assert "时效" in canvas["coverage_note"] and "未知" in canvas["coverage_note"]
        assert "ONLINE_JISU" in canvas["disclaimer"]
        assert "LOCAL_SIMULATED" not in canvas["disclaimer"]
        leg = canvas["segments"][0]["legs"][0]
        assert leg["source"] == "ONLINE_JISU"
        assert leg["stops"] and len(leg["stops"]) > 0
        assert any(req.url.path == "/train/line" for req in transport.requests)

        patched = api.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 1, "changes": {"title": "在线计划"}},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["canvas"]["source"] == "ONLINE_JISU"

        conversation_id = create_conversation(api)
        _bind_conversation(database, conversation_id, trip.id, simulated=True)
        with database.session() as session:
            row = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == uuid.UUID(conversation_id)
                )
            )
            assert row is not None
            row.focus = {
                **dict(row.focus or {}),
                "active_plan": {"trip_id": str(trip.id), "revision": 2},
            }
            row.result_refs = [{"kind": "trip", "id": str(trip.id), "revision": 2}]
        requests_before = len(transport.requests)
        switched = api.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 2,
                "changes": {"dates": ["2026-12-25"]},
            },
        )
        assert switched.status_code == 200, switched.text
        body = switched.json()
        assert body["revision"] == 3
        assert body["canvas"]["source"] == "LOCAL_SIMULATED"
        assert all(
            leg["source"] == "LOCAL_SIMULATED"
            for segment in body["canvas"]["segments"]
            for leg in segment["legs"]
        )
        assert len(transport.requests) == requests_before
        assert _state(api, conversation_id)["focus"]["active_plan"]["revision"] == 3


def test_rest_patch_online_failure_returns_503_and_preserves_original_plan(
    settings,
) -> None:
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    state: dict[str, Any] = {}
    transport = RecordingTransport(_online_handler(state))
    client = make_client(transport)

    def factory(database: Any) -> Any:
        return create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=client,
        )

    with app_with_tools(
        online_settings,
        ControlledModel(answers=[["ok"]]),
        registry_factory=factory,
    ) as (database, registry, _app, api):
        trip = _create_trip(database, registry, date(2026, 12, 24), online=True)
        conversation_id = create_conversation(api)
        _bind_conversation(database, conversation_id, trip.id, simulated=False)
        state["ticket_fail"] = True
        failed = api.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 1,
                "changes": {"dates": ["2026-12-25"]},
            },
        )
        assert failed.status_code == 503, failed.text
        error = failed.json()["error"]
        assert error["code"] == "RAILWAY_TIMEOUT"
        assert error["retryable"] is True
        assert FAKE_APPKEY not in failed.text and "slow ticket" not in failed.text
        with database.session() as session:
            saved = trips_service.get_trip(session, trip.id)
            assert saved.revision == 1
            assert saved.segments[0].constraints.departure_date == date(2026, 12, 24)
            assert saved.segments[0].legs[0].source is DataSource.ONLINE_JISU


def test_rest_patch_syncs_only_bound_conversations_and_honors_explicit_id(
    settings,
) -> None:
    prepare_database(settings)
    transport = RecordingTransport(_online_handler({}))
    with app_with_tools(
        settings, ControlledModel(answers=[["ok"]])
    ) as (database, registry, _app, api):
        _seed_local(database)
        trip = _create_trip(database, registry, date(2026, 12, 25), online=False)
        bound = create_conversation(api, "已绑定")
        other_bound = create_conversation(api, "另一绑定")
        unrelated = create_conversation(api, "无关会话")
        _bind_conversation(database, bound, trip.id, simulated=False)
        _bind_conversation(database, other_bound, trip.id, simulated=False)
        with database.session() as session:
            unrelated_row = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == uuid.UUID(unrelated)
                )
            )
            assert unrelated_row is not None
            unrelated_row.focus = {
                "active_plan": {"trip_id": str(uuid.uuid4()), "revision": 1}
            }
            unrelated_row.result_refs = []
        unrelated_before = _state(api, unrelated)
        other_before = _state(api, other_bound)
        patched = api.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 1,
                "changes": {"title": "只同步显式会话"},
                "conversation_id": bound,
            },
        )
        assert patched.status_code == 200, patched.text
        assert _state(api, bound)["focus"]["active_plan"] == {
            "trip_id": str(trip.id),
            "revision": 2,
        }
        assert _state(api, unrelated) == unrelated_before
        assert _state(api, other_bound) == other_before
        assert len(transport.requests) == 0


def test_online_stops_use_line_endpoint_and_missing_or_failure_stays_null(
    settings,
) -> None:
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    database = seeded_database(online_settings)
    state: dict[str, Any] = {}
    transport = RecordingTransport(_online_handler(state))
    service = RailwayQueryService(
        database, clock=lambda: FIXED_NOW, online_client=make_client(transport)
    )
    try:
        search = service.search_trains(
            SearchTrainsInput(
                origin="武汉",
                destination="上海",
                departure_date="2026-12-24",
                passenger_count=2,
            ),
            source=DataSource.ONLINE_JISU,
        )
        assert search.status.value == "SUCCESS" and search.data is not None
        candidate_id = search.data.items[0].candidate_id
        stops = service.stops_for([candidate_id], source=DataSource.ONLINE_JISU)
        assert stops[candidate_id] and len(stops[candidate_id] or []) > 0
        assert any(req.url.path == "/train/line" for req in transport.requests)
        line_calls = len([
            req for req in transport.requests if req.url.path == "/train/line"
        ])
        missing_id = uuid.uuid4()
        missing = service.stops_for([missing_id], source=DataSource.ONLINE_JISU)
        assert missing == {missing_id: None}
        assert len([
            req for req in transport.requests if req.url.path == "/train/line"
        ]) == line_calls
        state["line_fail"] = True
        failed = service.stops_for([candidate_id], source=DataSource.ONLINE_JISU)
        assert failed == {candidate_id: None}
    finally:
        database.dispose()


def test_modify_handler_fetches_stops_for_new_candidate_ids(settings) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        _seed_local(database)
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        railway = registry.railway
        assert railway is not None
        trip = _create_trip(database, registry, date(2026, 12, 25), online=False)
        old_ids = {
            leg.service_snapshot.candidate_id
            for segment in trip.segments
            for leg in segment.legs
        }
        calls: list[tuple[set[uuid.UUID], Any]] = []

        def recording_stops(ids: Any, *, source: Any = None, **_kwargs: Any) -> dict[Any, Any]:
            ids_set = set(ids)
            calls.append((ids_set, source))
            from app.railway.schemas import TrainStop

            return {
                candidate_id: [
                    TrainStop(
                        sequence=1,
                        station_name=f"经停-{candidate_id}",
                        station_code=None,
                        day_offset=0,
                    )
                ]
                for candidate_id in ids_set
            }

        railway.stops_for = recording_stops  # type: ignore[method-assign]
        spec = registry.spec("modify_trip")
        assert spec is not None and spec.handler is not None
        context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({trip.id}),
            trip_revisions={trip.id: 1},
        )
        result = spec.handler(
            ModifyTripInput(
                trip_id=trip.id,
                revision=1,
                changes={"dates": ["2026-12-26"]},
            ),
            context,
        )
        assert result.status.value == "SUCCESS", result
        data = result.data
        assert data is not None and data.plan is not None and data.canvas is not None
        new_ids = {
            leg.service_snapshot.candidate_id
            for segment in data.plan.segments
            for leg in segment.legs
        }
        assert new_ids and new_ids != old_ids
        called_ids = set().union(*(ids for ids, _source in calls))
        assert new_ids <= called_ids
        assert not (calls and called_ids == old_ids)
        canvas_leg = data.canvas.segments[0].legs[0]
        assert canvas_leg.stops is not None
        assert canvas_leg.stops[0].station_name == f"经停-{canvas_leg.candidate_id}"
    finally:
        database.dispose()
