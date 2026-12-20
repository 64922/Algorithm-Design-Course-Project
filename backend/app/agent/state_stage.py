"""最小状态绑定阶段：只读读取当前会话状态与版本，供工具规划与执行使用。

完整跨轮槽位合并与状态追踪属于 W06 #23；本模块不写入会话状态。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select

from app.conversation.models import ConversationState
from app.database.session import Database


@dataclass(frozen=True)
class ConversationBinding:
    revision: int
    slots: dict[str, object]
    focus: dict[str, object]
    result_refs: list[dict[str, object]]


def load_conversation_binding(
    database: Database,
    conversation_id: uuid.UUID,
    *,
    fallback_revision: int,
) -> ConversationBinding:
    with database.session() as session:
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        if row is None:
            return ConversationBinding(
                revision=fallback_revision, slots={}, focus={}, result_refs=[]
            )
        return ConversationBinding(
            revision=int(row.revision),
            slots=dict(row.slots or {}),
            focus=dict(row.focus or {}),
            result_refs=[
                dict(item) for item in (row.result_refs or []) if isinstance(item, dict)
            ],
        )


__all__ = ["ConversationBinding", "load_conversation_binding"]
