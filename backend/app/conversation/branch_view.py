"""分支视图数据加载与回答轮次视图组装。"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from app.conversation.branching import (
    BranchGroup,
    BranchLayout,
    BranchVersion,
    iter_active_turns,
)
from app.conversation.message_ids import assistant_client_message_id
from app.conversation.models import AgentRun, Message


@dataclass(frozen=True)
class BranchTurnView:
    turn_id: uuid.UUID
    version_id: uuid.UUID
    version_position: int
    version_count: int
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID | None
    run_id: uuid.UUID | None
    question: str
    answer: str
    assistant_status: str | None
    run_status: str | None
    error_code: str | None
    citations: list[object]
    feedback: str | None
    canvas: dict[str, Any] | None


@dataclass(frozen=True)
class ConversationData:
    messages: list[Message]
    messages_by_id: dict[uuid.UUID, Message]
    messages_by_client_id: dict[str, Message]
    runs_by_id: dict[uuid.UUID, AgentRun]
    runs_by_user_message: dict[uuid.UUID, AgentRun]
    runs_by_client_id: dict[str, AgentRun]

    def linear_pairs(self) -> list[tuple[Message, Message | None]]:
        pairs: list[list[Any]] = []
        for message in self.messages:
            if message.role == "user":
                pairs.append([message, None])
            elif message.role == "assistant" and pairs:
                pairs[-1][1] = message
        return [(item[0], item[1]) for item in pairs]


def load_conversation_data(
    session: Session, conversation_id: uuid.UUID
) -> ConversationData:
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(
                Message.created_at.asc(), literal_column("messages.rowid").asc()
            )
        )
    )
    runs = list(
        session.scalars(
            select(AgentRun)
            .where(AgentRun.conversation_id == conversation_id)
            .order_by(
                AgentRun.started_at.asc(), literal_column("agent_runs.rowid").asc()
            )
        )
    )
    return ConversationData(
        messages=messages,
        messages_by_id={row.id: row for row in messages},
        messages_by_client_id={row.client_message_id: row for row in messages},
        runs_by_id={row.id: row for row in runs},
        runs_by_user_message={row.message_id: row for row in runs},
        runs_by_client_id={assistant_client_message_id(row.id): row for row in runs},
    )


def assistant_for_version(
    data: ConversationData, version: BranchVersion
) -> Message | None:
    if version.run_id is not None:
        assistant = data.messages_by_client_id.get(
            assistant_client_message_id(version.run_id)
        )
        if assistant is not None:
            return assistant
    if version.assistant_message_id is not None:
        return data.messages_by_id.get(version.assistant_message_id)
    return None


def _assemble_view_item(
    *,
    turn_id: uuid.UUID,
    version_id: uuid.UUID,
    version_position: int,
    version_count: int,
    user: Message,
    assistant: Message | None,
    run: AgentRun | None,
    canvas: dict[str, Any] | None,
) -> BranchTurnView:
    return BranchTurnView(
        turn_id=turn_id,
        version_id=version_id,
        version_position=version_position,
        version_count=version_count,
        user_message_id=user.id,
        assistant_message_id=assistant.id if assistant is not None else None,
        run_id=run.id if run is not None else None,
        question=user.content,
        answer=assistant.content if assistant is not None else "",
        assistant_status=assistant.status if assistant is not None else None,
        run_status=run.status if run is not None else None,
        error_code=run.error_code if run is not None else None,
        citations=list(assistant.citations or []) if assistant is not None else [],
        feedback=assistant.feedback if assistant is not None else None,
        canvas=copy.deepcopy(canvas),
    )


def view_item(
    data: ConversationData,
    *,
    group: BranchGroup,
    version: BranchVersion,
    position: int,
) -> BranchTurnView | None:
    user = data.messages_by_id.get(version.user_message_id)
    if user is None:
        return None
    run = data.runs_by_id.get(version.run_id) if version.run_id is not None else None
    return _assemble_view_item(
        turn_id=group.id,
        version_id=version.id,
        version_position=position,
        version_count=len(group.versions),
        user=user,
        assistant=assistant_for_version(data, version),
        run=run,
        canvas=version.canvas,
    )


def view_for_layout(layout: BranchLayout, data: ConversationData) -> list[BranchTurnView]:
    items: list[BranchTurnView] = []
    for group, version in iter_active_turns(layout):
        item = view_item(data, group=group, version=version, position=group.active)
        if item is not None:
            items.append(item)
    return items


def linear_view(data: ConversationData) -> list[BranchTurnView]:
    items: list[BranchTurnView] = []
    for user, assistant in data.linear_pairs():
        run = data.runs_by_user_message.get(user.id)
        if run is None and assistant is not None:
            run = data.runs_by_client_id.get(assistant.client_message_id)
        if assistant is None and run is not None:
            assistant = data.messages_by_client_id.get(
                assistant_client_message_id(run.id)
            )
        items.append(
            _assemble_view_item(
                turn_id=user.id,
                version_id=user.id,
                version_position=0,
                version_count=1,
                user=user,
                assistant=assistant,
                run=run,
                canvas=None,
            )
        )
    return items


__all__ = [
    "BranchTurnView",
    "ConversationData",
    "assistant_for_version",
    "linear_view",
    "load_conversation_data",
    "view_for_layout",
    "view_item",
]
