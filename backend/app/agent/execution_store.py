"""tool_executions 轨迹的短事务读写与脱敏摘要校验。"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent.models import ToolExecution
from app.agent.task_graph import TaskDefinition
from app.core.time import to_utc, utc_now
from app.database.session import Database

logger = logging.getLogger("railmind")


class RedactedUsage(BaseModel):
    """脱敏 token 用量；未知字段保持 null，绝不补零伪造。"""

    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class RedactedSummary(BaseModel):
    """可持久化的脱敏结果摘要；不包含原始参数、密钥或异常栈。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["COMPLETED", "FAILED", "SKIPPED", "CANCELLED"]
    duration_ms: float | None = None
    result_status: str | None = None
    item_count: int | None = None
    error_code: str | None = None
    error_type: str | None = Field(default=None, max_length=64)
    degraded: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)
    usage: RedactedUsage | None = None
    display_text: str | None = Field(default=None, max_length=64)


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
    usage: dict[str, object] | None = None


@dataclass(frozen=True)
class RunExecutionTrace:
    """同一执行的可核对轨迹：run 实际用量 + 各任务脱敏记录。"""

    run_id: uuid.UUID
    token_usage: dict[str, object] | None
    tasks: tuple[TaskExecutionRecord, ...]


def _record(row: ToolExecution) -> TaskExecutionRecord:
    summary = dict(row.redacted_summary) if isinstance(row.redacted_summary, dict) else None
    raw_usage = summary.get("usage") if summary is not None else None
    usage = dict(raw_usage) if isinstance(raw_usage, dict) else None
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
        usage=usage,
    )


def start_task_execution(
    database: Database,
    run_id: uuid.UUID,
    task: TaskDefinition,
    *,
    display_text: str | None = None,
) -> bool:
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
                    redacted_summary=(
                        {"display_text": display_text}
                        if display_text is not None
                        else None
                    ),
                )
            )
        return True
    except IntegrityError:
        logger.warning(
            "tool execution start conflict run_id=%s task_id=%s tool=%s error=%s",
            run_id,
            task.task_id,
            task.tool,
            "IntegrityError",
        )
        return False


def _validated_summary(summary: RedactedSummary) -> dict[str, object]:
    payload = summary.model_dump(mode="json")
    if summary.display_text is None:
        payload.pop("display_text", None)
    return payload


def _apply_terminal(
    session: Session, row: ToolExecution, summary: RedactedSummary
) -> None:
    row.status = summary.status
    row.finished_at = utc_now()
    row.redacted_summary = _validated_summary(summary)


def _find_row(
    session: Session, run_id: uuid.UUID, task_id: str
) -> ToolExecution | None:
    return session.scalar(
        select(ToolExecution).where(
            ToolExecution.run_id == run_id,
            ToolExecution.task_id == task_id,
        )
    )


def finish_task_execution(
    database: Database,
    run_id: uuid.UUID,
    task_id: str,
    summary: RedactedSummary,
) -> bool:
    with database.session() as session:
        row = _find_row(session, run_id, task_id)
        if row is None:
            return False
        _apply_terminal(session, row, summary)
        return True


def record_terminal_task_execution(
    database: Database,
    run_id: uuid.UUID,
    *,
    task: TaskDefinition,
    summary: RedactedSummary,
) -> bool:
    validated = _validated_summary(summary)
    with database.session() as session:
        row = _find_row(session, run_id, task.task_id)
        if row is not None:
            _apply_terminal(session, row, summary)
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
    "RedactedUsage",
    "RunExecutionTrace",
    "TaskExecutionRecord",
    "finish_task_execution",
    "list_tool_executions",
    "record_terminal_task_execution",
    "start_task_execution",
]
