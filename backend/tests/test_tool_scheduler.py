from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any

from scheduler_test_support import (
    FIXED_NOW,
    context,
    database_registry,
    run_async,
    search_output,
    search_params,
    seed_run,
)

from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import AgentContext, ToolMode
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_schemas import (
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTripOutput,
    SaveTripInput,
)
from app.core.config import Settings
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus
from app.railway.schemas import AvailabilityData


def test_read_tasks_use_bounded_concurrency_and_worker_threads(settings: Settings) -> None:
    database, registry = database_registry(settings)
    try:
        main_thread = threading.get_ident()
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}
        barrier = threading.Barrier(2, timeout=3.0)
        observed_threads: set[int] = set()
        dates: list[str] = []

        def slow_search(payload: Any, _context: AgentContext) -> Any:
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                dates.append(str(payload.departure_date))
                observed_threads.add(threading.get_ident())
            try:
                barrier.wait()
                time.sleep(0.03)
            finally:
                with lock:
                    state["active"] -= 1
            return search_output()

        registry.override("search_trains", handler=slow_search)
        tasks = [
            TaskDefinition(
                task_id=f"search_{index}",
                tool="search_trains",
                params=search_params(f"2026-12-{21 + index}"),
            )
            for index in range(4)
        ]
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry, max_read_concurrency=2)
        _conversation_id, run_id = seed_run(database)
        outcome = run_async(
            scheduler.execute(
                run_id,
                TaskGraph(tasks=tasks),
                context(),
                emit=lambda event_type, payload: emitted.append((event_type, payload)),
                cancel_event=asyncio.Event(),
            )
        )
        assert [item.status for item in outcome.outcomes] == ["COMPLETED"] * 4
        assert state["peak"] == 2
        assert main_thread not in observed_threads
        assert set(dates) == {
            "2026-12-21",
            "2026-12-22",
            "2026-12-23",
            "2026-12-24",
        }
        started = [payload["task_id"] for kind, payload in emitted if kind == "task.started"]
        completed = [payload["task_id"] for kind, payload in emitted if kind == "task.completed"]
        assert sorted(started) == sorted(completed) == [f"search_{i}" for i in range(4)]
        for kind, payload in emitted:
            assert payload["tool"] == "search_trains"
            assert payload["display_text"] == "查询车次"
            assert "depends_on" in payload
            assert "usage" in payload and payload["usage"] is None
            if kind in {"task.completed", "task.failed"}:
                assert isinstance(payload["duration_ms"], (int, float))
            if kind == "task.started":
                assert set(payload) >= {
                    "task_id",
                    "tool",
                    "display_text",
                    "depends_on",
                    "usage",
                }
        # 每个任务 started 必须先于同任务 completed。
        for task in tasks:
            started_at = next(
                index
                for index, (kind, payload) in enumerate(emitted)
                if kind == "task.started" and payload["task_id"] == task.task_id
            )
            completed_at = next(
                index
                for index, (kind, payload) in enumerate(emitted)
                if kind == "task.completed" and payload["task_id"] == task.task_id
            )
            assert started_at < completed_at
        assert all(
            item.duration_ms is not None and item.duration_ms >= 0
            for item in outcome.outcomes
        )
    finally:
        database.dispose()


def test_write_tasks_are_serialized_even_when_independent(settings: Settings) -> None:
    database, registry = database_registry(settings)
    try:
        lock = threading.Lock()
        state = {"active": 0, "peak": 0, "calls": 0}

        def slow_save(payload: Any, _context: AgentContext) -> GetTripOutput:  # pragma: no cover
            raise AssertionError("不应调用占位输出")

        def save_handler(payload: SaveTripInput, _context: AgentContext) -> Any:
            with lock:
                state["active"] += 1
                state["calls"] += 1
                state["peak"] = max(state["peak"], state["active"])
            try:
                time.sleep(0.05)
            finally:
                with lock:
                    state["active"] -= 1
            spec = registry.spec("save_trip")
            assert spec is not None
            return spec.output_model.model_validate(
                {
                    "status": "SUCCESS",
                    "data": {"trip_id": str(payload.trip_id), "revision": payload.revision},
                    "error": None,
                    "missing_fields": [],
                    "degraded": False,
                }
            )

        registry.override("save_trip", available=True, mode=ToolMode.WRITE, handler=save_handler)
        trip_a = uuid.uuid4()
        trip_b = uuid.uuid4()
        agent_context = context(
            state_revision=1,
            allowed_trip_ids=frozenset({trip_a, trip_b}),
            trip_revisions={trip_a: 1, trip_b: 1},
        )
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id="save_a",
                    tool="save_trip",
                    params={"trip_id": str(trip_a), "revision": 1, "title": "计划A"},
                ),
                TaskDefinition(
                    task_id="save_b",
                    tool="save_trip",
                    params={"trip_id": str(trip_b), "revision": 1, "title": "计划B"},
                ),
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry, max_read_concurrency=4)
        _conversation_id, run_id = seed_run(database)
        outcome = run_async(
            scheduler.execute(
                run_id,
                graph,
                agent_context,
                emit=lambda event_type, payload: emitted.append((event_type, payload)),
                cancel_event=asyncio.Event(),
            )
        )
        assert [item.status for item in outcome.outcomes] == ["COMPLETED", "COMPLETED"]
        assert state["calls"] == 2
        assert state["peak"] == 1
        # 写任务 started 与 completed 不交叠。
        kinds = [kind for kind, _ in emitted]
        assert kinds == [
            "task.started",
            "task.completed",
            "task.started",
            "task.completed",
        ]
    finally:
        database.dispose()


def test_dependency_output_binding_revalidates_and_rejects_bad_binding(
    settings: Settings,
) -> None:
    database, registry = database_registry(settings)
    try:
        upstream_output = search_output()
        candidate_id = str(upstream_output.data.items[0].candidate_id)  # type: ignore[union-attr]
        registry.override("search_trains", handler=lambda payload, _context: upstream_output)
        received: list[CheckAvailabilityInput] = []

        def availability(payload: CheckAvailabilityInput, _context: AgentContext) -> Any:
            received.append(payload)
            return CheckAvailabilityOutput(
                status=ToolStatus.SUCCESS,
                data=AvailabilityData(
                    candidate_id=payload.candidate_id,
                    train_number="G1001",
                    seat_type=SeatType.SECOND_CLASS,
                    seat_type_name="二等座",
                    passenger_count=payload.passenger_count,
                    price_fen=37100,
                    remaining=5,
                    availability=AvailabilityStatus.AVAILABLE,
                    source=DataSource.LOCAL_SIMULATED,
                    queried_at=FIXED_NOW,
                ),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        registry.override("check_availability", handler=availability)
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id="search_a",
                    tool="search_trains",
                    params=search_params(),
                ),
                TaskDefinition(
                    task_id="check_a",
                    tool="check_availability",
                    params={
                        "candidate_id": "${outputs.search_a.data.items.0.candidate_id}",
                        "seat_type": "SECOND_CLASS",
                        "passenger_count": 1,
                    },
                    depends_on=["search_a"],
                ),
                TaskDefinition(
                    task_id="check_bad_type",
                    tool="check_availability",
                    params={
                        "candidate_id": "${outputs.search_a.data.departure_date}",
                        "seat_type": "SECOND_CLASS",
                        "passenger_count": 1,
                    },
                    depends_on=["search_a"],
                ),
                TaskDefinition(
                    task_id="after_bad",
                    tool="search_trains",
                    params=search_params(),
                    depends_on=["check_bad_type"],
                ),
                TaskDefinition(
                    task_id="independent",
                    tool="search_trains",
                    params=search_params("2026-12-26"),
                ),
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry)
        _conversation_id, run_id = seed_run(database)
        outcome = run_async(
            scheduler.execute(
                run_id,
                graph,
                context(),
                emit=lambda event_type, payload: emitted.append((event_type, payload)),
                cancel_event=asyncio.Event(),
            )
        )
        by_id = {item.task.task_id: item for item in outcome.outcomes}
        assert by_id["search_a"].status == "COMPLETED"
        assert by_id["check_a"].status == "COMPLETED"
        assert received and str(received[0].candidate_id) == candidate_id
        assert by_id["check_bad_type"].status == "FAILED"
        assert by_id["check_bad_type"].error is not None
        assert by_id["check_bad_type"].error.code == "INVALID_PARAMS"
        assert by_id["after_bad"].status == "SKIPPED"
        assert by_id["after_bad"].blocked_by == ("check_bad_type",)
        assert by_id["independent"].status == "COMPLETED"
        assert len(received) == 1
        failed_event = next(
            payload
            for kind, payload in emitted
            if kind == "task.failed" and payload["task_id"] == "check_bad_type"
        )
        assert failed_event["error"]["code"] == "INVALID_PARAMS"
        assert failed_event["tool"] == "check_availability"
    finally:
        database.dispose()
