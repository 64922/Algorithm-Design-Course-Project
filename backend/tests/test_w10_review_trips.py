from __future__ import annotations

import uuid
from datetime import date

import pytest
from run_support import ControlledModel, create_conversation
from test_w10_trips_api import _create_simple_trip, _passenger_ids, _state
from tools_api_support import app_with_tools

from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import (
    ModifyTripInput,
    RenameTripInput,
    SaveTripInput,
)
from app.core.config import Settings
from app.planning.service import PlanningService
from app.tool_contract import ToolStatus
from app.trips import service as trips_service
from app.trips.enums import TripStatus


def _context(trip_id: uuid.UUID, revision: int) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_trip_ids=frozenset({trip_id}),
        trip_revisions={trip_id: revision},
    )


def test_rest_and_tool_writes_do_not_hold_sqlite_session_during_network(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with app_with_tools(settings, ControlledModel(answers=[])) as (
        database,
        registry,
        _app,
        client,
    ):
        checks: list[tuple[str, int]] = []
        railway = registry.railway  # type: ignore[attr-defined]
        original_stops = railway.stops_for

        def wrapped_stops(candidate_ids, **kwargs):  # type: ignore[no-untyped-def]
            checks.append(("stops", database.engine.pool.checkedout()))
            return original_stops(candidate_ids, **kwargs)

        original_plan = PlanningService.plan_trip

        def wrapped_plan(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            checks.append(("plan", database.engine.pool.checkedout()))
            return original_plan(self, *args, **kwargs)

        monkeypatch.setattr(railway, "stops_for", wrapped_stops)
        monkeypatch.setattr(PlanningService, "plan_trip", wrapped_plan)

        passengers = _passenger_ids(database)
        trip = _create_simple_trip(
            database, passengers[:2], title="网络事务边界", departure=date(2026, 12, 25)
        )
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        assert checks and all(value == 0 for _, value in checks)

        saved = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 1, "status": "SAVED"},
        )
        assert saved.status_code == 200, saved.text
        assert checks and all(value == 0 for _, value in checks)

        renamed = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 2, "title": "重命名边界"},
        )
        assert renamed.status_code == 200, renamed.text
        assert all(value == 0 for _, value in checks)

        modified = client.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 3,
                "budget": {"amount_fen": 50000, "scope": "TRIP_TOTAL"},
            },
        )
        assert modified.status_code == 200, modified.text
        assert ("plan", 0) in checks
        assert all(value == 0 for _, value in checks)

        copied = client.post(
            f"/api/trips/{trip.id}/copy",
            json={"expected_revision": 4, "conversation_id": conversation_id},
        )
        assert copied.status_code == 201, copied.text
        assert all(value == 0 for _, value in checks)

        tool_trip = _create_simple_trip(
            database, passengers[:2], title="工具事务边界", departure=date(2026, 12, 26)
        )
        save_handler = registry.spec("save_trip").handler
        rename_handler = registry.spec("rename_trip").handler
        modify_handler = registry.spec("modify_trip").handler
        assert save_handler is not None and rename_handler is not None
        assert modify_handler is not None
        saved_tool = save_handler(
            SaveTripInput(trip_id=tool_trip.id, revision=1),
            _context(tool_trip.id, 1),
        )
        assert saved_tool.status is ToolStatus.SUCCESS
        renamed_tool = rename_handler(
            RenameTripInput(trip_id=tool_trip.id, revision=2, title="工具改名"),
            _context(tool_trip.id, 2),
        )
        assert renamed_tool.status is ToolStatus.SUCCESS
        modified_tool = modify_handler(
            ModifyTripInput(
                trip_id=tool_trip.id,
                revision=3,
                changes={"budget": {"amount_fen": 50000, "scope": "TRIP_TOTAL"}},
            ),
            _context(tool_trip.id, 3),
        )
        assert modified_tool.status is ToolStatus.SUCCESS, modified_tool
        assert ("plan", 0) in checks
        assert all(value == 0 for _, value in checks)
        assert database.engine.pool.checkedout() == 0


def test_resume_save_as_restores_original_plan_and_keeps_copy(
    settings: Settings,
) -> None:
    with app_with_tools(settings, ControlledModel(answers=[])) as (
        database,
        _registry,
        _app,
        client,
    ):
        passengers = _passenger_ids(database)
        trip = _create_simple_trip(
            database,
            passengers[:2],
            title="原计划",
            departure=date(2026, 12, 25),
            status=TripStatus.SAVED,
            price_fen=12000,
        )
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        state = _state(client, conversation_id)
        baseline = state["focus"]["trip_resume_baseline"]
        assert baseline["trip_id"] == str(trip.id)
        baseline_plan = baseline["plan"]
        assert baseline_plan["status"] == "SAVED"
        assert baseline_plan["title"] == "原计划"

        # 续编期间：改标题（保留 SAVED）+ 修改内容（回到 DRAFT）。
        renamed = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 1, "title": "修改后标题"},
        )
        assert renamed.status_code == 200, renamed.text
        modified = client.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 2,
                "budget": {"amount_fen": 80000, "scope": "TRIP_TOTAL"},
            },
        )
        assert modified.status_code == 200, modified.text
        changed = client.get(f"/api/trips/{trip.id}").json()
        assert changed["revision"] == 3 and changed["plan"]["status"] == "DRAFT"
        assert changed["plan"]["title"] == "修改后标题"
        assert changed["plan"]["hard_budget"]["amount_fen"] == 80000

        # 缺少会话或缺少基线时拒绝恢复。
        no_conversation = client.post(
            f"/api/trips/{trip.id}/copy",
            json={"expected_revision": 3, "restore_original": True},
        )
        assert no_conversation.status_code == 422
        plain_conversation = create_conversation(client, "无基线会话")
        no_baseline = client.post(
            f"/api/trips/{trip.id}/copy",
            json={
                "expected_revision": 3,
                "conversation_id": plain_conversation,
                "restore_original": True,
            },
        )
        assert no_baseline.status_code == 422

        copied = client.post(
            f"/api/trips/{trip.id}/copy",
            json={
                "expected_revision": 3,
                "conversation_id": conversation_id,
                "restore_original": True,
            },
        )
        assert copied.status_code == 201, copied.text
        copy_body = copied.json()
        copy_id = copy_body["plan"]["id"]
        assert copy_id != str(trip.id)
        assert copy_body["plan"]["status"] == "DRAFT"
        assert copy_body["plan"]["revision"] == 1
        assert copy_body["plan"]["title"] == "修改后标题 · 副本"
        copy_detail = client.get(f"/api/trips/{copy_id}").json()
        assert copy_detail["plan"]["hard_budget"]["amount_fen"] == 80000
        assert copy_detail["canvas"]["title"] == "修改后标题 · 副本"

        original = client.get(f"/api/trips/{trip.id}").json()
        assert original["plan"]["status"] == "SAVED"
        assert original["plan"]["title"] == "原计划"
        assert original["plan"]["hard_budget"] == baseline_plan["hard_budget"]
        assert original["plan"]["hard_budget"] is None
        assert original["revision"] == 4
        assert len(original["plan"]["passengers"]) == 2
        after_state = _state(client, conversation_id)
        assert after_state["focus"]["active_plan"] == {
            "trip_id": copy_id,
            "revision": 1,
        }
        assert "trip_resume_baseline" not in after_state["focus"]
        with database.session() as session:
            stored_original = trips_service.get_trip(session, trip.id)
            assert stored_original.status is TripStatus.SAVED
            assert stored_original.title == "原计划"


def test_save_update_refreshes_baseline_for_later_save_as(settings: Settings) -> None:
    with app_with_tools(settings, ControlledModel(answers=[])) as (
        database,
        _registry,
        _app,
        client,
    ):
        passengers = _passenger_ids(database)
        trip = _create_simple_trip(
            database,
            passengers[:2],
            title="迭代原计划",
            departure=date(2026, 12, 25),
            status=TripStatus.SAVED,
            price_fen=11000,
        )
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]

        first_edit = client.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 1,
                "budget": {"amount_fen": 70000, "scope": "TRIP_TOTAL"},
            },
        )
        assert first_edit.status_code == 200, first_edit.text
        saved_update = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 2, "status": "SAVED"},
        )
        assert saved_update.status_code == 200, saved_update.text
        saved_state = _state(client, conversation_id)
        baseline = saved_state["focus"]["trip_resume_baseline"]
        assert baseline["revision"] == 3
        assert baseline["plan"]["status"] == "SAVED"
        assert baseline["plan"]["hard_budget"]["amount_fen"] == 70000

        second_edit = client.patch(
            f"/api/trips/{trip.id}",
            json={
                "expected_revision": 3,
                "budget": {"amount_fen": 90000, "scope": "TRIP_TOTAL"},
            },
        )
        assert second_edit.status_code == 200, second_edit.text
        copied = client.post(
            f"/api/trips/{trip.id}/copy",
            json={
                "expected_revision": 4,
                "conversation_id": conversation_id,
                "restore_original": True,
            },
        )
        assert copied.status_code == 201, copied.text
        copy_id = copied.json()["plan"]["id"]
        copy_detail = client.get(f"/api/trips/{copy_id}").json()
        assert copy_detail["plan"]["hard_budget"]["amount_fen"] == 90000
        original = client.get(f"/api/trips/{trip.id}").json()
        assert original["plan"]["status"] == "SAVED"
        assert original["plan"]["hard_budget"]["amount_fen"] == 70000
        assert original["revision"] == 5
