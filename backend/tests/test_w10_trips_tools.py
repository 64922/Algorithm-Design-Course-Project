from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from run_support import (
    ControlledModel,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import func, select
from tools_api_support import app_with_tools
from trips_test_support import _draft, _leg, _local, _segment, _station_location

from app.agent.execution_store import list_tool_executions
from app.agent.tool_registry import AgentContext, ToolMode, create_tool_registry
from app.agent.tool_schemas import (
    CopyTripInput,
    DeleteTripInput,
    ListTripsInput,
    RenameTripInput,
    SaveTripInput,
)
from app.conversation import service as conversation_service
from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.tool_contract import ToolStatus
from app.trips import service as trips_service
from app.trips.enums import TripStatus
from app.trips.models import Passenger, Trip, TripPassenger
from app.trips.seed import seed_passengers

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
SESSION_TIME = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _draft_for(
    passenger_ids: list[uuid.UUID],
    *,
    title: str = "工具计划",
    departure: date = date(2026, 12, 25),
    status: TripStatus = TripStatus.DRAFT,
):
    segment = _segment(
        1,
        _station_location("HKN"),
        _station_location("AOH"),
        departure_date=departure,
        legs=[
            _leg(
                "HKN",
                "AOH",
                _local(departure.day, 8, month=departure.month),
                _local(departure.day, 12, month=departure.month),
                price_fen=10000,
            )
        ],
    )
    return _draft(*passenger_ids, title=title, status=status, segments=[segment])


def _create_trip(
    database: Database,
    passenger_ids: list[uuid.UUID],
    *,
    title: str = "工具计划",
    status: TripStatus = TripStatus.DRAFT,
) -> Any:
    with database.session() as session:
        return trips_service.create_trip(
            session,
            _draft_for(passenger_ids, title=title, status=status),
            now=FIXED_NOW,
        )


def _context(
    trip_id: uuid.UUID,
    revision: int,
    *,
    allowed: bool = True,
    conversation_id: uuid.UUID | None = None,
    **extra: Any,
) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=conversation_id or uuid.uuid4(),
        allowed_trip_ids=frozenset({trip_id}) if allowed else frozenset(),
        trip_revisions={trip_id: revision} if allowed else {},
        **extra,
    )


def test_management_handlers_crud_conflicts_validation_scope_and_cancel(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_passengers(session)
        with database.session() as session:
            passenger_ids = list(
                session.scalars(select(Passenger.id).order_by(Passenger.position))
            )
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        assert len(registry.names()) == 22
        for name in (
            "list_trips",
            "get_trip",
            "save_trip",
            "rename_trip",
            "copy_trip",
            "delete_trip",
        ):
            spec = registry.spec(name)
            assert spec is not None and spec.available and spec.handler is not None
        assert registry.spec("save_trip").mode is ToolMode.WRITE
        assert registry.spec("rename_trip").mode is ToolMode.WRITE
        assert registry.spec("copy_trip").mode is ToolMode.WRITE
        assert registry.spec("delete_trip").mode is ToolMode.WRITE

        empty_list = registry.spec("list_trips").handler(
            ListTripsInput(), _context(uuid.uuid4(), 1)
        )
        assert empty_list.status is ToolStatus.NO_RESULT
        assert empty_list.data is not None and empty_list.data.items == []
        invalid_list = registry.spec("list_trips").handler({"bogus": 1}, _context(uuid.uuid4(), 1))
        assert invalid_list.status is ToolStatus.FAILED
        assert invalid_list.error.code == "INVALID_PARAMS"

        draft = _create_trip(database, passenger_ids[:2], title="草稿计划")
        listed = registry.spec("list_trips").handler(
            ListTripsInput(query="上海"), _context(draft.id, 1)
        )
        assert listed.status is ToolStatus.SUCCESS
        assert len(listed.data.items) == 1
        summary = listed.data.items[0]
        assert summary.id == draft.id and summary.title == "草稿计划"
        assert summary.status == "DRAFT" and summary.revision == 1
        assert summary.updated_at == FIXED_NOW
        no_match = registry.spec("list_trips").handler(
            ListTripsInput(query="不存在"), _context(draft.id, 1)
        )
        assert no_match.status is ToolStatus.NO_RESULT and no_match.data.items == []

        save = registry.spec("save_trip").handler
        saved = save(
            SaveTripInput(trip_id=draft.id, revision=1, title=" 保存后 "),
            _context(draft.id, 1),
        )
        assert saved.status is ToolStatus.SUCCESS
        assert saved.data.trip_id == draft.id and saved.data.revision == 2
        with database.session() as session:
            stored = trips_service.get_trip(session, draft.id)
        assert stored.status is TripStatus.SAVED and stored.title == "保存后"
        assert stored.revision == 2

        stale = save(SaveTripInput(trip_id=draft.id, revision=1), _context(draft.id, 1))
        assert stale.status is ToolStatus.CONFLICT
        assert stale.error.code == "REVISION_CONFLICT"
        assert "2" in stale.error.message and stale.error.retryable is True
        mismatch = save(
            SaveTripInput(trip_id=draft.id, revision=1), _context(draft.id, 9)
        )
        assert mismatch.status is ToolStatus.CONFLICT
        assert "2" in mismatch.error.message
        unauthorized = save(
            SaveTripInput(trip_id=draft.id, revision=2),
            _context(draft.id, 2, allowed=False),
        )
        assert unauthorized.status is ToolStatus.CONFLICT
        assert unauthorized.error.code == "UNAUTHORIZED_OBJECT"
        missing_id = uuid.uuid4()
        missing = save(
            SaveTripInput(trip_id=missing_id, revision=1),
            _context(missing_id, 1),
        )
        assert missing.status is ToolStatus.NO_RESULT and missing.data is None
        for bad_title in ("", "   ", "长" * 201):
            invalid = save(
                SaveTripInput(trip_id=draft.id, revision=2, title=bad_title),
                _context(draft.id, 2),
            )
            assert invalid.status is ToolStatus.FAILED
            assert invalid.error.code == "INVALID_PARAMS"
        cancelled_event = threading.Event()
        cancelled_event.set()
        cancelled = save(
            SaveTripInput(trip_id=draft.id, revision=2),
            _context(draft.id, 2, cancel_event=cancelled_event),
        )
        assert cancelled.status is ToolStatus.FAILED
        assert cancelled.error.code == "TOOL_CANCELLED"
        with database.session() as session:
            assert trips_service.get_trip(session, draft.id).revision == 2

        rename = registry.spec("rename_trip").handler
        renamed = rename(
            RenameTripInput(trip_id=draft.id, revision=2, title="  新标题  "),
            _context(draft.id, 2),
        )
        assert renamed.status is ToolStatus.SUCCESS
        assert renamed.data.trip_id == draft.id
        assert renamed.data.title == "新标题" and renamed.data.revision == 3
        for bad in (
            {"trip_id": str(draft.id), "revision": 3, "title": "   "},
            {"trip_id": str(draft.id), "revision": 3, "title": "长" * 201},
        ):
            invalid_rename = rename(bad, _context(draft.id, 3))
            assert invalid_rename.status is ToolStatus.FAILED
            assert invalid_rename.error.code == "INVALID_PARAMS"
        stale_rename = rename(
            RenameTripInput(trip_id=draft.id, revision=2, title="过期"),
            _context(draft.id, 2),
        )
        assert stale_rename.status is ToolStatus.CONFLICT
        assert "3" in stale_rename.error.message
        unauthorized_rename = rename(
            RenameTripInput(trip_id=draft.id, revision=3, title="越权"),
            _context(draft.id, 3, allowed=False),
        )
        assert unauthorized_rename.status is ToolStatus.CONFLICT
        assert unauthorized_rename.error.code == "UNAUTHORIZED_OBJECT"

        copy = registry.spec("copy_trip").handler
        copied = copy(
            CopyTripInput(trip_id=draft.id, revision=3),
            _context(draft.id, 3),
        )
        assert copied.status is ToolStatus.SUCCESS
        assert copied.data.trip_id != draft.id and copied.data.revision == 1
        with database.session() as session:
            copy_plan = trips_service.get_trip(session, copied.data.trip_id)
            source_plan = trips_service.get_trip(session, draft.id)
        assert copy_plan.title == "新标题 · 副本"
        assert copy_plan.status is TripStatus.DRAFT and copy_plan.revision == 1
        assert {seg.id for seg in copy_plan.segments}.isdisjoint(
            {seg.id for seg in source_plan.segments}
        )
        assert source_plan.revision == 3 and source_plan.status is TripStatus.SAVED
        stale_copy = copy(
            CopyTripInput(trip_id=draft.id, revision=1), _context(draft.id, 1)
        )
        assert stale_copy.status is ToolStatus.CONFLICT
        invalid_copy = copy(
            CopyTripInput(trip_id=draft.id, revision=3, title="  "),
            _context(draft.id, 3),
        )
        assert invalid_copy.status is ToolStatus.FAILED
        assert invalid_copy.error.code == "INVALID_PARAMS"

        delete = registry.spec("delete_trip").handler
        stale_delete = delete(
            DeleteTripInput(trip_id=copied.data.trip_id, revision=9),
            _context(copied.data.trip_id, 1),
        )
        assert stale_delete.status is ToolStatus.CONFLICT
        cancel_delete = threading.Event()
        cancel_delete.set()
        blocked_delete = delete(
            DeleteTripInput(trip_id=copied.data.trip_id, revision=1),
            _context(copied.data.trip_id, 1, cancel_event=cancel_delete),
        )
        assert blocked_delete.status is ToolStatus.FAILED
        assert blocked_delete.error.code == "TOOL_CANCELLED"
        deleted = delete(
            DeleteTripInput(trip_id=copied.data.trip_id, revision=1),
            _context(copied.data.trip_id, 1),
        )
        assert deleted.status is ToolStatus.SUCCESS
        assert deleted.data.trip_id == copied.data.trip_id
        with database.session() as session:
            assert session.get(Trip, copied.data.trip_id) is None
            assert session.scalar(select(func.count()).select_from(Passenger)) == 5
            assert session.scalar(select(func.count()).select_from(TripPassenger)) == 2
            assert session.scalar(select(func.count()).select_from(Trip)) == 1
    finally:
        database.dispose()


def test_save_handler_syncs_bound_conversation_revision_and_canvas(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.session() as session:
            seed_passengers(session)
            passenger_ids = list(
                session.scalars(select(Passenger.id).order_by(Passenger.position))
            )
        trip = _create_trip(database, passenger_ids[:1], title="绑定工具计划")
        with database.session() as session:
            conversation = conversation_service.create_conversation(session, title="绑定会话")
        with database.session() as session:
            update_conversation_state(
                session,
                conversation.id,
                focus={
                    "active_plan": {"trip_id": str(trip.id), "revision": 1},
                },
                result_refs=[{"kind": "trip", "id": str(trip.id), "revision": 1}],
                bump_revision=False,
            )
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        context = _context(trip.id, 1, conversation_id=conversation.id)
        saved = registry.spec("save_trip").handler(
            SaveTripInput(trip_id=trip.id, revision=1), context
        )
        assert saved.status is ToolStatus.SUCCESS
        with database.session() as session:
            row = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == conversation.id
                )
            )
            assert row is not None
            focus = dict(row.focus or {})
            refs = list(row.result_refs or [])
        assert focus["active_plan"] == {"trip_id": str(trip.id), "revision": 2}
        assert focus["last_canvas"]["revision"] == 2
        assert focus["last_canvas"]["status"] == "SAVED"
        assert refs[-1] == {"kind": "trip", "id": str(trip.id), "revision": 2}
    finally:
        database.dispose()


def test_write_guard_blocks_new_write_tools_and_chat_save_uses_bound_plan(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已保存计划"], ["写操作不重放"], ["重试不重放"]])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        with database.session() as session:
            passenger_ids = list(
                session.scalars(select(Passenger.id).order_by(Passenger.position))
            )
        trip = _create_trip(database, passenger_ids[:1], title="对话保存计划")
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        first = post_message(
            client, conversation_id, "保存当前计划", client_message_id="w10-save-chat"
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, first["run_id"])
        assert any(
            event["type"] == "task.completed"
            and event["payload"].get("tool") == "save_trip"
            for event in events
        )
        saved = client.get(f"/api/trips/{trip.id}").json()
        assert saved["revision"] == 2 and saved["plan"]["status"] == "SAVED"
        assert _conversation_active_revision(client, conversation_id) == 2

        edit = client.post(
            f"/api/conversations/{conversation_id}/messages/{first['message_id']}/versions",
            json={
                "client_message_id": "w10-save-edit",
                "action": "EDIT",
                "content": "保存当前计划",
                "source": "text",
            },
        )
        assert edit.status_code == 202, edit.text
        assert wait_for_run(client, edit.json()["run_id"])["status"] == "COMPLETED"
        edit_events = read_all_events(client, edit.json()["run_id"])
        assert not any(
            event["type"] == "task.started"
            and event["payload"].get("tool") == "save_trip"
            for event in edit_events
        )
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        assert client.get(f"/api/trips/{trip.id}").json()["revision"] == 2

        guarded = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "w10-save-guard",
                "content": "保存当前计划",
                "source": "text",
                "write_guard": True,
            },
        )
        assert guarded.status_code == 202, guarded.text
        assert wait_for_run(client, guarded.json()["run_id"])["status"] == "COMPLETED"
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        assert list_tool_executions(database, uuid.UUID(guarded.json()["run_id"])) == []
        assert client.get(f"/api/trips/{trip.id}").json()["revision"] == 2


def _conversation_active_revision(client: Any, conversation_id: str) -> int:
    detail = client.get(f"/api/conversations/{conversation_id}")
    assert detail.status_code == 200, detail.text
    return int(detail.json()["state"]["focus"]["active_plan"]["revision"])

