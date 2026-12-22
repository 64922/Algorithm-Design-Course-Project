from __future__ import annotations

import json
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
from sqlalchemy import select
from tools_api_support import FIXED_NOW, StaticPlanner, app_with_tools

from app.agent.model import TokenUsage
from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.core.config import Settings


def _search_params(origin: str = "武汉", destination: str = "上海") -> dict[str, Any]:
    return {
        "origin": origin,
        "destination": destination,
        "departure_date": "2026-12-21",
        "passenger_count": 1,
    }


def _task(task_id: str, *, depends_on: list[str] | None = None, origin: str = "武汉",
          destination: str = "上海") -> TaskDefinition:
    return TaskDefinition(
        task_id=task_id,
        tool="search_trains",
        params=_search_params(origin, destination),
        depends_on=depends_on or [],
    )


def _sse_task_events(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for event in events:
        payload = event["payload"]
        task_id = payload.get("task_id")
        if task_id and task_id != "answer_generation" and event["type"].startswith("task."):
            result[task_id] = {"type": event["type"], **payload}
    return result


def test_trace_exposes_real_dag_durations_tokens_and_matches_sse_events(
    settings: Settings, monkeypatch: Any
) -> None:
    from app.conversation import service as conversation_service

    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    usage = TokenUsage(
        model="deepseek-mock",
        prompt_tokens=12,
        completion_tokens=5,
        total_tokens=17,
    )
    model = ControlledModel(chunks=["已查询"], usage=usage)
    planner = StaticPlanner(
        [_task("first"), _task("second", depends_on=["first"])]
    )
    with app_with_tools(settings, model, planner=planner) as (
        database, _registry, _app, client
    ):
        conversation_id = create_conversation(client, "追踪")
        posted = post_message(client, conversation_id, "查询武汉到上海车次")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, posted["run_id"])
        response = client.get(f"/api/lab/conversations/{conversation_id}/trace")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["conversation_id"] == conversation_id
        assert body["available"] is True
        assert body["reason"] is None
        trace = body["run"]
        assert trace["run_id"] == posted["run_id"]
        assert trace["question"] == "查询武汉到上海车次"
        assert trace["status"] == "COMPLETED"
        assert trace["error_code"] is None
        assert trace["duration_ms"] > 0
        assert trace["token_usage"] == {
            "model": "deepseek-mock",
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "total_tokens": 17,
        }
        tasks = trace["tasks"]
        assert [item["task_id"] for item in tasks] == ["first", "second"]
        assert all(item["tool"] == "search_trains" for item in tasks)
        assert all(item["display_text"] == "查询车次" for item in tasks)
        assert tasks[0]["depends_on"] == []
        assert tasks[1]["depends_on"] == ["first"]
        assert all(item["status"] == "COMPLETED" for item in tasks)
        assert all(item["duration_ms"] is not None and item["duration_ms"] >= 0 for item in tasks)
        assert all(item["started_at"] and item["finished_at"] for item in tasks)
        assert all(item["usage"] is None for item in tasks)
        assert all(item["error_code"] is None for item in tasks)
        assert tasks[0]["result_status"] == "SUCCESS"
        assert tasks[0]["item_count"] is not None and tasks[0]["item_count"] >= 0
        assert "params" not in json.dumps(body, ensure_ascii=False).lower()
        task_events = _sse_task_events(events)
        for item in tasks:
            event = task_events[item["task_id"]]
            assert event["type"] == "task.completed"
            assert event["tool"] == item["tool"]
            assert event["display_text"] == item["display_text"]
            assert event["depends_on"] == item["depends_on"]
            assert event["duration_ms"] == item["duration_ms"]
        terminal = [
            event["type"]
            for event in events
            if event["type"].startswith("run.") and event["type"] != "run.started"
        ]
        assert terminal == ["run.completed"]

        missing = client.get(f"/api/lab/conversations/{conversation_id}/trace",
                             params={"run_id": str(uuid.uuid4())})
        assert missing.status_code == 404
        other = create_conversation(client, "另一会话")
        wrong = client.get(f"/api/lab/conversations/{other}/trace",
                           params={"run_id": posted["run_id"]})
        assert wrong.status_code == 404
        no_runs = client.get(f"/api/lab/conversations/{other}/trace")
        assert no_runs.status_code == 200
        assert no_runs.json() == {
            "conversation_id": other,
            "available": False,
            "reason": "NO_RUNS",
            "run": None,
        }
        unknown = client.get(f"/api/lab/conversations/{uuid.uuid4()}/trace")
        assert unknown.status_code == 404


def test_trace_preserves_partial_failure_skipped_dependency_and_redacts_errors(
    settings: Settings, monkeypatch: Any
) -> None:
    from app.conversation import service as conversation_service

    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["部分完成"])

    def registry_factory(database: Any) -> ToolRegistry:
        registry = create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)
        original = registry.spec("search_trains").handler
        assert original is not None

        def handler(payload: Any, context: Any) -> Any:
            if payload.origin == "武汉":
                raise RuntimeError("secret sk-123456 not allowed")
            return original(payload, context)

        registry.override("search_trains", handler=handler)
        return registry

    planner = StaticPlanner(
        [
            _task("first"),
            _task("second", depends_on=["first"]),
            _task("third", origin="上海", destination="武汉"),
        ]
    )
    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "查询车次")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, posted["run_id"])
        response = client.get(f"/api/lab/conversations/{conversation_id}/trace")
        assert response.status_code == 200, response.text
        body = response.json()
        raw = json.dumps(body, ensure_ascii=False)
        assert "sk-123456" not in raw
        assert "secret" not in raw
        tasks = {item["task_id"]: item for item in body["run"]["tasks"]}
        failed = tasks["first"]
        assert failed["status"] == "FAILED"
        assert failed["error_code"] == "TOOL_EXECUTION_FAILED"
        assert failed["error_type"] == "RuntimeError"
        assert failed["duration_ms"] is not None
        skipped = tasks["second"]
        assert skipped["status"] == "SKIPPED"
        assert skipped["blocked_by"] == ["first"]
        assert skipped["error_code"] == "DEPENDENCY_FAILED"
        assert skipped["started_at"] is None
        assert skipped["duration_ms"] is None
        completed = tasks["third"]
        assert completed["status"] == "COMPLETED"
        assert completed["duration_ms"] is not None
        assert completed["error_code"] is None
        task_events = _sse_task_events(events)
        assert task_events["first"]["type"] == "task.failed"
        assert task_events["first"]["error"]["code"] == failed["error_code"]
        assert task_events["second"]["type"] == "task.skipped"
        assert task_events["second"]["blocked_by"] == ["first"]
        assert task_events["third"]["type"] == "task.completed"
        assert task_events["third"]["duration_ms"] == completed["duration_ms"]


def test_trace_keeps_missing_tokens_unknown_and_records_failed_run(
    settings: Settings, monkeypatch: Any
) -> None:
    from app.conversation import service as conversation_service

    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=[], exception_after=RuntimeError("boom"))
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "你好")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "FAILED"
        assert run["token_usage"] is None
        response = client.get(f"/api/lab/conversations/{conversation_id}/trace")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["available"] is True
        detail = body["run"]
        assert detail["status"] == "FAILED"
        assert detail["token_usage"] is None
        assert detail["error_code"] == "DEEPSEEK_UNAVAILABLE"
        assert detail["tasks"] == []
        events = read_all_events(client, posted["run_id"])
        assert [event["type"] for event in events if event["type"].startswith("run.")][-1] == (
            "run.failed"
        )


def test_trace_shows_cancelled_run_and_cancelled_task(
    settings: Settings, monkeypatch: Any
) -> None:
    from app.conversation import service as conversation_service

    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["已取消"])

    def registry_factory(database: Any) -> ToolRegistry:
        registry = create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)

        def slow(_payload: Any, _context: Any) -> Any:
            time.sleep(0.5)
            raise RuntimeError("late")

        registry.override("search_trains", handler=slow)
        return registry

    planner = StaticPlanner([_task("first")])
    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "查询车次")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with database.session() as session:
                row = session.scalar(
                    select(ToolExecution).where(
                        ToolExecution.run_id == uuid.UUID(posted["run_id"])
                    )
                )
            if row is not None and row.status == "RUNNING":
                break
            time.sleep(0.01)
        else:
            raise AssertionError("任务未进入运行状态")
        cancel = client.post(f"/api/runs/{posted['run_id']}/cancel")
        assert cancel.status_code == 200
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "CANCELLED"
        response = client.get(f"/api/lab/conversations/{conversation_id}/trace")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["run"]["status"] == "CANCELLED"
        tasks = body["run"]["tasks"]
        assert len(tasks) == 1
        assert tasks[0]["status"] == "CANCELLED"
        assert tasks[0]["duration_ms"] is not None
        assert tasks[0]["started_at"] is not None
        assert tasks[0]["finished_at"] is not None
        events = read_all_events(client, posted["run_id"])
        terminal = [
            event["type"] for event in events if event["type"].startswith("run.")
        ][-1]
        assert terminal == "run.cancelled"
        assert any(
            event["type"] == "task.cancelled"
            and event["payload"]["task_id"] == "first"
            for event in events
        )
