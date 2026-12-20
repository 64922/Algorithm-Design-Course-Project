from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, date, datetime
from typing import Any

from planning_support import city_location, make_leg, make_passengers, make_plan, make_segment
from run_support import capture_railmind_logs
from scheduler_test_support import (
    context,
    database_registry,
    run_async,
    search_output,
    search_params,
    seed_run,
)
from sqlalchemy import select

from app.agent.execution_store import list_tool_executions
from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import AgentContext
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_schemas import GetTripOutput, SearchTrainsOutput
from app.core.config import Settings
from app.railway.enums import ToolStatus
from app.railway.schemas import ToolError


def test_scheduler_rejects_cross_type_upstream_id_injection(settings: Settings) -> None:
    database, registry = database_registry(settings)
    try:
        plan = make_plan(
            [
                make_segment(
                    1,
                    city_location("武汉"),
                    city_location("上海"),
                    date(2026, 12, 25),
                    legs=[
                        make_leg(
                            "WHN",
                            "SHH",
                            datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
                            datetime(2026, 12, 25, 5, 0, tzinfo=UTC),
                        )
                    ],
                )
            ],
            passengers=make_passengers(1),
        )
        registry.override(
            "get_trip",
            handler=lambda _payload, _context: GetTripOutput(
                status=ToolStatus.SUCCESS,
                data=plan,
                error=None,
                missing_fields=[],
                degraded=False,
            ),
        )
        availability_calls: list[Any] = []
        registry.override(
            "check_availability",
            handler=lambda payload, _context: availability_calls.append(payload),
        )
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id="trip",
                    tool="get_trip",
                    params={"trip_id": str(plan.id)},
                ),
                TaskDefinition(
                    task_id="injected",
                    tool="check_availability",
                    params={
                        "candidate_id": "${outputs.trip.data.id}",
                        "seat_type": "SECOND_CLASS",
                        "passenger_count": 1,
                    },
                    depends_on=["trip"],
                ),
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []
        _conversation_id, run_id = seed_run(database)
        outcome = run_async(
            ToolScheduler(database, registry).execute(
                run_id,
                graph,
                context(allowed_trip_ids=frozenset({plan.id})),
                emit=lambda event_type, payload: emitted.append((event_type, payload)),
                cancel_event=asyncio.Event(),
            )
        )
        by_id = {item.task.task_id: item for item in outcome.outcomes}
        assert by_id["trip"].status == "COMPLETED"
        assert by_id["injected"].status == "FAILED"
        assert by_id["injected"].error is not None
        assert by_id["injected"].error.code == "UNAUTHORIZED_OBJECT"
        assert availability_calls == []
        failed_event = next(
            payload
            for kind, payload in emitted
            if kind == "task.failed" and payload["task_id"] == "injected"
        )
        assert failed_event["error"]["code"] == "UNAUTHORIZED_OBJECT"
        records = list_tool_executions(database, run_id)
        by_task = {record.task_id: record for record in records}
        assert by_task["injected"].status == "FAILED"
        assert by_task["injected"].redacted_summary is not None
        assert by_task["injected"].redacted_summary["error_code"] == "UNAUTHORIZED_OBJECT"
    finally:
        database.dispose()


def test_partial_failure_skips_only_dependents_and_keeps_independent_results(
    settings: Settings,
) -> None:
    database, registry = database_registry(settings)
    try:
        secret = "sk-secret-not-leak C:\\private\\tool.py"

        def failing_search(_payload: Any, _context: AgentContext) -> SearchTrainsOutput:
            return SearchTrainsOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=ToolError(
                    code="QUERY_FAILED",
                    message="铁路查询处理失败，请稍后重试",
                    retryable=False,
                ),
                missing_fields=[],
                degraded=False,
            )

        def exploding(_payload: Any, _context: AgentContext) -> Any:
            raise RuntimeError(secret)

        registry.override("search_trains", handler=failing_search)
        registry.override("resolve_station", handler=exploding)
        emitted: list[tuple[str, dict[str, Any]]] = []

        def successful_search(payload: Any, _context: AgentContext) -> SearchTrainsOutput:
            if payload.departure_date.isoformat() == "2026-12-25":
                return failing_search(payload, _context)
            return search_output()

        registry.override("search_trains", handler=successful_search)
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id="fail_search",
                    tool="search_trains",
                    params=search_params("2026-12-25"),
                ),
                TaskDefinition(
                    task_id="dependent",
                    tool="check_availability",
                    params={
                        "candidate_id": "${outputs.fail_search.data.items.0.candidate_id}",
                        "seat_type": "SECOND_CLASS",
                        "passenger_count": 1,
                    },
                    depends_on=["fail_search"],
                ),
                TaskDefinition(
                    task_id="then_skipped",
                    tool="search_trains",
                    params=search_params("2026-12-27"),
                    depends_on=["dependent"],
                ),
                TaskDefinition(
                    task_id="explode",
                    tool="resolve_station",
                    params={"name": "武汉"},
                ),
                TaskDefinition(
                    task_id="independent_ok",
                    tool="search_trains",
                    params=search_params("2026-12-26"),
                ),
            ]
        )
        scheduler = ToolScheduler(database, registry)
        _conversation_id, run_id = seed_run(database)
        with capture_railmind_logs() as logs:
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
        assert by_id["fail_search"].status == "FAILED"
        assert by_id["fail_search"].error is not None
        assert by_id["fail_search"].error.code == "QUERY_FAILED"
        assert by_id["dependent"].status == "SKIPPED"
        assert by_id["dependent"].blocked_by == ("fail_search",)
        assert by_id["then_skipped"].status == "SKIPPED"
        assert by_id["explode"].status == "FAILED"
        assert by_id["explode"].error is not None
        assert by_id["explode"].error.code == "TOOL_EXECUTION_FAILED"
        assert by_id["explode"].error_type == "RuntimeError"
        assert by_id["independent_ok"].status == "COMPLETED"
        assert by_id["independent_ok"].result is not None

        failed_events = {
            payload["task_id"]: payload
            for kind, payload in emitted
            if kind == "task.failed"
        }
        assert failed_events["fail_search"]["error"]["code"] == "QUERY_FAILED"
        assert failed_events["explode"]["error"]["code"] == "TOOL_EXECUTION_FAILED"
        assert failed_events["explode"]["error_type"] == "RuntimeError"
        skipped_event = next(
            payload for kind, payload in emitted if kind == "task.skipped"
        )
        assert skipped_event["task_id"] == "dependent"
        assert skipped_event["tool"] == "check_availability"
        assert skipped_event["display_text"]
        assert skipped_event["error"]["code"] == "DEPENDENCY_FAILED"
        assert skipped_event["blocked_by"] == ["fail_search"]
        assert secret not in str(emitted)
        assert any("task_id=explode" in message for message in logs)
        assert any("RuntimeError" in message for message in logs)
        assert all(secret not in message for message in logs)

        records = list_tool_executions(database, run_id)
        by_task = {record.task_id: record for record in records}
        assert by_task["fail_search"].status == "FAILED"
        assert by_task["dependent"].status == "SKIPPED"
        assert by_task["then_skipped"].status == "SKIPPED"
        assert by_task["explode"].status == "FAILED"
        assert by_task["independent_ok"].status == "COMPLETED"
        for record in records:
            assert isinstance(record.depends_on, list)
            assert record.tool_name
            summary = record.redacted_summary
            assert summary is not None
            assert "params" not in summary
            assert summary["usage"] is None
            assert secret not in str(summary)
            assert "private" not in str(summary)
        explode_summary = by_task["explode"].redacted_summary
        assert explode_summary is not None
        assert explode_summary["error_type"] == "RuntimeError"
        assert explode_summary["error_code"] == "TOOL_EXECUTION_FAILED"
    finally:
        database.dispose()


def test_cancel_stops_dispatch_and_late_result_cannot_overwrite_state(
    settings: Settings,
) -> None:
    database, registry = database_registry(settings)
    try:
        release = threading.Event()
        handler_started = threading.Event()
        calls = {"count": 0}

        def slow_search(payload: Any, _context: AgentContext) -> SearchTrainsOutput:
            calls["count"] += 1
            handler_started.set()
            release.wait(timeout=3)
            return search_output()

        registry.override("search_trains", handler=slow_search)
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id=f"search_{index}",
                    tool="search_trains",
                    params=search_params(f"2026-12-{21 + index}"),
                )
                for index in range(3)
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []

        async def scenario() -> Any:
            scheduler = ToolScheduler(database, registry, max_read_concurrency=1)
            _conversation_id, run_id = seed_run(database)
            cancel_event = asyncio.Event()
            execution = asyncio.create_task(
                scheduler.execute(
                    run_id,
                    graph,
                    context(),
                    emit=lambda event_type, payload: emitted.append((event_type, payload)),
                    cancel_event=cancel_event,
                )
            )
            assert await asyncio.to_thread(handler_started.wait, 3)
            cancel_event.set()
            outcome = await asyncio.wait_for(execution, timeout=3)
            return run_id, outcome

        run_id, outcome = run_async(scenario())
        started = [payload["task_id"] for kind, payload in emitted if kind == "task.started"]
        assert started == ["search_0"]
        assert outcome.cancelled is True
        assert outcome.outcomes[0].status == "CANCELLED"
        assert calls["count"] == 1
        assert any(
            kind == "task.cancelled" and payload["task_id"] == "search_0"
            for kind, payload in emitted
        )
        assert not any(
            kind == "task.started" and payload["task_id"] in {"search_1", "search_2"}
            for kind, payload in emitted
        )
        # 等待信号量尚未开始的任务按“停止后不再派发”保持未派发（无事件/记录）。
        records_before = list_tool_executions(database, run_id)
        assert [record.task_id for record in records_before] == ["search_0"]
        assert records_before[0].status == "CANCELLED"
        assert records_before[0].started_at is not None
        assert records_before[0].finished_at is not None
        assert records_before[0].redacted_summary is not None
        assert records_before[0].redacted_summary["usage"] is None
        before_events = list(emitted)

        # 在途线程晚到结果不得新增事件、覆写执行记录或改变状态。
        release.set()
        time.sleep(0.1)
        assert emitted == before_events
        records_after = list_tool_executions(database, run_id)
        assert len(records_after) == 1
        assert records_after[0].status == "CANCELLED"
        assert records_after[0].redacted_summary is not None
        assert records_after[0].redacted_summary.get("status") == "CANCELLED"
        with database.session() as session:
            rows = list(
                session.scalars(
                    select(ToolExecution).where(ToolExecution.run_id == run_id)
                )
            )
            assert len(rows) == 1
            assert rows[0].status == "CANCELLED"
    finally:
        database.dispose()
