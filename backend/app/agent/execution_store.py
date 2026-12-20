"""tool_executions 轨迹的短事务读写与脱敏摘要校验。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import literal_column, select
from sqlalchemy.exc import IntegrityError

from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition
from app.core.time import to_utc, utc_now
from app.database.session import Database


class RedactedSummary(BaseModel):
    """可持久化的脱敏结果摘要；不包含原始参数、密钥或异常栈。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["COMPLETED", "FAILED", "SKIPPED", "CANCELLED"]
    duration_ms: float | None = None
    result_status: str | None = None
    item_count: int | None = None
    error_code: str | None = None
    degraded: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class TaskExecutionRecord:
    id: uuid.UUID
    run_id: uuid.UUID
    task_id: str
    tool_name: str
    depends_on: list[str]
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    redacted_summary: dict[str, object] | None


def _record(row: ToolExecution) -> TaskExecutionRecord:
    summary = dict(row.redacted_summary) if isinstance(row.redacted_summary, dict) else None
    return TaskExecutionRecord(
        id=row.id,
        run_id=row.run_id,
        task_id=row.task_id,
        tool_name=row.tool_name,
        depends_on=list(row.depends_on or []),
        status=row.status,
        started_at=to_utc(row.started_at) if row.started_at is not None else None,
        finished_at=to_utc(row.finished_at) if row.finished_at is not None else None,
        redacted_summary=summary,
    )


def start_task_execution(database: Database, run_id: uuid.UUID, task: TaskDefinition) -> bool:
    try:
        with database.session() as session:
            session.add(
                ToolExecution(
                    id=uuid.uuid4(),
                    run_id=run_id,
                    task_id=task.task_id,
                    tool_name=task.tool,
                    depends_on=list(task.depends_on),
                    status="RUNNING",
                    started_at=utc_now(),
                    finished_at=None,
                    redacted_summary=None,
                )
            )
        return True
    except IntegrityError:
        return False


def finish_task_execution(
    database: Database,
    run_id: uuid.UUID,
    task_id: str,
    summary: RedactedSummary,
) -> bool:
    validated = summary.model_dump(mode="json")
    with database.session() as session:
        row = session.scalar(
            select(ToolExecution).where(
                ToolExecution.run_id == run_id,
                ToolExecution.task_id == task_id,
            )
        )
        if row is None:
            return False
        row.status = summary.status
        row.finished_at = utc_now()
        row.redacted_summary = validated
        return True


def record_terminal_task_execution(
    database: Database,
    run_id: uuid.UUID,
    *,
    task: TaskDefinition,
    summary: RedactedSummary,
) -> bool:
    validated = summary.model_dump(mode="json")
    with database.session() as session:
        row = session.scalar(
            select(ToolExecution).where(
                ToolExecution.run_id == run_id,
                ToolExecution.task_id == task.task_id,
            )
        )
        if row is not None:
            row.status = summary.status
            row.finished_at = utc_now()
            row.redacted_summary = validated
            return True
        session.add(
            ToolExecution(
                id=uuid.uuid4(),
                run_id=run_id,
                task_id=task.task_id,
                tool_name=task.tool,
                depends_on=list(task.depends_on),
                status=summary.status,
                started_at=None,
                finished_at=utc_now(),
                redacted_summary=validated,
            )
        )
        return True


def list_tool_executions(database: Database, run_id: uuid.UUID) -> list[TaskExecutionRecord]:
    with database.session() as session:
        rows = list(
            session.scalars(
                select(ToolExecution)
                .where(ToolExecution.run_id == run_id)
                .order_by(literal_column("tool_executions.rowid").asc())
            )
        )
        return [_record(row) for row in rows]


__all__ = [
    "RedactedSummary",
    "TaskExecutionRecord",
    "finish_task_execution",
    "list_tool_executions",
    "record_terminal_task_execution",
    "start_task_execution",
]
