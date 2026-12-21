from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from tools_api_support import FIXED_NOW, app_with_tools

from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.core.config import Settings
from app.database.session import Database
from app.trips import service as trips_service


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _messages(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _db_counts(database: Database) -> dict[str, int]:
    with database.session() as session:
        from sqlalchemy import text

        result = {}
        for table in ("trips", "trip_segments", "trip_legs", "messages", "orders"):
            try:
                count = session.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                result[table] = int(count or 0)
            except Exception:
                result[table] = 0
        return result


def test_chat_plan_and_modify_emit_canvas_updated_and_persist_state(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[["已规划三人往返上海"], ["已调整为两人"], ["已换为一等座"]]
    )
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "画布联动")
        first = post_message(
            client,
            conversation_id,
            "帮我规划三个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="plan-1",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, first["run_id"])
        canvas_events = [e for e in events if e["type"] == "canvas.updated"]
        assert len(canvas_events) == 1
        payload = canvas_events[0]["payload"]
        assert payload["revision"] == 1
        assert payload["canvas"]["revision"] == 1
        assert payload["canvas"]["total_price_fen"] == 222600
        assert payload["canvas"]["budget_difference_fen"] == -22600
        plan_id = uuid.UUID(payload["plan_id"])
        assert payload["canvas"]["plan_id"] == str(plan_id)
        task_completed_index = next(
            index
            for index, event in enumerate(events)
            if event["type"] == "task.completed"
            and event["payload"].get("tool") == "plan_trip"
        )
        canvas_index = events.index(canvas_events[0])
        delta_index = next(
            index for index, event in enumerate(events) if event["type"] == "message.delta"
        )
        assert task_completed_index < canvas_index < delta_index
        state1 = _state(client, conversation_id)
        assert state1["focus"]["last_canvas"]["revision"] == 1
        assert state1["focus"]["active_plan"] == {
            "trip_id": str(plan_id),
            "revision": 1,
        }
        assert any(
            ref.get("kind") == "trip"
            and ref.get("id") == str(plan_id)
            and ref.get("revision") == 1
            for ref in state1["result_refs"]
        )
        with database.session() as session:
            saved = trips_service.get_trip(session, plan_id)
            assert saved.revision == 1
            assert saved.status.value == "DRAFT"
        messages1 = _messages(client, conversation_id)
        assert [m["role"] for m in messages1] == ["user", "assistant"]
        first_answer = messages1[1]["content"]

        second = post_message(
            client,
            conversation_id,
            "改成两个人",
            client_message_id="modify-1",
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        events2 = read_all_events(client, second["run_id"])
        canvas_events2 = [e for e in events2 if e["type"] == "canvas.updated"]
        assert len(canvas_events2) == 1
        payload2 = canvas_events2[0]["payload"]
        assert payload2["plan_id"] == str(plan_id)
        assert payload2["revision"] == 2
        assert payload2["canvas"]["total_price_fen"] == 148400
        assert payload2["canvas"]["budget_difference_fen"] == 51600
        modify_completed = [
            e
            for e in events2
            if e["type"] == "task.completed"
            and e["payload"].get("tool") == "modify_trip"
        ]
        assert len(modify_completed) == 1
        state2 = _state(client, conversation_id)
        assert state2["focus"]["last_canvas"]["revision"] == 2
        assert state2["focus"]["active_plan"] == {
            "trip_id": str(plan_id),
            "revision": 2,
        }
        trip_refs = [
            ref
            for ref in state2["result_refs"]
            if ref.get("kind") == "trip" and ref.get("id") == str(plan_id)
        ]
        assert [ref.get("revision") for ref in trip_refs[-2:]] == [1, 2]
        messages2 = _messages(client, conversation_id)
        assert len(messages2) == 4
        assert messages2[1]["content"] == first_answer
        assert messages2[3]["content"] == "已调整为两人"

        third = post_message(
            client,
            conversation_id,
            "换成一等座",
            client_message_id="modify-2",
        )
        assert wait_for_run(client, third["run_id"])["status"] == "COMPLETED"
        events3 = read_all_events(client, third["run_id"])
        canvas_events3 = [e for e in events3 if e["type"] == "canvas.updated"]
        assert len(canvas_events3) == 1
        payload3 = canvas_events3[0]["payload"]
        assert payload3["revision"] == 3
        assert payload3["canvas"]["total_price_fen"] != 148400
        assert all(
            leg["seat_type"] == "FIRST_CLASS"
            for segment in payload3["canvas"]["segments"]
            for leg in segment["legs"]
        )
        state3 = _state(client, conversation_id)
        assert state3["focus"]["last_canvas"]["revision"] == 3
        trip_revisions = [
            ref.get("revision")
            for ref in state3["result_refs"]
            if ref.get("kind") == "trip" and ref.get("id") == str(plan_id)
        ]
        assert trip_revisions[-1] == 3
        assert len(_messages(client, conversation_id)) == 6
        counts = _db_counts(database)
        assert counts["trips"] == 1
        assert counts["orders"] == 0


def test_patch_canvas_syncs_conversation_binding_without_touching_messages_or_branches(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"], ["已改两人"]])
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "画布同步")
        first = post_message(
            client,
            conversation_id,
            "帮我规划三个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="sync-plan",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _state(client, conversation_id)
        plan_id = state1["focus"]["active_plan"]["trip_id"]
        messages_before = _messages(client, conversation_id)
        branches_before = client.get(
            f"/api/conversations/{conversation_id}/branches"
        ).json()["items"]
        patched = client.patch(
            f"/api/trips/{plan_id}",
            json={"expected_revision": 1, "changes": {"passenger_count": 2}},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["revision"] == 2
        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 2,
        }
        assert state2["focus"]["last_canvas"]["revision"] == 2
        revisions = [
            ref.get("revision")
            for ref in state2["result_refs"]
            if ref.get("kind") == "trip" and ref.get("id") == plan_id
        ]
        assert revisions[-1] == 2
        assert _messages(client, conversation_id) == messages_before
        branches_after = client.get(
            f"/api/conversations/{conversation_id}/branches"
        ).json()["items"]
        assert branches_after == branches_before
        second = post_message(
            client,
            conversation_id,
            "换成一等座",
            client_message_id="sync-modify",
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        state3 = _state(client, conversation_id)
        assert state3["focus"]["active_plan"]["revision"] == 3
        assert state3["focus"]["last_canvas"]["revision"] == 3


def test_cancel_during_plan_trip_and_failed_modify_do_not_emit_canvas_or_overwrite(
    settings: Settings,
) -> None:
    started = threading.Event()
    release = threading.Event()

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        spec = registry.spec("plan_trip")
        assert spec is not None and spec.handler is not None
        original = spec.handler

        def gated(payload: Any, context: Any) -> Any:
            started.set()
            release.wait(timeout=5)
            return original(payload, context)

        registry.override("plan_trip", handler=gated)
        return registry

    model = ControlledModel(answers=[["不应写入"], ["行程保持原计划"]])
    with app_with_tools(
        settings, model, registry_factory=registry_factory
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "取消不覆盖")
        posted = post_message(
            client,
            conversation_id,
            "帮我规划三个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="cancel-plan",
        )
        assert started.wait(timeout=3)
        cancelled = client.post(f"/api/runs/{posted['run_id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "CANCELLED"
        release.set()
        time.sleep(0.2)
        events = read_all_events(client, posted["run_id"])
        assert not any(event["type"] == "canvas.updated" for event in events)
        state = _state(client, conversation_id)
        assert "last_canvas" not in state["focus"]
        assert "active_plan" not in state["focus"]
        assert not any(
            ref.get("kind") == "trip" for ref in state["result_refs"]
        )
        with database.session() as session:
            from sqlalchemy import func, select

            from app.trips.models import Trip

            assert session.scalar(select(func.count()).select_from(Trip)) == 0
        assert len(model.calls) == 0

    model = ControlledModel(answers=[["已规划"], ["无法满足，原计划保留"]])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "不可行保留")
        first = post_message(
            client,
            conversation_id,
            "帮我规划三个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="plan-ok",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _state(client, conversation_id)
        plan_id = state1["focus"]["active_plan"]["trip_id"]
        before_messages = _messages(client, conversation_id)
        second = post_message(
            client,
            conversation_id,
            "把返程改到2026-12-29",
            client_message_id="modify-conflict",
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        events2 = read_all_events(client, second["run_id"])
        assert not any(event["type"] == "canvas.updated" for event in events2)
        failed = [
            event
            for event in events2
            if event["type"] == "task.failed"
            and event["payload"].get("tool") == "modify_trip"
        ]
        assert len(failed) == 1
        assert failed[0]["payload"]["error"]["code"] == "PLAN_CONFLICT"
        state2 = _state(client, conversation_id)
        assert state2["focus"]["last_canvas"]["revision"] == 1
        assert state2["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 1,
        }
        with database.session() as session:
            saved = trips_service.get_trip(session, uuid.UUID(plan_id))
            assert saved.revision == 1
            assert [seg.constraints.departure_date.isoformat() for seg in saved.segments] == [
                "2026-12-25",
                "2026-12-26",
            ]
        messages_after = _messages(client, conversation_id)
        assert messages_after[: len(before_messages)] == before_messages
        assert len(messages_after) == 4
