"""逐题结果载荷：各路前五排名、必要证据、引用回读核对与结构化反例数据。"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.rag.index_store import LoadedIndex  # noqa: E402
from app.rag.tool_schemas import (  # noqa: E402
    Evidence,
    GetKnowledgeSourceInput,
    SearchRailwayKnowledgeOutput,
)
from app.rag.tools import KnowledgeToolService  # noqa: E402

from experiments.retrieval.metrics import (  # noqa: E402
    GROUPS,
    RETRIEVAL_TOP_K,
    behavior_matches,
    dedupe_top,
    evaluate_final_evidence,
    score_answerable_question,
)
from experiments.retrieval.questions import Question  # noqa: E402


def _chunk_meta(index: LoadedIndex, chunk_id: Any) -> dict[str, Any]:
    chunk = index.chunks_by_id.get(chunk_id)
    if chunk is None:
        return {"chunk_id": str(chunk_id)}
    document = index.documents_by_id.get(chunk.document_id)
    return {
        "chunk_id": str(chunk_id),
        "document_id": str(chunk.document_id),
        "title": document.title if document is not None else None,
        "version": document.version if document is not None else None,
        "location": chunk.location,
        "section": chunk.section,
        "source_url": document.source_url if document is not None else None,
    }


def _display_ranking(index: LoadedIndex, chunk_ids: Sequence[Any]) -> list[dict[str, Any]]:
    top = dedupe_top(list(chunk_ids), limit=RETRIEVAL_TOP_K)
    entries: list[dict[str, Any]] = []
    for rank, chunk_id in enumerate(top, start=1):
        entries.append({"rank": rank, **_chunk_meta(index, chunk_id)})
    return entries


def _rankings_from_output(
    output: SearchRailwayKnowledgeOutput,
) -> dict[str, list[Any]]:
    assert output.data is not None
    trace = output.data.trace
    return {
        "R0": [hit.chunk_id for hit in trace.bm25],
        "R1": [hit.chunk_id for hit in trace.vector],
        "R2": [hit.chunk_id for hit in trace.rrf],
        "R3": [hit.chunk_id for hit in trace.rerank] if trace.rerank is not None else [],
    }


def _item_payload(item: Evidence, *, include_timing: bool) -> dict[str, Any]:
    return {
        "rank": item.rank,
        "rank_source": item.rank_source,
        "chunk_id": str(item.chunk_id),
        "document_id": str(item.document_id),
        "version": item.version,
        "title": item.title,
        "publisher": item.publisher,
        "category": item.category,
        "source_url": item.source_url,
        "section": item.section,
        "location": item.location,
        "content": item.content,
        "verified_at": item.verified_at.isoformat() if item.verified_at else None,
        "verification_status": item.verification_status,
        "rrf_rank": item.rrf_rank,
        "bm25_rank": item.bm25_rank,
        "vector_rank": item.vector_rank,
        "rerank_score": item.rerank_score,
        "expanded_from": str(item.expanded_from) if item.expanded_from else None,
        "expansion_reason": item.expansion_reason,
        "elapsed_ms": item.elapsed_ms if include_timing else None,
    }


def _verify_citation(
    service: KnowledgeToolService,
    item: Evidence,
) -> dict[str, Any]:
    result = service.get_knowledge_source(
        GetKnowledgeSourceInput(chunk_id=item.chunk_id, version=item.version)
    )
    data = result.data
    reason: str | None = None
    if result.status.value != "SUCCESS" or data is None:
        reason = "source_not_found_or_unavailable"
    elif (
        data.chunk_id != item.chunk_id
        or data.document_id != item.document_id
        or data.version != item.version
        or data.content != item.content
        or data.section != item.section
        or data.location != item.location
        or data.source_url != item.source_url
        or data.title != item.title
        or data.publisher != item.publisher
        or data.verification_status != item.verification_status
        or not data.available
    ):
        reason = "source_content_or_version_mismatch"
    return {
        "reference": str(item.chunk_id),
        "rank": item.rank,
        "version": item.version,
        "verified": reason is None,
        "reason": reason,
    }


def _evidence_ids(groups: Sequence[Sequence[Any]]) -> list[list[str]]:
    return [[str(ref.chunk_id) for ref in group] for group in groups]


def question_payload(
    question: Question,
    output: SearchRailwayKnowledgeOutput,
    *,
    index: LoadedIndex,
    service: KnowledgeToolService,
    measure_timing: bool,
) -> dict[str, Any]:
    assert output.data is not None
    data = output.data
    items = list(data.items)
    ids = _rankings_from_output(output)
    display_rankings = {group: _display_ranking(index, ids[group]) for group in GROUPS}
    if question.expected_behavior == "refuse":
        retrieval_scores: dict[str, Any] | None = None
        final_evidence: dict[str, Any] | None = None
    else:
        retrieval_scores = score_answerable_question(question, ids)
        base_ids = [
            item.chunk_id for item in items if item.rank_source != "RELATED_EXPANSION"
        ]
        expanded_ids = [
            item.chunk_id for item in items if item.rank_source == "RELATED_EXPANSION"
        ]
        final_evidence = evaluate_final_evidence(
            question,
            base_chunk_ids=base_ids,
            expanded_chunk_ids=expanded_ids,
        )
    citation_checks = [_verify_citation(service, item) for item in items]
    verified_items = sum(1 for check in citation_checks if check["verified"])
    failures = [check for check in citation_checks if not check["verified"]]
    matches = behavior_matches(
        question,
        status=output.status.value,
        sufficiency=data.sufficiency.level,
        missing_fields=output.missing_fields,
        items_count=len(items),
        official_lookup_url=data.sufficiency.official_lookup_url,
    )
    timings_payload: dict[str, float] | None = None
    if measure_timing:
        timings = data.timings_ms
        timings_payload = {
            "lexical_ms": timings.lexical_ms,
            "vector_ms": timings.vector_ms,
            "fusion_ms": timings.fusion_ms,
            "rerank_ms": timings.rerank_ms,
            "expansion_ms": timings.expansion_ms,
            "total_ms": timings.total_ms,
        }
    return {
        "id": question.id,
        "category": question.category,
        "split": question.split,
        "question": question.question,
        "history": list(question.history),
        "resolved_query": question.resolved_query,
        "conditions": dict(question.conditions),
        "expected_behavior": question.expected_behavior,
        "expected_status": question.expected_status,
        "expected_sufficiency": question.expected_sufficiency,
        "expected_missing_fields": list(question.expected_missing_fields),
        "expected_conclusion": question.expected_conclusion,
        "expected_evidence": {
            "acceptable_ids": [str(ref.chunk_id) for ref in question.acceptable_evidence],
            "required_groups_ids": _evidence_ids(question.required_evidence_groups),
            "expected_expansion_groups_ids": _evidence_ids(
                question.expected_expansion_groups
            ),
        },
        "status": output.status.value,
        "sufficiency_level": data.sufficiency.level,
        "requires_clarification": data.sufficiency.requires_clarification,
        "missing_fields": list(output.missing_fields),
        "official_lookup_url": data.sufficiency.official_lookup_url,
        "degraded": output.degraded,
        "degraded_reasons": list(data.degraded_reasons),
        "error_code": output.error.code if output.error is not None else None,
        "reranked": data.trace.reranked,
        "trace_counts": {
            "bm25": len(data.trace.bm25),
            "vector": len(data.trace.vector),
            "rrf": len(data.trace.rrf),
            "rerank": len(data.trace.rerank) if data.trace.rerank is not None else 0,
        },
        "rankings": display_rankings,
        "retrieval": retrieval_scores,
        "final_evidence": final_evidence,
        "expansion_expected": bool(question.expected_expansion_groups),
        "items": [_item_payload(item, include_timing=measure_timing) for item in items],
        "citation": {
            "total_items": len(items),
            "verified_items": verified_items,
            "all_verified": verified_items == len(items),
            "checks": citation_checks,
            "failures": failures,
        },
        "behavior_match": matches,
        "refusal_correct": matches if question.expected_behavior == "refuse" else None,
        "timings_ms": timings_payload,
    }


__all__ = ["question_payload"]
