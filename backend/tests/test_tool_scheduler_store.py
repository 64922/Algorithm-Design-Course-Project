from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from run_support import capture_railmind_logs
from scheduler_test_support import (
    context,
    database_registry,
    run_async,
    search_output,
    search_params,
    seed_run,
)
from sqlalchemy.exc import IntegrityError

from app.agent.execution_store import (
    RedactedSummary,
    finish_task_execution,
    list_tool_executions,
    start_task_execution,
)
from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import AgentContext
from app.agent.tool_scheduler import ToolScheduler
from app.core.config import Settings
from app.railway.schemas import SearchTrainsOutput


def test_execution_store_enforces_unique_task_per_run_and_redacted_summary(
    settings: Settings,
) -> None:
    database, _registry = database_registry(settings)
    try:
        conversation_id, run_id = seed_run(database)
        assert conversation_id
        task = TaskDefinition(
            task_id="search_0", tool="search_trains", params=search_params()
        )
        with capture_railmind_logs() as logs:
            assert start_task_execution(database, run_id, task)
            assert not start_task_execution(database, run_id, task)
        assert any("IntegrityError" in message for message in logs)
        assert any("task_id=search_0" in message for message in logs)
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
            "error_type": None,
            "degraded": False,
            "missing_fields": [],
            "blocked_by": [],
            "usage": None,
        }
        assert record.usage is None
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


def test_duplicate_start_record_makes_scheduler_fail_without_running_handler(
    settings: Settings,
) -> None:
    database, registry = database_registry(settings)
    try:
        calls = {"count": 0}

        def handler(_payload: Any, _context: AgentContext) -> SearchTrainsOutput:
            calls["count"] += 1
            return search_output()

        registry.override("search_trains", handler=handler)
        _conversation_id, run_id = seed_run(database)
        task = TaskDefinition(
            task_id="search_0", tool="search_trains", params=search_params()
        )
        assert start_task_execution(database, run_id, task)
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry)
        with capture_railmind_logs() as logs:
            outcome = run_async(
                scheduler.execute(
                    run_id,
                    TaskGraph(tasks=[task]),
                    context(),
                    emit=lambda event_type, payload: emitted.append((event_type, payload)),
                    cancel_event=asyncio.Event(),
                )
            )
        assert calls["count"] == 0
        assert len(outcome.outcomes) == 1
        failed = outcome.outcomes[0]
        assert failed.status == "FAILED"
        assert failed.error is not None
        assert failed.error.code == "TOOL_EXECUTION_FAILED"
        assert failed.error_type == "DuplicateTaskExecution"
        assert any("DuplicateTaskExecution" in message for message in logs)
        assert any(kind == "task.failed" for kind, _payload in emitted)
        assert not any(kind == "task.started" for kind, _payload in emitted)
        records = list_tool_executions(database, run_id)
        assert len(records) == 1
        assert records[0].status == "RUNNING"
    finally:
        database.dispose()


def test_invalid_handler_output_is_recorded_with_diagnostic_type(
    settings: Settings,
) -> None:
    database, registry = database_registry(settings)
    try:
        registry.override("search_trains", handler=lambda _payload, _context: {"bad": True})
        _conversation_id, run_id = seed_run(database)
        task = TaskDefinition(
            task_id="search_0", tool="search_trains", params=search_params()
        )
        emitted: list[tuple[str, dict[str, Any]]] = []
        scheduler = ToolScheduler(database, registry)
        outcome = run_async(
            scheduler.execute(
                run_id,
                TaskGraph(tasks=[task]),
                context(),
                emit=lambda event_type, payload: emitted.append((event_type, payload)),
                cancel_event=asyncio.Event(),
            )
        )
        result = outcome.outcomes[0]
        assert result.status == "FAILED"
        assert result.error is not None
        assert result.error.code == "TOOL_EXECUTION_FAILED"
        assert result.error_type == "INVALID_OUTPUT"
        failed_event = next(
            payload for kind, payload in emitted if kind == "task.failed"
        )
        assert failed_event["error_type"] == "INVALID_OUTPUT"
        records = list_tool_executions(database, run_id)
        assert len(records) == 1
        summary = records[0].redacted_summary
        assert summary is not None
        assert summary["error_type"] == "INVALID_OUTPUT"
        assert summary["usage"] is None
    finally:
        database.dispose()


def test_record_terminal_task_execution_updates_existing_row_without_duplicate(
    settings: Settings,
) -> None:
    from app.agent.execution_store import record_terminal_task_execution

    database, _registry = database_registry(settings)
    try:
        _conversation_id, run_id = seed_run(database)
        task = TaskDefinition(
            task_id="skipped_0", tool="search_trains", params=search_params()
        )
        summary = RedactedSummary(
            status="SKIPPED", error_code="DEPENDENCY_FAILED", blocked_by=["upstream"]
        )
        assert record_terminal_task_execution(
            database, run_id, task=task, summary=summary
        )
        assert record_terminal_task_execution(
            database, run_id, task=task, summary=summary
        )
        records = list_tool_executions(database, run_id)
        assert len(records) == 1
        assert records[0].started_at is None
        assert records[0].finished_at is not None
        assert records[0].status == "SKIPPED"
    finally:
        database.dispose()
