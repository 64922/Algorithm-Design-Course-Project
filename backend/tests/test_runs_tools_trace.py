from __future__ import annotations

import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from tools_api_support import (
    ANSWER_TASK,
    FIXED_NOW,
    StaticPlanner,
    app_with_tools,
)

from app.agent.execution_store import list_tool_executions
from app.agent.model import TokenUsage
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_schemas import SaveTripData, SaveTripOutput
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.session import Database
from app.tool_contract import ToolStatus


def test_execution_trace_and_task_events_carry_same_source_usage_without_fabrication(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    usage = TokenUsage(
        model="deepseek-mock",
        prompt_tokens=12,
        completion_tokens=5,
        total_tokens=17,
    )
    model = ControlledModel(chunks=["已查"], usage=usage)
    with app_with_tools(settings, model) as (database, _registry, app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "查询武汉到上海车次")
        run_id = uuid.UUID(posted["run_id"])
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        assert run["token_usage"] == {
            "model": "deepseek-mock",
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "total_tokens": 17,
        }
        trace = app.state.run_manager.execution_trace(run_id)
        assert trace is not None
        assert trace.run_id == run_id
        assert trace.token_usage == run["token_usage"]
        assert len(trace.tasks) == 1
        task_record = trace.tasks[0]
        assert task_record.tool_name == "search_trains"
        assert task_record.status == "COMPLETED"
        assert task_record.usage is None
        assert task_record.redacted_summary is not None
        assert task_record.redacted_summary["usage"] is None
        assert task_record.redacted_summary["error_type"] is None
        assert list(trace.tasks) == list_tool_executions(database, run_id)
        assert app.state.run_manager.tool_executions(run_id) == list(trace.tasks)

        events = read_all_events(client, posted["run_id"])
        tool_events = [
            event["payload"]
            for event in events
            if event["type"] in {"task.started", "task.completed"}
            and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_events) == 2
        assert all("usage" in payload and payload["usage"] is None for payload in tool_events)
        answer_events = [
            event["payload"]
            for event in events
            if event["payload"].get("task_id") == "answer_generation"
        ]
        assert answer_events and all(payload == ANSWER_TASK for payload in answer_events)


def test_execution_trace_unknown_usage_stays_null_and_no_tool_events_unchanged(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["请补充出发地"])
    with app_with_tools(settings, model) as (database, _registry, app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "二等座多少钱")
        run_id = uuid.UUID(posted["run_id"])
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        assert run["token_usage"] == {
            "model": "deepseek-mock",
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        trace = app.state.run_manager.execution_trace(run_id)
        assert trace is not None
        assert trace.token_usage == run["token_usage"]
        assert trace.tasks == ()
        assert list_tool_executions(database, run_id) == []
        events = read_all_events(client, posted["run_id"])
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert events[1]["payload"] == ANSWER_TASK
        assert events[3]["payload"] == ANSWER_TASK
        assert app.state.run_manager.execution_trace(uuid.uuid4()) is None


def test_runtime_tool_stage_binds_trip_revision_from_state_and_rejects_stale(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["保存成功"], ["版本冲突"]])
    trip_id = uuid.uuid4()
    calls = {"count": 0}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )

        def save_handler(payload: Any, _context: Any) -> Any:
            calls["count"] += 1
            return SaveTripOutput(
                status=ToolStatus.SUCCESS,
                data=SaveTripData(trip_id=payload.trip_id, revision=payload.revision),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        registry.override(
            "save_trip", available=True, handler=save_handler
        )
        return registry

    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="save_plan",
                tool="save_trip",
                params={"trip_id": str(trip_id), "revision": 1, "title": "新标题"},
            )
        ]
    )
    with app_with_tools(
        settings,
        model,
        registry_factory=registry_factory,
        planner=planner,
    ) as (database, _registry, app, client):
        matched_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(matched_id),
                result_refs=[
                    {"kind": "plan", "id": str(trip_id), "revision": 1}
                ],
            )
        matched = post_message(client, matched_id, "保存计划", client_message_id="m1")
        assert wait_for_run(client, matched["run_id"])["status"] == "COMPLETED"
        assert calls["count"] == 1
        matched_events = read_all_events(client, matched["run_id"])
        completed = [
            event["payload"]
            for event in matched_events
            if event["type"] == "task.completed"
            and event["payload"]["tool"] == "save_trip"
        ]
        assert len(completed) == 1
        assert completed[0]["usage"] is None
        records = list_tool_executions(database, uuid.UUID(matched["run_id"]))
        assert len(records) == 1 and records[0].status == "COMPLETED"
        trace = app.state.run_manager.execution_trace(uuid.UUID(matched["run_id"]))
        assert trace is not None
        assert trace.token_usage == {
            "model": "deepseek-mock",
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }

        stale_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(stale_id),
                result_refs=[
                    {"kind": "plan", "id": str(trip_id), "revision": 2}
                ],
            )
        stale = post_message(client, stale_id, "保存计划", client_message_id="m2")
        assert wait_for_run(client, stale["run_id"])["status"] == "COMPLETED"
        assert calls["count"] == 1
        stale_events = read_all_events(client, stale["run_id"])
        assert not any(
            event["type"] in {"task.started", "task.completed"}
            and event["payload"].get("tool") == "save_trip"
            for event in stale_events
        )
        assert list_tool_executions(database, uuid.UUID(stale["run_id"])) == []
        stale_system = model.calls[1][0].content
        assert "REVISION_CONFLICT" in stale_system
