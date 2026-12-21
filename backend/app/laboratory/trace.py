"""只读执行追踪：复用已持久化执行记录、脱敏任务轨迹与 run 用量。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from app.agent import repository
from app.agent.execution_store import TaskExecutionRecord, list_tool_executions
from app.agent.tool_registry import display_text_for_tool
from app.conversation.models import AgentRun, Conversation, Message
from app.database.session import Database
from app.laboratory.errors import LaboratoryConversationNotFound, LaboratoryRunNotFound
from app.laboratory.schemas import (
    ConversationTraceResponse,
    TokenUsageView,
    TraceRunView,
    TraceTaskView,
)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def _usage_view(raw: Any) -> TokenUsageView | None:
    if not isinstance(raw, dict):
        return None
    model = raw.get("model")
    return TokenUsageView(
        model=model if isinstance(model, str) else None,
        prompt_tokens=_int_or_none(raw.get("prompt_tokens")),
        completion_tokens=_int_or_none(raw.get("completion_tokens")),
        total_tokens=_int_or_none(raw.get("total_tokens")),
    )


def _duration_ms(started: datetime | None, finished: datetime | None) -> float | None:
    if started is None or finished is None:
        return None
    return round(max(0.0, (finished - started).total_seconds() * 1000.0), 3)


def _summary_duration(summary: dict[str, Any] | None) -> float | None:
    if not isinstance(summary, dict):
        return None
    raw = summary.get("duration_ms")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        return None
    return float(raw)


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str)]


def _display_text(record: TaskExecutionRecord, summary: dict[str, Any]) -> str:
    raw = summary.get("display_text")
    if isinstance(raw, str) and raw.strip():
        return raw
    if record.tool_name == "confirm_pending_operation":
        # 旧数据的确认任务未持久化 display_text，按历史购票确认默认文案回退。
        return "确认模拟购票"
    return display_text_for_tool(record.tool_name)


def _task_view(record: TaskExecutionRecord) -> TraceTaskView:
    summary = record.redacted_summary or {}
    duration = _summary_duration(record.redacted_summary)
    if duration is None:
        duration = _duration_ms(record.started_at, record.finished_at)
    raw_count = summary.get("item_count")
    return TraceTaskView(
        task_id=record.task_id,
        tool=record.tool_name,
        display_text=_display_text(record, summary),
        depends_on=list(record.depends_on),
        status=record.status,
        started_at=record.started_at.isoformat() if record.started_at is not None else None,
        finished_at=record.finished_at.isoformat() if record.finished_at is not None else None,
        duration_ms=duration,
        error_code=(
            summary.get("error_code")
            if isinstance(summary.get("error_code"), str)
            else None
        ),
        error_type=(
            summary.get("error_type")
            if isinstance(summary.get("error_type"), str)
            else None
        ),
        blocked_by=_strings(summary.get("blocked_by")),
        result_status=(
            summary.get("result_status")
            if isinstance(summary.get("result_status"), str)
            else None
        ),
        item_count=(
            raw_count
            if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0
            else None
        ),
        degraded=bool(summary.get("degraded", False)),
        missing_fields=_strings(summary.get("missing_fields")),
        usage=_usage_view(record.usage),
    )


def _select_run(
    session: Session, conversation_id: uuid.UUID, run_id: uuid.UUID | None
) -> AgentRun | None:
    if run_id is not None:
        row = session.get(AgentRun, run_id)
        if row is None or row.conversation_id != conversation_id:
            raise LaboratoryRunNotFound()
        return row
    return session.scalar(
        select(AgentRun)
        .where(AgentRun.conversation_id == conversation_id)
        .order_by(AgentRun.started_at.desc(), literal_column("agent_runs.rowid").desc())
        .limit(1)
    )


def get_conversation_trace(
    database: Database, conversation_id: uuid.UUID, *, run_id: uuid.UUID | None = None
) -> ConversationTraceResponse:
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise LaboratoryConversationNotFound()
        selected = _select_run(session, conversation_id, run_id)
        if selected is None:
            return ConversationTraceResponse(
                conversation_id=str(conversation_id),
                available=False,
                reason="NO_RUNS",
                run=None,
            )
        selected_id = selected.id
        question_row = session.get(Message, selected.message_id)
        question = question_row.content if question_row is not None else None
    record = repository.get_run_record(database, selected_id)
    if record is None:  # pragma: no cover - 并发删除时按不存在处理
        return ConversationTraceResponse(
            conversation_id=str(conversation_id),
            available=False,
            reason="NO_RUNS",
            run=None,
        )
    tasks = [_task_view(item) for item in list_tool_executions(database, selected_id)]
    return ConversationTraceResponse(
        conversation_id=str(conversation_id),
        available=True,
        reason=None,
        run=TraceRunView(
            run_id=str(selected_id),
            question=question[:4000] if isinstance(question, str) else None,
            status=record.status,
            started_at=record.started_at.isoformat(),
            finished_at=(
                record.finished_at.isoformat() if record.finished_at is not None else None
            ),
            duration_ms=_duration_ms(record.started_at, record.finished_at),
            token_usage=_usage_view(record.token_usage),
            error_code=record.error_code,
            tasks=tasks,
        ),
    )


__all__ = [
    "LaboratoryConversationNotFound",
    "LaboratoryRunNotFound",
    "get_conversation_trace",
]
