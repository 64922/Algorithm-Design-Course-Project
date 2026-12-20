"""docs/tools.md 知识检索工具与 docs/rag.md Evidence 的 Pydantic 契约。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolStatus(StrEnum):
    SUCCESS = "SUCCESS"
    NO_RESULT = "NO_RESULT"
    NEEDS_INPUT = "NEEDS_INPUT"
    UNAVAILABLE = "UNAVAILABLE"
    CONFLICT = "CONFLICT"
    FAILED = "FAILED"


class ToolError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool


DataT = TypeVar("DataT")


class ToolResult(BaseModel, Generic[DataT]):
    model_config = ConfigDict(extra="forbid")

    status: ToolStatus
    data: DataT | None = None
    error: ToolError | None = None
    missing_fields: list[str] = Field(default_factory=list)
    degraded: bool = False


class SearchRailwayKnowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: str = Field(min_length=1, max_length=2000)
    resolved_query: str = Field(min_length=1, max_length=2000)
    category: str | None = Field(default=None, max_length=32)
    conditions: dict[str, str] | None = None

    @field_validator("original_query", "resolved_query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("问题不能为空")
        return stripped

    @field_validator("category")
    @classmethod
    def _validate_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("category 不能为空字符串")
        return stripped

    @field_validator("conditions")
    @classmethod
    def _validate_conditions(
        cls, value: dict[str, str] | None
    ) -> dict[str, str] | None:
        if value is None:
            return None
        if len(value) > 16:
            raise ValueError("conditions 最多 16 条")
        normalized: dict[str, str] = {}
        for key, item in value.items():
            clean_key = key.strip()
            clean_value = item.strip()
            if not clean_key or not clean_value:
                raise ValueError("conditions 的键和值均不能为空")
            if len(clean_key) > 64 or len(clean_value) > 200:
                raise ValueError("conditions 的键或值过长")
            normalized[clean_key] = clean_value
        return normalized


class GetKnowledgeSourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: uuid.UUID
    version: str = Field(min_length=1, max_length=128)

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("version 不能为空")
        return stripped


VerificationStatus = Literal["VERIFIED", "UNVERIFIED"]
RankSource = Literal["RERANK", "RRF_FALLBACK", "RELATED_EXPANSION"]
ExpansionReason = Literal["parent", "child", "related"]
SufficiencyLevel = Literal["SUFFICIENT", "NEEDS_CLARIFICATION", "CONFLICT", "NONE"]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version: str
    title: str
    publisher: str
    category: str
    source_url: str
    section: str
    location: str
    content: str
    verified_at: date | None
    verification_status: VerificationStatus
    rank: int = Field(ge=1)
    rank_source: RankSource
    rrf_rank: int | None = Field(default=None, ge=1)
    bm25_rank: int | None = Field(default=None, ge=1)
    vector_rank: int | None = Field(default=None, ge=1)
    rerank_score: float | None = None
    expanded_from: uuid.UUID | None = None
    expansion_reason: ExpansionReason | None = None
    elapsed_ms: float = Field(ge=0.0)


class RankedHit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    rank: int = Field(ge=1)
    chunk_id: uuid.UUID
    score: float


class RrfHit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    rank: int = Field(ge=1)
    chunk_id: uuid.UUID
    rrf_score: float
    bm25_rank: int | None = Field(default=None, ge=1)
    vector_rank: int | None = Field(default=None, ge=1)


class RerankHit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    rank: int = Field(ge=1)
    chunk_id: uuid.UUID
    score: float
    rrf_rank: int = Field(ge=1)


class RetrievalTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bm25: list[RankedHit]
    vector: list[RankedHit]
    rrf: list[RrfHit]
    rerank: list[RerankHit] | None
    reranked: bool
    final_chunk_ids: list[uuid.UUID]


class RetrievalTimings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    lexical_ms: float = Field(ge=0.0)
    vector_ms: float = Field(ge=0.0)
    fusion_ms: float = Field(ge=0.0)
    rerank_ms: float = Field(ge=0.0)
    expansion_ms: float = Field(ge=0.0)
    total_ms: float = Field(ge=0.0)


class EvidenceConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_ids: list[uuid.UUID]
    reason: str


class EvidenceSufficiency(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: SufficiencyLevel
    sufficient: bool
    requires_clarification: bool
    missing_fields: list[str]
    reasons: list[str]
    conflicts: list[EvidenceConflict]
    official_lookup_url: str


class SearchRailwayKnowledgeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: str
    resolved_query: str
    category: str | None
    conditions: dict[str, str]
    items: list[Evidence]
    sufficiency: EvidenceSufficiency
    timings_ms: RetrievalTimings
    queried_at: datetime
    degraded_reasons: list[str]
    index_generation: str
    embedding_model: str
    trace: RetrievalTrace


class SearchRailwayKnowledgeOutput(ToolResult[SearchRailwayKnowledgeData]):
    pass


class RelatedClause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relation: Literal["PARENT", "CHILD", "RELATED"]
    chunk_id: uuid.UUID
    position: int = Field(ge=1)
    section: str
    location: str
    content: str


class KnowledgeSourceData(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    chunk_id: uuid.UUID
    version: str
    document_id: uuid.UUID
    title: str
    publisher: str
    category: str
    scope: str
    source_url: str
    effective_at: date | None
    expires_at: date | None
    verified_at: date | None
    available: bool
    unavailable_reason: str | None
    verification_status: VerificationStatus
    section: str
    position: int = Field(ge=1)
    location: str
    content: str
    parent_id: uuid.UUID | None
    related_ids: list[uuid.UUID]
    related_clauses: list[RelatedClause]
    rank: int | None = None
    elapsed_ms: float = Field(ge=0.0)
    queried_at: datetime
    degraded_reasons: list[str]


class GetKnowledgeSourceOutput(ToolResult[KnowledgeSourceData]):
    pass
