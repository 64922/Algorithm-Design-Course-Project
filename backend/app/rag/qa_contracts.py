"""知识问答共享契约：问题补全、引用、校验结果与统一问答结果。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.rag.tool_schemas import (
    Evidence,
    EvidenceSufficiency,
    SearchRailwayKnowledgeOutput,
)

OFFICIAL_LOOKUP_URL = "https://www.12306.cn/"
MAX_PROVIDED_EVIDENCE = 7

KnowledgeQaStatus = Literal[
    "ANSWERED",
    "NEEDS_CLARIFICATION",
    "CONFLICT",
    "NO_EVIDENCE",
    "UNAVAILABLE",
    "BLOCKED",
    "FAILED",
]


class KnowledgeTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class KnowledgeQueryResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: str
    resolved_query: str
    topic: str | None = None
    topic_label: str | None = None
    subtopic: str | None = None
    conditions: dict[str, str] = Field(default_factory=dict)
    subject_terms: list[str] = Field(default_factory=list)
    negation: list[str] = Field(default_factory=list)
    time_terms: list[str] = Field(default_factory=list)
    followed_from: str | None = None
    carried_context: list[str] = Field(default_factory=list)
    topic_changed: bool = False
    cleared_context: list[str] = Field(default_factory=list)
    is_followup: bool = False
    is_knowledge: bool = False
    explanation: list[str] = Field(default_factory=list)


class KnowledgeCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1)
    evidence_id: str
    chunk_id: str
    document_id: str
    version: str
    title: str
    publisher: str
    category: str
    source_url: str
    section: str
    location: str
    excerpt: str
    verified_at: str | None = None
    available: bool = True
    unavailable_reason: str | None = None
    reader_url: str


class CitationExistenceCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool = True
    valid: bool
    referenced_ids: list[str] = Field(default_factory=list)
    invalid_ids: list[str] = Field(default_factory=list)
    provided_ids: list[str] = Field(default_factory=list)


class SupportViolation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str


class ConclusionSupportCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool = True
    supported: bool
    violations: list[SupportViolation] = Field(default_factory=list)
    numbers_checked: list[str] = Field(default_factory=list)


class KnowledgeValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citation_existence: CitationExistenceCheck
    conclusion_support: ConclusionSupportCheck
    blocked_reasons: list[str] = Field(default_factory=list)


class KnowledgeAnswerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str
    citations: list[KnowledgeCitation] = Field(default_factory=list)
    status: KnowledgeQaStatus
    reason_code: str | None = None
    official_lookup_url: str = OFFICIAL_LOOKUP_URL
    resolution: KnowledgeQueryResolution
    validation: KnowledgeValidationReport
    sufficiency: EvidenceSufficiency | None = None
    missing_fields: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ProvidedEvidence:
    evidence_id: str
    evidence: Evidence


@dataclass(frozen=True)
class KnowledgeQaContext:
    resolution: KnowledgeQueryResolution
    tool_status: str
    output: SearchRailwayKnowledgeOutput | None = None
    error_code: str | None = None
    error_message: str | None = None
    trusted_evidence: tuple[Evidence, ...] = ()
    suspicious_evidence_ids: tuple[str, ...] = ()


__all__ = [
    "MAX_PROVIDED_EVIDENCE",
    "CitationExistenceCheck",
    "ConclusionSupportCheck",
    "KnowledgeAnswerResult",
    "KnowledgeCitation",
    "KnowledgeQaContext",
    "KnowledgeQaStatus",
    "KnowledgeQueryResolution",
    "KnowledgeTurn",
    "KnowledgeValidationReport",
    "OFFICIAL_LOOKUP_URL",
    "ProvidedEvidence",
    "SupportViolation",
]
