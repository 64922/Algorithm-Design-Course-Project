from __future__ import annotations

import json
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.conversation.errors import ConversationNotFound, StateValidationError
from app.conversation.models import Conversation, ConversationState

_UNSET = object()


class StatePayloadBase(BaseModel):
    """会话状态 JSON 字段的共享校验基类（校验类型与可序列化约束）。"""

    model_config = ConfigDict(extra="forbid")

    focus: dict[str, Any] = Field(default_factory=dict)
    slots: dict[str, Any] = Field(default_factory=dict)
    summary: str | None = None
    result_refs: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("focus", "slots")
    @classmethod
    def _validate_object(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as error:
            raise ValueError("会话状态必须是可序列化的 JSON 对象") from error
        return value

    @field_validator("result_refs")
    @classmethod
    def _validate_refs(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as error:
            raise ValueError("结果引用必须是可序列化的 JSON 列表") from error
        return value

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str | None) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("摘要必须是文本或 null")
        return value


class ConversationStateData(StatePayloadBase):
    """会话私有状态视图，不跨会话共享。"""

    revision: int = Field(default=1, ge=1)


def initialize_conversation_state(
    session: Session, conversation_id: uuid.UUID
) -> ConversationState:
    state = ConversationState(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        focus={},
        slots={},
        summary=None,
        result_refs=[],
        revision=1,
    )
    session.add(state)
    return state


def _to_data(row: ConversationState) -> ConversationStateData:
    return ConversationStateData(
        focus=dict(row.focus or {}),
        slots=dict(row.slots or {}),
        summary=row.summary,
        result_refs=list(row.result_refs or []),
        revision=row.revision,
    )


def read_conversation_state(
    session: Session, conversation_id: uuid.UUID
) -> ConversationStateData | None:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        return None
    row = session.scalar(
        select(ConversationState).where(ConversationState.conversation_id == conversation_id)
    )
    if row is None:
        return None
    return _to_data(row)


def update_conversation_state(
    session: Session,
    conversation_id: uuid.UUID,
    *,
    focus: object = _UNSET,
    slots: object = _UNSET,
    summary: object = _UNSET,
    result_refs: object = _UNSET,
    bump_revision: bool = True,
) -> ConversationStateData:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise ConversationNotFound("会话不存在")
    row = session.scalar(
        select(ConversationState).where(ConversationState.conversation_id == conversation_id)
    )
    if row is None:
        raise ConversationNotFound("会话状态不存在")

    candidate = {
        "focus": row.focus if focus is _UNSET else focus,
        "slots": row.slots if slots is _UNSET else slots,
        "summary": row.summary if summary is _UNSET else summary,
        "result_refs": row.result_refs if result_refs is _UNSET else result_refs,
    }
    try:
        validated = StatePayloadBase.model_validate(candidate)
    except ValidationError as error:
        raise StateValidationError("会话状态不符合结构化 JSON 约束") from error

    row.focus = validated.focus
    row.slots = validated.slots
    row.summary = validated.summary
    row.result_refs = validated.result_refs
    if bump_revision:
        row.revision += 1
    session.flush()
    return _to_data(row)
