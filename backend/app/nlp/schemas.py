"""业务语义解析协议模型。所有对外/跨模块结构拒绝未知字段。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.nlp.labels import (
    ASSIST_ALLOWED_FIELDS,
    SEMANTIC_SCHEMA_VERSION,
    BusinessIntent,
    SupervisorEntityType,
    SupervisorIntentLabel,
)

UpdateOp = Literal["SET", "ADD", "REMOVE", "KEEP", "REFERENCE"]
ValueSource = Literal["USER_EXPLICIT", "CONTEXT", "SYSTEM_DEFAULT"]
ObjectKind = Literal[
    "GLOBAL",
    "PLAN",
    "SEGMENT",
    "PASSENGER",
    "ORDER",
    "TICKET",
    "OPTION",
    "PENDING_OPERATION",
]
ModelExecutionStatus = Literal["OK", "MISSING", "FAILED", "OVERLONG"]
AssistStatus = Literal[
    "NOT_NEEDED",
    "APPLIED",
    "REJECTED",
    "NOT_CONFIGURED",
    "UNAVAILABLE",
    "TIMEOUT",
]
RuleConfidence = Literal["HIGH", "MEDIUM", "LOW"]

AssistFieldName = Literal[
    "origin",
    "destination",
    "departure_date",
    "return_date",
    "departure_after",
    "departure_before",
    "arrival_after",
    "arrival_before",
    "seat_type",
    "train_type",
    "passenger_count",
    "train_number",
    "policy_topic",
    "target_passenger",
    "target_segment",
    "fee_action",
]


class LocationValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["CITY", "STATION"]
    city: str
    name: str
    station_code: str | None = None
    candidates: list[str] = Field(default_factory=list)


class TimeWindowValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    after: str | None = None
    before: str | None = None
    period: str | None = None


class BudgetValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spoken_amount_fen: int
    basis: Literal["PER_PERSON", "TOTAL", "UNKNOWN"]
    scope: Literal["FULL_TRIP", "PER_SEGMENT", "UNKNOWN"]
    constraint: Literal["HARD_CAP", "PREFERENCE", "UNKNOWN"]
    per_person_fen: int | None = None
    total_fen: int | None = None


CanonicalValue = (
    LocationValue
    | BudgetValue
    | TimeWindowValue
    | str
    | int
    | list[str]
    | dict[str, str | int | bool | None]
)


class UpdateTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ObjectKind
    reference: str | None = None
    passenger: str | None = None
    segment: str | None = None


class StateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: UpdateOp
    field: str
    value: CanonicalValue
    raw_text: str = ""
    start: int | None = None
    end: int | None = None
    source: ValueSource = "USER_EXPLICIT"
    target: UpdateTarget
    revision: int = 1
    proposed_by: Literal["RULE", "LOCAL_MODEL", "ASSIST"] = "RULE"


class SupervisorEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: SupervisorEntityType
    start: int
    end: int
    text: str


class SupervisorPrediction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labels: list[SupervisorIntentLabel] = Field(default_factory=list)
    probabilities: dict[str, float] = Field(default_factory=dict)
    thresholds: dict[str, float] = Field(default_factory=dict)
    entities: list[SupervisorEntity] = Field(default_factory=list)
    input_token_count: int | None = None


class LocalModelInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ModelExecutionStatus
    reason: str | None = None
    device: str | None = None
    latency_ms: float | None = None
    artifact_version: str | None = None


class AssistantInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: AssistStatus = "NOT_NEEDED"
    reason: str | None = None
    applied_fields: list[str] = Field(default_factory=list)
    rejected_reasons: list[str] = Field(default_factory=list)


class Conflict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    fields: list[str] = Field(default_factory=list)


class ParseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = SEMANTIC_SCHEMA_VERSION
    raw_text: str
    session_time: str
    timezone: str = "Asia/Shanghai"
    conversation_revision: int = 1
    business_intents: list[BusinessIntent]
    rule_confidence: RuleConfidence = "HIGH"
    requested_attributes: list[str] = Field(default_factory=list)
    supervisor: SupervisorPrediction
    local_model: LocalModelInfo
    normalized_fields: list[StateUpdate] = Field(default_factory=list)
    state_updates: list[StateUpdate] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    next_question_fields: list[str] = Field(default_factory=list)
    clarification_fields: list[str] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    applied: bool = True
    requires_backend_validation: bool = True
    authorized: bool = False
    requires_user_confirmation: bool = False
    confirmation_invalidated: bool = False
    degraded: bool = False
    degraded_reasons: list[str] = Field(default_factory=list)
    assistant: AssistantInfo = Field(default_factory=AssistantInfo)


class AssistProposalField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: AssistFieldName
    raw_text: str = Field(min_length=1, max_length=80)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    value: str | int


class AssistProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intents: list[BusinessIntent] = Field(default_factory=list, max_length=4)
    fields: list[AssistProposalField] = Field(default_factory=list, max_length=12)
    explanation: str | None = Field(default=None, max_length=300)


__all__ = [
    "ASSIST_ALLOWED_FIELDS",
    "AssistFieldName",
    "AssistProposal",
    "AssistProposalField",
    "AssistStatus",
    "AssistantInfo",
    "BudgetValue",
    "CanonicalValue",
    "Conflict",
    "LocalModelInfo",
    "LocationValue",
    "ModelExecutionStatus",
    "ObjectKind",
    "ParseResult",
    "StateUpdate",
    "SupervisorEntity",
    "SupervisorPrediction",
    "TimeWindowValue",
    "UpdateOp",
    "UpdateTarget",
    "ValueSource",
]
