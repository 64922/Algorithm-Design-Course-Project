"""检索分析领域快照：类型、由真实检索输出构建与脱敏校验/存储辅助。"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.rag.tool_schemas import (
    SearchRailwayKnowledgeData,
    SearchRailwayKnowledgeOutput,
    ToolError,
)

RetrievalMode = Literal[
    "REAL",
    "DEGRADED",
    "DEGRADED_RRF_FALLBACK",
    "NO_EVIDENCE",
    "NEEDS_CLARIFICATION",
    "UNAVAILABLE",
    "FAILED",
]

MAX_STORED_RETRIEVAL_ANALYSES = 8
MAX_EXCERPT_CHARS = 300


class RetrievalHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    score: float


class RetrievalRrfHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    rrf_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None


class RetrievalRerankHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    score: float
    rrf_rank: int = Field(ge=1)


class RetrievalTraceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bm25: list[RetrievalHitView] = Field(default_factory=list)
    vector: list[RetrievalHitView] = Field(default_factory=list)
    rrf: list[RetrievalRrfHitView] = Field(default_factory=list)
    rerank: list[RetrievalRerankHitView] | None = None
    reranked: bool = False
    final_chunk_ids: list[str] = Field(default_factory=list)


class RetrievalTimingsView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lexical_ms: float = Field(ge=0.0)
    vector_ms: float = Field(ge=0.0)
    fusion_ms: float = Field(ge=0.0)
    rerank_ms: float = Field(ge=0.0)
    expansion_ms: float = Field(ge=0.0)
    total_ms: float = Field(ge=0.0)


class RetrievalConflictView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_ids: list[str] = Field(default_factory=list)
    reason: str


class RetrievalSufficiencyView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str
    sufficient: bool
    requires_clarification: bool
    missing_fields: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    conflicts: list[RetrievalConflictView] = Field(default_factory=list)
    official_lookup_url: str


class RetrievalEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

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
    verification_status: str
    rank: int = Field(ge=1)
    rank_source: str
    rrf_rank: int | None = None
    bm25_rank: int | None = None
    vector_rank: int | None = None
    rerank_score: float | None = None
    expanded_from: str | None = None
    expansion_reason: str | None = None
    elapsed_ms: float = Field(ge=0.0)


class RetrievalErrorView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool


class RetrievalAnalysisSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    mode: RetrievalMode
    degraded: bool
    degraded_reasons: list[str] = Field(default_factory=list)
    reranked: bool = False
    original_query: str
    resolved_query: str
    conditions: dict[str, str] = Field(default_factory=dict)
    category: str | None = None
    index_generation: str | None = None
    embedding_model: str | None = None
    queried_at: str | None = None
    timings_ms: RetrievalTimingsView | None = None
    sufficiency: RetrievalSufficiencyView | None = None
    trace: RetrievalTraceView | None = None
    evidence: list[RetrievalEvidenceView] = Field(default_factory=list)
    error: RetrievalErrorView | None = None
    run_id: str | None = None


def _error_view(error: ToolError | None) -> RetrievalErrorView | None:
    if error is None:
        return None
    return RetrievalErrorView(
        code=error.code,
        message=error.message,
        retryable=bool(error.retryable),
    )


def _trace_view(data: SearchRailwayKnowledgeData) -> RetrievalTraceView:
    trace = data.trace
    return RetrievalTraceView(
        bm25=[
            RetrievalHitView(rank=item.rank, chunk_id=str(item.chunk_id), score=item.score)
            for item in trace.bm25[:10]
        ],
        vector=[
            RetrievalHitView(rank=item.rank, chunk_id=str(item.chunk_id), score=item.score)
            for item in trace.vector[:10]
        ],
        rrf=[
            RetrievalRrfHitView(
                rank=item.rank,
                chunk_id=str(item.chunk_id),
                rrf_score=item.rrf_score,
                bm25_rank=item.bm25_rank,
                vector_rank=item.vector_rank,
            )
            for item in trace.rrf[:10]
        ],
        rerank=(
            [
                RetrievalRerankHitView(
                    rank=item.rank,
                    chunk_id=str(item.chunk_id),
                    score=item.score,
                    rrf_rank=item.rrf_rank,
                )
                for item in trace.rerank[:6]
            ]
            if trace.rerank is not None
            else None
        ),
        reranked=trace.reranked,
        final_chunk_ids=[str(item) for item in trace.final_chunk_ids],
    )


def _evidence_view(data: SearchRailwayKnowledgeData) -> list[RetrievalEvidenceView]:
    items: list[RetrievalEvidenceView] = []
    for evidence in data.items:
        excerpt = " ".join(evidence.content.split())[:MAX_EXCERPT_CHARS]
        items.append(
            RetrievalEvidenceView(
                chunk_id=str(evidence.chunk_id),
                document_id=str(evidence.document_id),
                version=evidence.version,
                title=evidence.title,
                publisher=evidence.publisher,
                category=evidence.category,
                source_url=evidence.source_url,
                section=evidence.section,
                location=evidence.location,
                excerpt=excerpt,
                verified_at=(
                    evidence.verified_at.isoformat()
                    if evidence.verified_at is not None
                    else None
                ),
                verification_status=evidence.verification_status,
                rank=evidence.rank,
                rank_source=evidence.rank_source,
                rrf_rank=evidence.rrf_rank,
                bm25_rank=evidence.bm25_rank,
                vector_rank=evidence.vector_rank,
                rerank_score=evidence.rerank_score,
                expanded_from=(
                    str(evidence.expanded_from)
                    if evidence.expanded_from is not None
                    else None
                ),
                expansion_reason=evidence.expansion_reason,
                elapsed_ms=evidence.elapsed_ms,
            )
        )
    return items


def _sufficiency_view(data: SearchRailwayKnowledgeData) -> RetrievalSufficiencyView:
    sufficiency = data.sufficiency
    return RetrievalSufficiencyView(
        level=sufficiency.level,
        sufficient=sufficiency.sufficient,
        requires_clarification=sufficiency.requires_clarification,
        missing_fields=list(sufficiency.missing_fields),
        reasons=list(sufficiency.reasons),
        conflicts=[
            RetrievalConflictView(
                chunk_ids=[str(item) for item in conflict.chunk_ids],
                reason=conflict.reason,
            )
            for conflict in sufficiency.conflicts
        ],
        official_lookup_url=sufficiency.official_lookup_url,
    )


def _mode_for(
    status: str,
    data: SearchRailwayKnowledgeData | None,
    trace: RetrievalTraceView | None,
) -> RetrievalMode:
    if status in {"UNAVAILABLE", "FAILED"} or data is None:
        return "UNAVAILABLE" if status == "UNAVAILABLE" else "FAILED"
    if data.sufficiency.level == "NONE" or status == "NO_RESULT" or not data.items:
        return "NO_EVIDENCE"
    if data.sufficiency.requires_clarification:
        return "NEEDS_CLARIFICATION"
    if data.degraded_reasons:
        if (
            trace is not None
            and not trace.reranked
            and trace.rerank is None
            and trace.rrf
        ):
            return "DEGRADED_RRF_FALLBACK"
        return "DEGRADED"
    return "REAL"


def snapshot_from_output(
    output: SearchRailwayKnowledgeOutput,
    *,
    original_query: str | None = None,
    resolved_query: str | None = None,
) -> RetrievalAnalysisSnapshot:
    data = output.data
    status = output.status.value
    error = _error_view(output.error)
    if data is None:
        return RetrievalAnalysisSnapshot(
            status=status,
            mode=_mode_for(status, None, None),
            degraded=bool(output.degraded),
            degraded_reasons=[],
            reranked=False,
            original_query=original_query or "",
            resolved_query=resolved_query or original_query or "",
            error=error,
        )
    trace = _trace_view(data)
    timings = RetrievalTimingsView(
        lexical_ms=data.timings_ms.lexical_ms,
        vector_ms=data.timings_ms.vector_ms,
        fusion_ms=data.timings_ms.fusion_ms,
        rerank_ms=data.timings_ms.rerank_ms,
        expansion_ms=data.timings_ms.expansion_ms,
        total_ms=data.timings_ms.total_ms,
    )
    return RetrievalAnalysisSnapshot(
        status=status,
        mode=_mode_for(status, data, trace),
        degraded=bool(output.degraded or data.degraded_reasons),
        degraded_reasons=list(data.degraded_reasons),
        reranked=bool(data.trace.reranked),
        original_query=data.original_query,
        resolved_query=data.resolved_query,
        conditions=dict(data.conditions),
        category=data.category,
        index_generation=data.index_generation,
        embedding_model=data.embedding_model,
        queried_at=data.queried_at.isoformat(),
        timings_ms=timings,
        sufficiency=_sufficiency_view(data),
        trace=trace,
        evidence=_evidence_view(data),
        error=error,
    )


def snapshot_from_failure(
    *,
    status: str,
    error_code: str,
    error_message: str,
    retryable: bool,
    original_query: str,
    resolved_query: str,
    conditions: dict[str, str] | None = None,
    category: str | None = None,
    queried_at: str | None = None,
) -> RetrievalAnalysisSnapshot:
    normalized_status: RetrievalMode = (
        "UNAVAILABLE" if status == "UNAVAILABLE" else "FAILED"
    )
    return RetrievalAnalysisSnapshot(
        status=normalized_status,
        mode=normalized_status,
        degraded=False,
        degraded_reasons=[],
        reranked=False,
        original_query=original_query,
        resolved_query=resolved_query,
        conditions=dict(conditions or {}),
        category=category,
        queried_at=queried_at,
        error=RetrievalErrorView(
            code=error_code, message=error_message, retryable=retryable
        ),
    )


def store_retrieval_snapshot(
    existing: Any,
    run_id: uuid.UUID,
    snapshot: RetrievalAnalysisSnapshot,
) -> dict[str, Any]:
    stored: dict[str, Any] = {}
    if isinstance(existing, dict):
        for key, value in existing.items():
            if not isinstance(key, str):
                continue
            try:
                RetrievalAnalysisSnapshot.model_validate(value)
            except ValidationError:
                continue
            stored[key] = value
    key = str(run_id)
    stored.pop(key, None)
    stored[key] = snapshot.model_copy(update={"run_id": key}).model_dump(mode="json")
    while len(stored) > MAX_STORED_RETRIEVAL_ANALYSES:
        stored.pop(next(iter(stored)))
    return stored


__all__ = [
    "MAX_EXCERPT_CHARS",
    "MAX_STORED_RETRIEVAL_ANALYSES",
    "RetrievalAnalysisSnapshot",
    "RetrievalConflictView",
    "RetrievalErrorView",
    "RetrievalEvidenceView",
    "RetrievalHitView",
    "RetrievalMode",
    "RetrievalRerankHitView",
    "RetrievalRrfHitView",
    "RetrievalSufficiencyView",
    "RetrievalTimingsView",
    "RetrievalTraceView",
    "snapshot_from_failure",
    "snapshot_from_output",
    "store_retrieval_snapshot",
]
