"""会话领域对外传输对象，隔离 SQLAlchemy 持久化模型与 API 层。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from app.conversation.models import AgentRun, Conversation, Message
from app.conversation.state import ConversationStateData
from app.core.time import to_utc


@dataclass(frozen=True)
class ConversationRecord:
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MessageRecord:
    id: uuid.UUID
    role: str
    content: str
    citations: list[object]
    status: str
    feedback: str | None
    created_at: datetime


@dataclass(frozen=True)
class RunRecord:
    id: uuid.UUID
    status: str


@dataclass(frozen=True)
class MessageSubmission:
    message: MessageRecord
    run: RunRecord


@dataclass(frozen=True)
class ConversationDetail:
    conversation: ConversationRecord
    state: ConversationStateData


def conversation_record(row: Conversation) -> ConversationRecord:
    return ConversationRecord(
        id=row.id,
        title=row.title,
        created_at=to_utc(row.created_at),
        updated_at=to_utc(row.updated_at),
    )


def message_record(row: Message) -> MessageRecord:
    return MessageRecord(
        id=row.id,
        role=row.role,
        content=row.content,
        citations=list(row.citations or []),
        status=row.status,
        feedback=row.feedback,
        created_at=to_utc(row.created_at),
    )


def run_record(row: AgentRun) -> RunRecord:
    return RunRecord(id=row.id, status=row.status)
