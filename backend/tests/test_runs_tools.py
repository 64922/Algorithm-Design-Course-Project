from __future__ import annotations

import json
import threading
import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)
from tools_api_support import (
    ANSWER_TASK,
    FIXED_NOW,
    StaticPlanner,
    app_with_tools,
    semantic_payload,
    tool_context_payload,
)

from app.agent.execution_store import list_tool_executions
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.session import Database


def test_single_search_tool_via_messages_entry_progress_answer_and_trace(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["已为您", "查询到车次"])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "查询武汉到上海车次")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        assert events[0]["type"] == "run.started"
        assert events[1]["type"] == "task.started"
        assert events[1]["payload"] == ANSWER_TASK

        tool_started = [
            event["payload"]
            for event in events
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_started) == 1
        assert tool_started[0]["task_id"]
        assert tool_started[0]["display_text"] == "查询车次"
        assert tool_started[0]["depends_on"] == []
        tool_completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_completed) == 1
        assert tool_completed[0]["task_id"] == tool_started[0]["task_id"]
        assert isinstance(tool_completed[0]["duration_ms"], (int, float))
        assert tool_completed[0]["duration_ms"] >= 0

        assert len(model.calls) == 1
        sent = model.calls[0]
        assert [item.role for item in sent] == ["system", "user"]
        system = sent[0].content
        assert sent[1].content == "查询武汉到上海车次"
        tool_payload = tool_context_payload(system)
        assert tool_payload["tasks"][0]["tool"] == "search_trains"
        assert tool_payload["tasks"][0]["status"] == "COMPLETED"
        assert tool_payload["tasks"][0]["data"]["status"] == "SUCCESS"
        data = tool_payload["tasks"][0]["data"]["data"]
        assert data["departure_date"] == "2026-12-20"
        assert data["source"] == "LOCAL_SIMULATED"
        assert data["items"]
        assert "G2368" in system
        assert "37100" in system
        assert semantic_payload(system)["business_intents"] == ["SEARCH_TRAIN"]
        assert "C:" not in system and "D:" not in system

        messages = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in messages] == [
            ("user", "查询武汉到上海车次"),
            ("assistant", "已为您查询到车次"),
        ]
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 1
        record = records[0]
        assert record.task_id == tool_started[0]["task_id"]
        assert record.tool_name == "search_trains"
        assert record.status == "COMPLETED"
        assert record.depends_on == []
        assert record.started_at is not None and record.finished_at is not None
        summary = record.redacted_summary
        assert summary is not None
        assert summary["status"] == "COMPLETED"
        assert summary["result_status"] == "SUCCESS"
        assert summary["item_count"] == len(data["items"])
        assert summary["usage"] is None
        assert "武汉" not in json.dumps(summary, ensure_ascii=False)
        assert "departure_date" not in json.dumps(summary, ensure_ascii=False)

        # 删除会话级联清理执行轨迹。
        deleted = client.delete(f"/api/conversations/{conversation_id}")
        assert deleted.status_code == 204
        assert list_tool_executions(database, uuid.UUID(run_id)) == []


def test_compare_two_days_parallel_searches_and_single_terminal(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["两日票价对比如下"])
    barrier = threading.Barrier(2, timeout=3.0)
    original_handler: dict[str, Any] = {}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        spec = registry.spec("search_trains")
        assert spec is not None and spec.handler is not None
        original_handler["fn"] = spec.handler

        def concurrent_search(payload: Any, context: Any) -> Any:
            barrier.wait()
            return original_handler["fn"](payload, context)

        registry.override("search_trains", handler=concurrent_search)
        return registry

    with app_with_tools(settings, model, registry_factory=registry_factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        started = [
            event["payload"]
            for event in events
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(started) == 2
        assert len(completed) == 2
        assert {item["task_id"] for item in started} == {
            item["task_id"] for item in completed
        }
        assert all(item["depends_on"] == [] for item in started)
        first_started_positions = [
            index
            for index, event in enumerate(events)
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        first_completed_position = next(
            index
            for index, event in enumerate(events)
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        )
        # 两个任务都在首个任务完成前开始，证明并发重叠。
        assert all(position < first_completed_position for position in first_started_positions)
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = tool_context_payload(system)
        dates = sorted(
            item["data"]["data"]["departure_date"] for item in tool_payload["tasks"]
        )
        assert dates == ["2026-12-25", "2026-12-26"]
        assert all(item["status"] == "COMPLETED" for item in tool_payload["tasks"])
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 2
        assert {record.status for record in records} == {"COMPLETED"}
        assert all(record.depends_on == [] for record in records)


def test_compare_partial_failure_still_answers_with_success_and_degraded_info(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["周六可查，周五查询失败"])
    original: dict[str, Any] = {}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        spec = registry.spec("search_trains")
        assert spec is not None and spec.handler is not None
        original["fn"] = spec.handler

        def partial_search(payload: Any, context: Any) -> Any:
            if payload.departure_date.isoformat() == "2026-12-25":
                from app.railway.schemas import SearchTrainsOutput, ToolError

                return SearchTrainsOutput(
                    status="FAILED",
                    data=None,
                    error=ToolError(
                        code="QUERY_FAILED",
                        message="铁路查询处理失败，请稍后重试",
                        retryable=False,
                    ),
                    missing_fields=[],
                    degraded=False,
                )
            return original["fn"](payload, context)

        registry.override("search_trains", handler=partial_search)
        return registry

    with app_with_tools(settings, model, registry_factory=registry_factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        failed = [
            event["payload"]
            for event in events
            if event["type"] == "task.failed" and event["payload"]["tool"] == "search_trains"
        ]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(failed) == 1 and len(completed) == 1
        assert failed[0]["error"]["code"] == "QUERY_FAILED"
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = tool_context_payload(system)
        statuses = sorted(item["status"] for item in tool_payload["tasks"])
        assert statuses == ["COMPLETED", "FAILED"]
        failed_entry = next(
            item for item in tool_payload["tasks"] if item["status"] == "FAILED"
        )
        assert failed_entry["error"]["code"] == "QUERY_FAILED"
        completed_entry = next(
            item for item in tool_payload["tasks"] if item["status"] == "COMPLETED"
        )
        assert completed_entry["data"]["data"]["departure_date"] == "2026-12-26"
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 2
        assert sorted(record.status for record in records) == ["COMPLETED", "FAILED"]


def test_two_turn_search_then_compare_reads_previous_focus_route(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["已查车次"], ["两日对比"]])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        first = post_message(client, conversation_id, "查询武汉到上海车次", client_message_id="m1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        second = post_message(client, conversation_id, "比较周五周六票价", client_message_id="m2")
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, second["run_id"])
        assert terminal_types(events) == ["run.completed"]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(completed) == 2
        system = model.calls[1][0].content
        tool_payload = tool_context_payload(system)
        dates = sorted(
            item["data"]["data"]["departure_date"] for item in tool_payload["tasks"]
        )
        assert dates == ["2026-12-25", "2026-12-26"]
        records = list_tool_executions(database, uuid.UUID(second["run_id"]))
        assert len(records) == 2


def test_no_tool_clarification_and_unavailable_policy_keep_existing_event_sequence(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["请补充出发地"], ["无法提供未交付能力"]])
    with app_with_tools(settings, model) as (database, registry, _app, client):
        conversation_id = create_conversation(client)
        clarification = post_message(
            client, conversation_id, "二等座多少钱", client_message_id="c1"
        )
        wait_for_run(client, clarification["run_id"])
        events = read_all_events(client, clarification["run_id"])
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
        assert list_tool_executions(database, uuid.UUID(clarification["run_id"])) == []
        assert "【本轮受控工具执行结果" not in model.calls[0][0].content

        knowledge = registry.spec("search_railway_knowledge")
        assert knowledge is not None and knowledge.available is True
        assert knowledge.handler is not None

        policy = post_message(
            client, conversation_id, "退票规定是什么", client_message_id="c2"
        )
        run = wait_for_run(client, policy["run_id"])
        assert run["status"] == "COMPLETED"
        policy_events = read_all_events(client, policy["run_id"])
        assert terminal_types(policy_events) == ["run.completed"]
        failed = [
            event["payload"]
            for event in policy_events
            if event["type"] == "task.failed"
            and event["payload"]["tool"] == "search_railway_knowledge"
        ]
        assert len(failed) == 1
        assert failed[0]["error"]["code"] in {
            "KNOWLEDGE_INDEX_UNAVAILABLE",
            "KNOWLEDGE_BASE_UNAVAILABLE",
        }
        assert not any(
            event["type"] == "task.completed"
            and event["payload"]["tool"] == "search_railway_knowledge"
            for event in policy_events
        )
        assert len(model.calls) == 2
        policy_system = model.calls[1][0].content
        policy_payload = tool_context_payload(policy_system)
        assert policy_payload["tasks"][0]["status"] == "FAILED"
        assert policy_payload["tasks"][0]["error"]["code"] == failed[0]["error"]["code"]
        assert "items" not in json.dumps(policy_payload, ensure_ascii=False)
        records = list_tool_executions(database, uuid.UUID(policy["run_id"]))
        assert len(records) == 1
        assert records[0].status == "FAILED"
        assert records[0].tool_name == "search_railway_knowledge"


def test_rejected_plan_does_not_dispatch_or_fake_tool_success(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["已按受控结果说明"])
    calls = {"count": 0}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        registry.override(
            "resolve_station",
            handler=lambda payload, context: calls.__setitem__("count", calls["count"] + 1),
        )
        return registry

    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="bad",
                tool="prepare_booking",
                params={
                    "trip_id": str(uuid.uuid4()),
                    "revision": 1,
                    "option_id": str(uuid.uuid4()),
                    "passenger_ids": [str(uuid.uuid4())],
                },
            )
        ]
    )
    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "帮我购票")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert terminal_types(events) == ["run.completed"]
        assert calls["count"] == 0
        assert list_tool_executions(database, uuid.UUID(run_id)) == []
        system = model.calls[0][0].content
        assert (
            "UNAUTHORIZED_OBJECT" in system
            or "TOOL_PLAN_REJECTED" in system
        )
        assert "C:" not in system and "D:" not in system
        assert semantic_payload(system)["authorized"] is False
