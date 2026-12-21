"""加载本轮模型上下文：按分支版本链或线性历史截取到当前用户消息。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import literal_column, select

from app.agent.model import ChatMessage
from app.conversation.branching import (
    find_version_path,
    load_branch_layout,
    write_guard_run_ids,
)
from app.conversation.models import AgentRun, ConversationState, Message
from app.core.time import to_utc
from app.database.session import Database

USER_ROLE = "user"
ASSISTANT_ROLE = "assistant"


@dataclass(frozen=True)
class RunContext:
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    messages: tuple[ChatMessage, ...]
    created_at: datetime
    state_revision: int
    allow_write_tools: bool = True


def _assistant_client_id(run_id: uuid.UUID) -> str:
    return f"assistant:{run_id}"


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
        state_row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        focus = dict(state_row.focus or {}) if state_row is not None else {}
        state_revision = state_row.revision if state_row is not None else 1
        layout = load_branch_layout(focus)
        chain = find_version_path(layout, run_id=run.id) if layout is not None else None
        rows_by_id = {row.id: row for row in rows}
        current = rows_by_id.get(message_id)
        if current is None:
            return None
        guarded_run_ids = write_guard_run_ids(focus)
        if chain is not None:
            target_version = chain[-1]
            allow_write_tools = (
                target_version.origin == "message"
                and str(run.id) not in guarded_run_ids
            )
            by_client_id = {row.client_message_id: row for row in rows}
            branch_messages: list[ChatMessage] = []
            for version in chain:
                user_row = rows_by_id.get(version.user_message_id)
                if (
                    user_row is not None
                    and user_row.role == USER_ROLE
                    and user_row.content.strip()
                ):
                    branch_messages.append(
                        ChatMessage(role=user_row.role, content=user_row.content)
                    )
                if version.run_id == run.id:
                    continue
                assistant_row = None
                if version.run_id is not None:
                    assistant_row = by_client_id.get(
                        _assistant_client_id(version.run_id)
                    )
                if assistant_row is None and version.assistant_message_id is not None:
                    assistant_row = rows_by_id.get(version.assistant_message_id)
                if (
                    assistant_row is not None
                    and assistant_row.role == ASSISTANT_ROLE
                    and assistant_row.content.strip()
                ):
                    branch_messages.append(
                        ChatMessage(
                            role=assistant_row.role, content=assistant_row.content
                        )
                    )
            messages = tuple(branch_messages)
        else:
            allow_write_tools = str(run.id) not in guarded_run_ids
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
        created_at = to_utc(current.created_at)
        state_revision_value = int(state_revision) if state_revision is not None else 1
    return RunContext(
        conversation_id=conversation_id,
        message_id=message_id,
        messages=messages,
        created_at=created_at,
        state_revision=state_revision_value,
        allow_write_tools=allow_write_tools,
    )


__all__ = ["RunContext", "load_context"]
