from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from app.agent.model import ChatMessage
from app.conversation.models import AgentRun, Conversation, ConversationState, Message
from app.conversation.state import update_conversation_state
from app.core.time import to_utc, utc_now
from app.database.session import Database

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
ASSISTANT_ROLE = "assistant"
USER_ROLE = "user"
TASK_PENDING_STATUSES = ("PENDING", "RUNNING")


@dataclass(frozen=True)
class RunRecord:
    id: uuid.UUID
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    status: str
    started_at: datetime
    finished_at: datetime | None
    last_sequence: int
    token_usage: dict[str, object] | None
    error_code: str | None


@dataclass(frozen=True)
class RunDetail:
    run: RunRecord
    assistant_message_id: uuid.UUID | None
    assistant_citations: list[object]


@dataclass(frozen=True)
class RunContext:
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    messages: tuple[ChatMessage, ...]
    created_at: datetime
    state_revision: int


def assistant_client_message_id(run_id: uuid.UUID) -> str:
    return f"assistant:{run_id}"


def assistant_message_id(run_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"railmind:assistant:{run_id}")


def _run_record(row: AgentRun) -> RunRecord:
    usage = dict(row.token_usage) if isinstance(row.token_usage, dict) else None
    return RunRecord(
        id=row.id,
        conversation_id=row.conversation_id,
        message_id=row.message_id,
        status=row.status,
        started_at=to_utc(row.started_at),
        finished_at=to_utc(row.finished_at) if row.finished_at is not None else None,
        last_sequence=row.last_sequence,
        token_usage=usage,
        error_code=row.error_code,
    )


def get_run_record(database: Database, run_id: uuid.UUID) -> RunRecord | None:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        return _run_record(row) if row is not None else None


def get_run_detail(database: Database, run_id: uuid.UUID) -> RunDetail | None:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return None
        assistant = session.scalar(
            select(Message).where(
                Message.conversation_id == row.conversation_id,
                Message.client_message_id == assistant_client_message_id(run_id),
            )
        )
        return RunDetail(
            run=_run_record(row),
            assistant_message_id=assistant.id if assistant is not None else None,
            assistant_citations=list(assistant.citations or []) if assistant is not None else [],
        )


def load_context(database: Database, run_id: uuid.UUID) -> RunContext | None:
    with database.session() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        rows = list(
            session.scalars(
                select(Message)
                .where(Message.conversation_id == run.conversation_id)
                .order_by(Message.created_at.asc(), literal_column("messages.rowid").asc())
            )
        )
        conversation_id = run.conversation_id
        message_id = run.message_id
        current_index = next(
            (index for index, row in enumerate(rows) if row.id == message_id),
            None,
        )
        if current_index is None:
            return None
        messages = tuple(
            ChatMessage(role=row.role, content=row.content)
            for row in rows[: current_index + 1]
            if row.role in (USER_ROLE, ASSISTANT_ROLE) and row.content.strip()
        )
        current = rows[current_index]
        created_at = to_utc(current.created_at)
        state_revision = session.scalar(
            select(ConversationState.revision).where(
                ConversationState.conversation_id == conversation_id
            )
        )
    return RunContext(
        conversation_id=conversation_id,
        message_id=message_id,
        messages=messages,
        created_at=created_at,
        state_revision=int(state_revision) if state_revision is not None else 1,
    )


def mark_running(database: Database, run_id: uuid.UUID) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.status = "RUNNING"
        return True


def update_last_sequence(database: Database, run_id: uuid.UUID, sequence: int) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.last_sequence = sequence
        return True


def _save_semantic_focus(
    session: Session,
    conversation_id: uuid.UUID,
    semantic_snapshot: dict[str, object],
) -> None:
    row = session.scalar(
        select(ConversationState).where(ConversationState.conversation_id == conversation_id)
    )
    if row is None:
        return
    focus = dict(row.focus or {})
    focus["last_semantic_parse"] = semantic_snapshot
    update_conversation_state(session, conversation_id, focus=focus)


def persist_assistant_message(
    database: Database,
    run_id: uuid.UUID,
    *,
    content: str,
    status: str,
    citations: Sequence[object] = (),
    semantic_snapshot: dict[str, object] | None = None,
) -> uuid.UUID | None:
    if not content.strip():
        return None
    with database.session() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        client_message_id = assistant_client_message_id(run_id)
        existing = session.scalar(
            select(Message).where(
                Message.conversation_id == run.conversation_id,
                Message.client_message_id == client_message_id,
            )
        )
        now = utc_now()
        if existing is not None:
            existing.content = content
            existing.status = status
            existing.citations = list(citations)
            if semantic_snapshot is not None:
                _save_semantic_focus(session, run.conversation_id, semantic_snapshot)
            return existing.id
        message = Message(
            id=assistant_message_id(run_id),
            conversation_id=run.conversation_id,
            client_message_id=client_message_id,
            role=ASSISTANT_ROLE,
            content=content,
            citations=list(citations),
            status=status,
            feedback=None,
            created_at=now,
        )
        session.add(message)
        conversation = session.get(Conversation, run.conversation_id)
        if conversation is not None:
            conversation.updated_at = now
        session.flush()
        if semantic_snapshot is not None:
            _save_semantic_focus(session, run.conversation_id, semantic_snapshot)
        return message.id


def finalize_run(
    database: Database,
    run_id: uuid.UUID,
    *,
    status: str,
    error_code: str | None,
    token_usage: dict[str, object] | None,
    last_sequence: int,
) -> bool:
    with database.session() as session:
        row = session.get(AgentRun, run_id)
        if row is None:
            return False
        row.status = status
        row.error_code = error_code
        row.token_usage = token_usage
        row.last_sequence = last_sequence
        row.finished_at = utc_now()
        return True


def _existing_assistant(
    session: Session,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
) -> Message | None:
    return session.scalar(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_message_id == assistant_client_message_id(run_id),
        )
    )


def recover_interrupted_runs(database: Database) -> int:
    """启动核对：遗留非终态执行不重放写入，只按已有结果收敛状态。"""

    recovered = 0
    with database.session() as session:
        rows = list(
            session.scalars(
                select(AgentRun).where(AgentRun.status.in_(TASK_PENDING_STATUSES))
            )
        )
        now = utc_now()
        for row in rows:
            assistant = _existing_assistant(session, row.conversation_id, row.id)
            if assistant is not None:
                if assistant.status in TERMINAL_STATUSES:
                    derived = assistant.status
                else:
                    derived = "COMPLETED"
                row.status = derived
                if derived == "FAILED":
                    if row.error_code is None:
                        row.error_code = "INTERRUPTED"
                else:
                    row.error_code = None
                row.finished_at = row.finished_at or assistant.created_at
            else:
                row.status = "FAILED"
                row.error_code = "INTERRUPTED"
                row.finished_at = now
            recovered += 1
    return recovered
