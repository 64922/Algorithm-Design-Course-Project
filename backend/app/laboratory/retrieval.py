"""检索分析只读快照：由同轮真实检索产出构建、校验、持久化与读取。"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import literal_column, select

from app.conversation.models import AgentRun, Conversation, ConversationState
from app.database.session import Database
from app.laboratory.errors import LaboratoryConversationNotFound, LaboratoryRunNotFound
from app.laboratory.schemas import (
    RetrievalAnalysisSnapshot,
    RetrievalConflictView,
    RetrievalErrorView,
    RetrievalEvidenceView,
    RetrievalHitView,
    RetrievalMode,
    RetrievalReadResponse,
    RetrievalRerankHitView,
    RetrievalRrfHitView,
    RetrievalSufficiencyView,
    RetrievalTimingsView,
    RetrievalTraceView,
)
from app.rag.tool_schemas import (
    SearchRailwayKnowledgeData,
    SearchRailwayKnowledgeOutput,
    ToolError,
)

MAX_STORED_RETRIEVAL_ANALYSES = 8
MAX_EXCERPT_CHARS = 300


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


def _load_snapshot(
    snapshots: dict[str, Any], key: str
) -> tuple[RetrievalAnalysisSnapshot | None, bool]:
    raw = snapshots.get(key)
    if raw is None:
        return None, False
    try:
        snapshot = RetrievalAnalysisSnapshot.model_validate(raw)
    except ValidationError:
        return None, True
    return snapshot.model_copy(update={"run_id": key}), False


def get_conversation_retrieval(
    database: Database,
    conversation_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None = None,
) -> RetrievalReadResponse:
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise LaboratoryConversationNotFound()
        if run_id is not None:
            run = session.get(AgentRun, run_id)
            if run is None or run.conversation_id != conversation_id:
                raise LaboratoryRunNotFound()
        state = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        focus = dict(state.focus) if state is not None and isinstance(state.focus, dict) else {}
        raw_snapshots = focus.get("retrieval_analyses")
        snapshots = raw_snapshots if isinstance(raw_snapshots, dict) else {}
        keys: list[str]
        if run_id is not None:
            keys = [str(run_id)]
        else:
            runs = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.conversation_id == conversation_id)
                    .order_by(AgentRun.started_at.desc(), literal_column("agent_runs.rowid").desc())
                )
            )
            keys = [str(item.id) for item in runs if str(item.id) in snapshots]
    if not keys:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=str(run_id) if run_id is not None else None,
            available=False,
            reason="NO_RETRIEVAL",
            analysis=None,
        )
    key = keys[0]
    snapshot, invalid = _load_snapshot(snapshots, key)
    if invalid:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=key,
            available=False,
            reason="INVALID_SNAPSHOT",
            analysis=None,
        )
    if snapshot is None:
        return RetrievalReadResponse(
            conversation_id=str(conversation_id),
            run_id=key,
            available=False,
            reason="NO_RETRIEVAL",
            analysis=None,
        )
    return RetrievalReadResponse(
        conversation_id=str(conversation_id),
        run_id=key,
        available=True,
        reason=None,
        analysis=snapshot,
    )


__all__ = [
    "MAX_STORED_RETRIEVAL_ANALYSES",
    "get_conversation_retrieval",
    "snapshot_from_failure",
    "snapshot_from_output",
    "store_retrieval_snapshot",
]
