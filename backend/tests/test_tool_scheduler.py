from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.agent.execution_store import list_tool_executions
from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import (
    AgentContext,
    ToolMode,
    ToolRegistry,
    create_tool_registry,
)
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_schemas import (
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTripOutput,
    SaveTripInput,
)
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.enums import AvailabilityStatus, DataSource, SeatType, ToolStatus, TrainType
from app.railway.schemas import (
    AvailabilityData,
    SearchTrainsData,
    SearchTrainsOutput,
    StationInfo,
    ToolError,
    Train,
)

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _database_registry(settings: Settings) -> tuple[Database, ToolRegistry]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    registry = create_tool_registry(
        database, clock=lambda: FIXED_NOW, settings=settings
    )
    return database, registry


def _context(**overrides: Any) -> AgentContext:
    values: dict[str, Any] = {
        "run_id": uuid.uuid4(),
        "conversation_id": uuid.uuid4(),
        "state_revision": 1,
    }
    values.update(overrides)
    return AgentContext(**values)


def _seed_run(database: Database) -> tuple[uuid.UUID, uuid.UUID]:
    from app.conversation.models import AgentRun, Conversation, Message

    conversation_id = uuid.uuid4()
    message_id = uuid.uuid4()
    run_id = uuid.uuid4()
    now = datetime.now(UTC)
    with database.session() as session:
        session.add(
            Conversation(id=conversation_id, title="调度测试", created_at=now, updated_at=now)
        )
        session.flush()
        session.add(
            Message(
                id=message_id,
                conversation_id=conversation_id,
                client_message_id="m-1",
                role="user",
                content="查询",
                citations=[],
                status="COMPLETED",
                feedback=None,
                created_at=now,
            )
        )
        session.flush()
        session.add(
            AgentRun(
                id=run_id,
                conversation_id=conversation_id,
                message_id=message_id,
                status="RUNNING",
                started_at=now,
                finished_at=None,
                last_sequence=0,
                token_usage=None,
                error_code=None,
            )
        )
    return conversation_id, run_id


def _search_params(date: str = "2026-12-25") -> dict[str, Any]:
    return {
        "origin": "武汉",
        "destination": "上海",
        "departure_date": date,
        "passenger_count": 1,
    }


def _search_output() -> SearchTrainsOutput:
    origin = StationInfo(id=uuid.uuid4(), station_code="WHN", name="武汉", city="武汉")
    destination = StationInfo(id=uuid.uuid4(), station_code="SHH", name="上海", city="上海")
    train = Train(
        candidate_id=uuid.uuid4(),
        train_number="G1001",
        train_type=TrainType.G,
        train_type_name="高铁",
        origin_station=origin,
        destination_station=destination,
        departure_at=datetime(2026, 12, 25, 8, 0, tzinfo=UTC),
        arrival_at=datetime(2026, 12, 25, 12, 0, tzinfo=UTC),
        duration_minutes=240,
        seats=[],
        source=DataSource.LOCAL_SIMULATED,
        queried_at=FIXED_NOW,
    )
    return SearchTrainsOutput(
        status=ToolStatus.SUCCESS,
        data=SearchTrainsData(
            departure_date="2026-12-25",
            passenger_count=1,
            items=[train],
            location_candidates=[],
            source=DataSource.LOCAL_SIMULATED,
            queried_at=FIXED_NOW,
        ),
        error=None,
        missing_fields=[],
        degraded=False,
    )


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_read_tasks_use_bounded_concurrency_and_worker_threads(settings: Settings) -> None:
    database, registry = _database_registry(settings)
    try:
        main_thread = threading.get_ident()
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}
        barrier = threading.Barrier(2, timeout=3.0)
        observed_threads: set[int] = set()
        dates: list[str] = []

        def slow_search(payload: Any, _context: AgentContext) -> SearchTrainsOutput:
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
            return _search_output()

        registry.override("search_trains", handler=slow_search)
        tasks = [
            TaskDefinition(
                task_id=f"search_{index}",
                tool="search_trains",
                params=_search_params(f"2026-12-{21 + index}"),
            )
            for index in range(4)
        ]
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry, max_read_concurrency=2)
        _conversation_id, run_id = _seed_run(database)
        outcome = _run(
            scheduler.execute(
                run_id,
                TaskGraph(tasks=tasks),
                _context(),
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
            if kind in {"task.completed", "task.failed"}:
                assert isinstance(payload["duration_ms"], (int, float))
            if kind == "task.started":
                assert set(payload) >= {"task_id", "tool", "display_text", "depends_on"}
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
    database, registry = _database_registry(settings)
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
        context = _context(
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
        _conversation_id, run_id = _seed_run(database)
        outcome = _run(
            scheduler.execute(
                run_id,
                graph,
                context,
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
    database, registry = _database_registry(settings)
    try:
        upstream_output = _search_output()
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
                    params=_search_params(),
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
                    params=_search_params(),
                    depends_on=["check_bad_type"],
                ),
                TaskDefinition(
                    task_id="independent",
                    tool="search_trains",
                    params=_search_params("2026-12-26"),
                ),
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry)
        _conversation_id, run_id = _seed_run(database)
        outcome = _run(
            scheduler.execute(
                run_id,
                graph,
                _context(),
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


def test_partial_failure_skips_only_dependents_and_keeps_independent_results(
    settings: Settings,
) -> None:
    database, registry = _database_registry(settings)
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
            return _search_output()

        registry.override("search_trains", handler=successful_search)
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id="fail_search",
                    tool="search_trains",
                    params=_search_params("2026-12-25"),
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
                    params=_search_params("2026-12-27"),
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
                    params=_search_params("2026-12-26"),
                ),
            ]
        )
        scheduler = ToolScheduler(database, registry)
        _conversation_id, run_id = _seed_run(database)
        outcome = _run(
            scheduler.execute(
                run_id,
                graph,
                _context(),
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
        assert by_id["independent_ok"].status == "COMPLETED"
        assert by_id["independent_ok"].result is not None

        failed_events = {
            payload["task_id"]: payload
            for kind, payload in emitted
            if kind == "task.failed"
        }
        assert failed_events["fail_search"]["error"]["code"] == "QUERY_FAILED"
        assert failed_events["explode"]["error"]["code"] == "TOOL_EXECUTION_FAILED"
        skipped_event = next(
            payload for kind, payload in emitted if kind == "task.skipped"
        )
        assert skipped_event["task_id"] == "dependent"
        assert skipped_event["tool"] == "check_availability"
        assert skipped_event["display_text"]
        assert skipped_event["error"]["code"] == "DEPENDENCY_FAILED"
        assert skipped_event["blocked_by"] == ["fail_search"]
        assert secret not in str(emitted)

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
            assert secret not in str(summary)
            assert "private" not in str(summary)
    finally:
        database.dispose()


def test_cancel_stops_dispatch_and_late_result_cannot_overwrite_state(settings: Settings) -> None:
    database, registry = _database_registry(settings)
    try:
        release = threading.Event()
        handler_started = threading.Event()
        calls = {"count": 0}

        def slow_search(payload: Any, _context: AgentContext) -> SearchTrainsOutput:
            calls["count"] += 1
            handler_started.set()
            release.wait(timeout=3)
            return _search_output()

        registry.override("search_trains", handler=slow_search)
        graph = TaskGraph(
            tasks=[
                TaskDefinition(
                    task_id=f"search_{index}",
                    tool="search_trains",
                    params=_search_params(f"2026-12-{21 + index}"),
                )
                for index in range(3)
            ]
        )
        emitted: list[tuple[str, dict[str, Any]]] = []

        async def scenario() -> Any:
            scheduler = ToolScheduler(database, registry, max_read_concurrency=1)
            _conversation_id, run_id = _seed_run(database)
            cancel_event = asyncio.Event()
            execution = asyncio.create_task(
                scheduler.execute(
                    run_id,
                    graph,
                    _context(),
                    emit=lambda event_type, payload: emitted.append((event_type, payload)),
                    cancel_event=cancel_event,
                )
            )
            assert await asyncio.to_thread(handler_started.wait, 3)
            cancel_event.set()
            outcome = await asyncio.wait_for(execution, timeout=3)
            return run_id, outcome

        run_id, outcome = _run(scenario())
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
        records_before = list_tool_executions(database, run_id)
        assert [record.task_id for record in records_before] == ["search_0"]
        assert records_before[0].status == "CANCELLED"
        assert records_before[0].started_at is not None
        assert records_before[0].finished_at is not None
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


def test_execution_store_enforces_unique_task_per_run_and_redacted_summary(
    settings: Settings,
) -> None:
    import pytest
    from sqlalchemy.exc import IntegrityError

    from app.agent.execution_store import (
        RedactedSummary,
        finish_task_execution,
        start_task_execution,
    )

    database, _registry = _database_registry(settings)
    try:
        # 先创建最小会话/消息/执行记录以满足外键。
        conversation_id = uuid.uuid4()
        message_id = uuid.uuid4()
        run_id = uuid.uuid4()
        now = datetime.now(UTC)
        from app.conversation.models import AgentRun, Conversation, Message

        with database.session() as session:
            session.add(
                Conversation(id=conversation_id, title="轨迹", created_at=now, updated_at=now)
            )
            session.flush()
            session.add(
                Message(
                    id=message_id,
                    conversation_id=conversation_id,
                    client_message_id="m-1",
                    role="user",
                    content="查询",
                    citations=[],
                    status="COMPLETED",
                    feedback=None,
                    created_at=now,
                )
            )
            session.flush()
            session.add(
                AgentRun(
                    id=run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    status="RUNNING",
                    started_at=now,
                    finished_at=None,
                    last_sequence=0,
                    token_usage=None,
                    error_code=None,
                )
            )
        task = TaskDefinition(
            task_id="search_0", tool="search_trains", params=_search_params()
        )
        assert start_task_execution(database, run_id, task)
        assert not start_task_execution(database, run_id, task)
        summary = RedactedSummary(
            status="COMPLETED",
            duration_ms=12.5,
            result_status="SUCCESS",
            item_count=4,
            degraded=False,
        )
        assert finish_task_execution(database, run_id, "search_0", summary)
        records = list_tool_executions(database, run_id)
        assert len(records) == 1
        record = records[0]
        assert record.run_id == run_id
        assert record.task_id == "search_0"
        assert record.tool_name == "search_trains"
        assert record.depends_on == []
        assert record.status == "COMPLETED"
        assert record.started_at is not None
        assert record.finished_at is not None
        assert record.started_at <= record.finished_at
        assert record.redacted_summary == {
            "status": "COMPLETED",
            "duration_ms": 12.5,
            "result_status": "SUCCESS",
            "item_count": 4,
            "error_code": None,
            "degraded": False,
            "missing_fields": [],
            "blocked_by": [],
        }
        with pytest.raises(IntegrityError):
            with database.session() as session:
                session.add(
                    ToolExecution(
                        id=uuid.uuid4(),
                        run_id=run_id,
                        task_id="search_0",
                        tool_name="search_trains",
                        depends_on=[],
                        status="RUNNING",
                    )
                )
    finally:
        database.dispose()
