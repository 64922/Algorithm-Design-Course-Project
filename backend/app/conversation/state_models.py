"""对话状态追踪的 Pydantic 模型与持久化解析辅助。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from app.conversation.display_refs import DisplayCollection
from app.nlp.schemas import UpdateTarget

TrackingSource = Literal[
    "USER_EXPLICIT",
    "CONFIRMED_PLAN",
    "SESSION_REQUIREMENT",
    "EXPLICIT_DEFAULT",
    "SYSTEM_DEFAULT",
    "CONTEXT",
    "SUMMARY",
]


class TrackedSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    value: JsonValue
    source: TrackingSource
    priority: int = Field(ge=5, le=50)
    turn: int = Field(default=0, ge=0)
    raw_text: str = ""
    revision: int = Field(default=1, ge=1)
    target: str


class ReferenceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    object_key: str
    collection_id: str
    display_version: int = Field(ge=1)
    position: int = Field(ge=1)
    stable_id: str
    kind: str
    stale: bool = False
    requires_revalidation: bool = False
    revalidation_tool: str | None = None
    turn: int = 0


class PendingOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    operation_type: str
    status: Literal[
        "PENDING",
        "PAUSED",
        "CANCELLED",
        "EXPIRED",
        "CONFIRMED",
        "SUCCEEDED",
        "FAILED",
        "INVALIDATED",
    ] = "PENDING"
    targets: list[JsonValue] = Field(default_factory=list)
    quote: dict[str, JsonValue] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=1)
    expires_at: str | None = None
    confirmed: bool = False


class ClarificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    fields: list[str] = Field(default_factory=list)


class WorkingMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn: int = Field(default=0, ge=0)
    active_focus: dict[str, JsonValue] = Field(default_factory=dict)
    slots: dict[str, dict[str, TrackedSlot]] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    next_question_fields: list[str] = Field(default_factory=list)
    pending_operation: PendingOperation | None = None
    pending_clarifications: list[ClarificationRequest] = Field(default_factory=list)
    reference_bindings: list[ReferenceBinding] = Field(default_factory=list)
    revalidation_required: list[ReferenceBinding] = Field(default_factory=list)


class SessionMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_collections: list[DisplayCollection] = Field(default_factory=list)
    active_collection_id: str | None = None
    summarized_message_count: int = Field(default=0, ge=0)


class AppliedChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: str
    object_key: str
    field: str
    value: JsonValue = None
    source: TrackingSource


class TrackingOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applied: list[AppliedChange] = Field(default_factory=list)
    clarifications: list[ClarificationRequest] = Field(default_factory=list)
    resolved_references: list[ReferenceBinding] = Field(default_factory=list)
    stale_references: list[ReferenceBinding] = Field(default_factory=list)
    consultation_only: bool = False
    focus_updated: bool = False
    requires_clarification: bool = False
    revalidation_required: bool = False
    write_replay_triggered: bool = False
    working_memory: WorkingMemory
    session_memory: SessionMemory


class StateEvolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    focus: dict[str, Any]
    slots: dict[str, Any]
    summary: str | None
    result_refs: list[dict[str, Any]]
    outcome: TrackingOutcome


def parse_working_memory(focus: dict[str, Any] | None) -> WorkingMemory:
    raw = focus.get("working_memory") if isinstance(focus, dict) else None
    if not isinstance(raw, dict):
        return WorkingMemory()
    try:
        return WorkingMemory.model_validate(raw)
    except ValidationError:
        return WorkingMemory()


def parse_session_memory(focus: dict[str, Any] | None) -> SessionMemory:
    raw = focus.get("session_memory") if isinstance(focus, dict) else None
    if not isinstance(raw, dict):
        return SessionMemory()
    try:
        return SessionMemory.model_validate(raw)
    except ValidationError:
        return SessionMemory()


def object_key_for(target: UpdateTarget) -> str:
    parts: list[str] = [str(target.kind)]
    if target.reference:
        parts.append(f"ref={target.reference}")
    if target.passenger:
        parts.append(f"passenger={target.passenger}")
    if target.segment:
        parts.append(f"segment={target.segment}")
    return "|".join(parts)


def json_value(value: Any) -> JsonValue:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    return str(value)


__all__ = [
    "AppliedChange",
    "ClarificationRequest",
    "PendingOperation",
    "ReferenceBinding",
    "SessionMemory",
    "StateEvolution",
    "TrackedSlot",
    "TrackingOutcome",
    "TrackingSource",
    "WorkingMemory",
    "json_value",
    "object_key_for",
    "parse_session_memory",
    "parse_working_memory",
]
