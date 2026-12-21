"""在既有会话状态行上读写分支版本树，不新增数据库迁移。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.conversation.branching import (
    MAX_WRITE_GUARD_IDS,
    WRITE_GUARD_FOCUS_KEY,
    BranchGroup,
    BranchLayout,
    BranchVersion,
    append_followup,
    load_branch_layout,
    store_branch_layout,
)
from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state


def _state_row(session: Session, conversation_id: uuid.UUID) -> ConversationState | None:
    return session.scalar(
        select(ConversationState).where(
            ConversationState.conversation_id == conversation_id
        )
    )


def read_focus(session: Session, conversation_id: uuid.UUID) -> dict[str, Any]:
    row = _state_row(session, conversation_id)
    return dict(row.focus or {}) if row is not None else {}


def read_layout(session: Session, conversation_id: uuid.UUID) -> BranchLayout | None:
    return load_branch_layout(read_focus(session, conversation_id))


def write_layout(
    session: Session,
    conversation_id: uuid.UUID,
    layout: BranchLayout,
    *,
    bump_revision: bool = True,
) -> None:
    focus = read_focus(session, conversation_id)
    update_conversation_state(
        session,
        conversation_id,
        focus=store_branch_layout(focus, layout),
        bump_revision=bump_revision,
    )


def add_write_guarded_run(
    session: Session, conversation_id: uuid.UUID, run_id: uuid.UUID
) -> None:
    focus = read_focus(session, conversation_id)
    raw = focus.get(WRITE_GUARD_FOCUS_KEY)
    existing = [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []
    marker = str(run_id)
    if marker not in existing:
        existing.append(marker)
    updated = dict(focus)
    updated[WRITE_GUARD_FOCUS_KEY] = existing[-MAX_WRITE_GUARD_IDS:]
    update_conversation_state(session, conversation_id, focus=updated)


def append_followup_if_branched(
    session: Session,
    conversation_id: uuid.UUID,
    *,
    user_message_id: uuid.UUID,
    run_id: uuid.UUID,
    canvas: dict[str, Any] | None,
) -> bool:
    layout = read_layout(session, conversation_id)
    if layout is None:
        return False
    group = BranchGroup(
        id=uuid.uuid4(),
        active=0,
        versions=[
            BranchVersion(
                id=uuid.uuid4(),
                user_message_id=user_message_id,
                run_id=run_id,
                origin="message",
                canvas=canvas,
            )
        ],
    )
    append_followup(layout, group)
    write_layout(session, conversation_id, layout)
    return True


__all__ = [
    "append_followup_if_branched",
    "read_focus",
    "read_layout",
    "write_layout",
]
