"""工具任务结果结构与事件/错误辅助（脱敏、无敏感参数）。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from app.agent.errors import ErrorInfo, error_for
from app.agent.execution_store import (
    RedactedSummary,
    record_terminal_task_execution,
)
from app.agent.task_graph import TaskDefinition, TaskGraphError
from app.agent.tool_registry import ToolSpec
from app.database.session import Database
from app.tool_contract import ToolResult

logger = logging.getLogger("railmind")
EmitCallback = Callable[[str, dict[str, Any]], object]


@dataclass(frozen=True)
class TaskExecutionOutcome:
    task: TaskDefinition
    status: str
    duration_ms: float | None = None
    result: BaseModel | None = None
    error: ErrorInfo | None = None
    blocked_by: tuple[str, ...] = ()
    error_type: str | None = None


@dataclass(frozen=True)
class ToolExecutionOutcome:
    outcomes: tuple[TaskExecutionOutcome, ...]
    cancelled: bool = False


def consume_task_result(task: asyncio.Task[Any]) -> None:
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):
        return


def release(permit: Any) -> None:
    try:
        permit.release()
    except Exception:
        return


def base_payload(task: TaskDefinition, spec: ToolSpec) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "tool": spec.name,
        "display_text": spec.display_text,
        "depends_on": list(task.depends_on),
        "usage": None,
    }


def error_from_tool(output: ToolResult[Any]) -> ErrorInfo:
    raw = output.error
    if raw is not None:
        return ErrorInfo(
            code=raw.code,
            message=raw.message,
            retryable=bool(raw.retryable),
        )
    return error_for("TOOL_EXECUTION_FAILED")


def status_value(output: ToolResult[Any]) -> str:
    return output.status.value


def item_count(output: ToolResult[Any]) -> int | None:
    data = output.data
    if data is None:
        return None
    items = getattr(data, "items", None)
    if isinstance(items, list):
        return len(items)
    feasible = getattr(data, "feasible", None)
    if isinstance(feasible, list):
        return len(feasible)
    return None


def error_from_graph(error: TaskGraphError) -> ErrorInfo:
    info = error_for(error.code)
    return ErrorInfo(
        code=error.code,
        message=error.message or info.message,
        retryable=info.retryable,
    )


def log_task_failure(
    run_id: uuid.UUID,
    task_id: str,
    tool: str,
    error_type: str,
) -> None:
    logger.warning(
        "tool task failed run_id=%s task_id=%s tool=%s error=%s",
        run_id,
        task_id,
        tool,
        error_type,
    )


def emit_skipped(
    database: Database,
    run_id: uuid.UUID,
    task: TaskDefinition,
    spec: ToolSpec,
    blocked_by: tuple[str, ...],
    emit: EmitCallback,
) -> None:
    error = error_for("DEPENDENCY_FAILED")
    payload = {
        **base_payload(task, spec),
        "blocked_by": list(blocked_by),
        "error": error.to_payload(),
    }
    emit("task.skipped", payload)
    summary = RedactedSummary(
        status="SKIPPED",
        error_code=error.code,
        blocked_by=list(blocked_by),
    )
    record_terminal_task_execution(
        database, run_id, task=task, summary=summary
    )


def emit_failed_before_dispatch(
    database: Database,
    run_id: uuid.UUID,
    task: TaskDefinition,
    spec: ToolSpec,
    error: TaskGraphError,
    emit: EmitCallback,
) -> None:
    payload = {
        **base_payload(task, spec),
        "error": error.to_error_payload(),
    }
    emit("task.failed", payload)
    summary = RedactedSummary(status="FAILED", error_code=error.code)
    record_terminal_task_execution(
        database, run_id, task=task, summary=summary
    )


def emit_unexpected_failure(
    database: Database,
    run_id: uuid.UUID,
    task: TaskDefinition,
    spec: ToolSpec,
    error: ErrorInfo,
    error_type: str,
    emit: EmitCallback,
) -> None:
    emit(
        "task.failed",
        {
            **base_payload(task, spec),
            "error": error.to_payload(),
            "error_type": error_type,
        },
    )
    record_terminal_task_execution(
        database,
        run_id,
        task=task,
        summary=RedactedSummary(
            status="FAILED", error_code=error.code, error_type=error_type
        ),
    )


__all__ = [
    "EmitCallback",
    "TaskExecutionOutcome",
    "ToolExecutionOutcome",
    "base_payload",
    "consume_task_result",
    "emit_failed_before_dispatch",
    "emit_skipped",
    "emit_unexpected_failure",
    "error_from_graph",
    "error_from_tool",
    "item_count",
    "log_task_failure",
    "release",
    "status_value",
]
