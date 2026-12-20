"""最小状态绑定阶段：只读读取当前会话状态与版本，供工具规划与执行使用。

完整跨轮槽位合并与状态追踪属于 W06 #23；本模块不写入会话状态。
边界使用严格 Pydantic 模型校验，损坏的持久化数据安全降级并记录脱敏日志。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    field_validator,
)
from sqlalchemy import select

from app.conversation.models import ConversationState
from app.database.session import Database

logger = logging.getLogger("railmind")


class ResultRef(BaseModel):
    """结果引用条目；仅保留用于对象授权与版本绑定的严格字段。"""

    model_config = ConfigDict(extra="ignore", frozen=True)

    kind: str = Field(min_length=1, max_length=32)
    id: str = Field(min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=1)

    @field_validator("kind", "id")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("结果引用字段不能为空")
        return stripped

    @field_validator("revision", mode="before")
    @classmethod
    def _strict_revision(cls, value: object) -> object:
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 1
        ):
            raise ValueError("结果引用版本必须为正整数")
        return value


class ConversationBinding(BaseModel):
    """只读会话状态绑定；损坏字段在加载边界安全降级为空值。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int = Field(default=1, ge=1)
    slots: dict[str, JsonValue] = Field(default_factory=dict)
    focus: dict[str, JsonValue] = Field(default_factory=dict)
    result_refs: list[ResultRef] = Field(default_factory=list)


def _validated_object(value: object) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        return {}
    try:
        validated = TypeAdapter(dict[str, JsonValue]).validate_python(value)
    except ValidationError:
        return {}
    return dict(validated)


def _validated_refs(value: object) -> list[ResultRef]:
    if not isinstance(value, list):
        return []
    refs: list[ResultRef] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            refs.append(ResultRef.model_validate(item))
        except ValidationError:
            continue
    return refs


def _validated_revision(value: object, fallback: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return fallback
    return value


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
            return ConversationBinding(revision=fallback_revision)
        raw: dict[str, Any] = {
            "revision": row.revision,
            "slots": row.slots,
            "focus": row.focus,
            "result_refs": row.result_refs,
        }
    revision = _validated_revision(raw.get("revision"), fallback_revision)
    slots = _validated_object(raw.get("slots"))
    focus = _validated_object(raw.get("focus"))
    refs = _validated_refs(raw.get("result_refs"))
    if (
        not isinstance(raw.get("slots"), dict)
        or not isinstance(raw.get("focus"), dict)
        or not isinstance(raw.get("result_refs"), list)
        or type(raw.get("revision")) is not int
        or raw.get("revision") != revision
    ):
        logger.warning(
            "conversation state degraded conversation_id=%s", conversation_id
        )
    return ConversationBinding(
        revision=revision, slots=slots, focus=focus, result_refs=refs
    )


__all__ = ["ConversationBinding", "ResultRef", "load_conversation_binding"]
