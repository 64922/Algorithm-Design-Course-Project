"""混合检索流水线：时效过滤 → BM25/向量各取前 10 → RRF → 前 6 重排 → 前 3 → 关联扩展。"""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np

from app.rag.bm25 import search_bm25
from app.rag.fusion import RrfEntry, reciprocal_rank_fusion
from app.rag.index_store import (
    IndexChunk,
    IndexDocument,
    LoadedIndex,
    chunk_search_text,
    select_eligible_indices,
)
from app.rag.model_runtime import ModelRuntimeError, QueryEncoder, Reranker
from app.rag.tokenization import tokenize
from app.rag.tool_schemas import (
    Evidence,
    EvidenceConflict,
    EvidenceSufficiency,
    RankedHit,
    RankSource,
    RerankHit,
    RetrievalTimings,
    RetrievalTrace,
    RrfHit,
)

logger = logging.getLogger("railmind.rag")

HYBRID_TOP_K = 10
RERANK_CANDIDATES = 6
FINAL_BASE_COUNT = 3
MAX_EXPANSIONS = 4
DEFAULT_MIN_VECTOR_SIMILARITY = 0.45
OFFICIAL_LOOKUP_URL = "https://www.12306.cn/"

_REFUND_TERMS = ("退票", "退款", "退票费")
_AFTER_DEPARTURE_PATTERN = re.compile(
    r"(开车后|开车之后|已经开|已开|列车.{0,4}(?:开|发车)了|车.{0,2}开了|错过.{0,4}车|没赶上)"
)
_ABNORMAL_CAUSE_TERMS = (
    "晚点",
    "停运",
    "运行中断",
    "中断",
    "自然灾害",
    "地震",
    "洪水",
    "台风",
    "暴雨",
    "铁路运输企业责任",
    "故障",
    "事故",
)
_PROHIBITION_TERMS = ("不办理退票", "不能退票", "不予退票", "不得退票")
_EXCEPTION_TERMS = ("不收退票费", "退还全部票款", "退还票款", "退还未乘区间票款")
_LOW_INFO_TOKENS = frozenset(
    {
        "什么",
        "么是",
        "是什",
        "怎么",
        "么办",
        "为什",
        "如何",
        "哪些",
        "可以",
        "多少",
        "是否",
        "哪个",
        "请问",
    }
)


@dataclass(frozen=True)
class RetrievalRun:
    items: tuple[Evidence, ...]
    sufficiency: EvidenceSufficiency
    trace: RetrievalTrace
    timings: RetrievalTimings
    degraded_reasons: tuple[str, ...]


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


def _append_reason(reasons: list[str], reason: str | None) -> None:
    if reason and reason not in reasons:
        reasons.append(reason)


def retrieval_query_text(resolved_query: str, conditions: dict[str, str]) -> str:
    if not conditions:
        return resolved_query
    joined = "；".join(f"{key}：{value}" for key, value in sorted(conditions.items()))
    return f"{resolved_query}\n{joined}"


def passage_text(document: IndexDocument, chunk: IndexChunk) -> str:
    return f"{document.title}\n{chunk.section}\n{chunk.content}"


def _encoder_degradation_reason(error: Exception) -> str:
    if isinstance(error, ModelRuntimeError) and error.reason_code == "MODEL_MISSING":
        return "向量检索模型缺失或尚未安装，已降级为仅关键词检索"
    if isinstance(error, ValueError):
        return "向量编码输出无效，已降级为仅关键词检索"
    return "向量检索模型推理失败或设备显存不足，已降级为仅关键词检索"


def _reranker_degradation_reason(error: Exception) -> str:
    if isinstance(error, ValueError):
        return "重排模型输出无效，已返回 RRF 融合结果"
    if isinstance(error, ModelRuntimeError) and error.reason_code == "MODEL_MISSING":
        return "重排模型缺失或尚未安装，已返回 RRF 融合结果"
    return "重排模型推理失败或设备显存不足，已返回 RRF 融合结果"


def _vector_hits(
    index: LoadedIndex,
    eligible: Sequence[int],
    query_text: str,
    encoder: QueryEncoder,
    min_similarity: float,
    degraded_reasons: list[str],
) -> list[tuple[int, float]]:
    try:
        raw = np.asarray(encoder.encode_queries([query_text]), dtype=np.float32)
        dimension = index.vectors.shape[1]
        if (
            raw.ndim != 2
            or raw.shape[0] != 1
            or raw.shape[1] != dimension
            or not bool(np.all(np.isfinite(raw)))
        ):
            raise ValueError("invalid encoder output")
        norm = float(np.linalg.norm(raw[0].astype(np.float64)))
        if norm <= 0.0:
            hits: list[tuple[int, float]] = []
        else:
            query_vector = (raw[0] / norm).astype(np.float32)
            similarities = index.vectors @ query_vector
            hits = [
                (chunk_index, float(similarities[chunk_index]))
                for chunk_index in eligible
                if float(similarities[chunk_index]) >= min_similarity
            ]
            hits.sort(key=lambda item: (-item[1], item[0]))
            hits = hits[:HYBRID_TOP_K]
        _append_reason(degraded_reasons, getattr(encoder, "degraded_reason", None))
        return hits
    except Exception as error:
        logger.warning("knowledge vector retrieval degraded: %s", type(error).__name__)
        _append_reason(degraded_reasons, _encoder_degradation_reason(error))
        return []


def _lexical_evidence_is_strong(
    index: LoadedIndex,
    query_tokens: Sequence[str],
    bm25_hits: Sequence[tuple[int, float]],
) -> bool:
    """向量候选为空的保守门控：仅保留与问题词元有实质覆盖的 BM25 命中。"""

    query_terms = {token for token in query_tokens if token not in _LOW_INFO_TOKENS}
    if not query_terms:
        return False
    for chunk_index, _score in bm25_hits:
        chunk = index.chunks[chunk_index]
        document = index.documents_by_id[chunk.document_id]
        hit_terms = set(tokenize(chunk_search_text(document, chunk)))
        matched = len(query_terms & hit_terms)
        coverage = matched / len(query_terms)
        if coverage >= 0.35 or (matched >= 2 and coverage >= 0.2):
            return True
    return False


def _evidence(
    index: LoadedIndex,
    chunk_index: int,
    *,
    rank: int,
    rank_source: RankSource,
    rrf_rank: int | None,
    bm25_rank: int | None,
    vector_rank: int | None,
    rerank_score: float | None,
    expanded_from: uuid.UUID | None,
    expansion_reason: str | None,
    elapsed_ms: float,
) -> Evidence:
    chunk = index.chunks[chunk_index]
    document = index.documents_by_id[chunk.document_id]
    reason_value = expansion_reason if expansion_reason in ("parent", "child", "related") else None
    return Evidence(
        chunk_id=chunk.chunk_id,
        document_id=document.document_id,
        version=document.version,
        title=document.title,
        publisher=document.publisher,
        category=document.category,
        source_url=document.source_url,
        section=chunk.section,
        location=chunk.location,
        content=chunk.content,
        verified_at=document.verified_at,
        verification_status=(
            "VERIFIED" if document.enabled and document.verified_at is not None else "UNVERIFIED"
        ),
        rank=rank,
        rank_source=rank_source,
        rrf_rank=rrf_rank,
        bm25_rank=bm25_rank,
        vector_rank=vector_rank,
        rerank_score=rerank_score,
        expanded_from=expanded_from,
        expansion_reason=reason_value,
        elapsed_ms=elapsed_ms,
    )


def _assess_sufficiency(
    resolved_query: str,
    conditions: dict[str, str],
    items: Sequence[Evidence],
) -> EvidenceSufficiency:
    if not items:
        return EvidenceSufficiency(
            level="NONE",
            sufficient=False,
            requires_clarification=False,
            missing_fields=[],
            reasons=["未检索到足够的官方条款依据，无法核实；请通过铁路12306官方渠道确认。"],
            conflicts=[],
            official_lookup_url=OFFICIAL_LOOKUP_URL,
        )

    query_text = " ".join([resolved_query, *conditions.values()])
    mentions_refund = any(term in query_text for term in _REFUND_TERMS)
    mentions_after_departure = _AFTER_DEPARTURE_PATTERN.search(query_text) is not None
    mentions_abnormal_cause = any(term in query_text for term in _ABNORMAL_CAUSE_TERMS)

    if mentions_refund and mentions_after_departure and not mentions_abnormal_cause:
        prohibitions = [
            item
            for item in items
            if any(term in item.content for term in _PROHIBITION_TERMS)
        ]
        exceptions = [
            item for item in items if any(term in item.content for term in _EXCEPTION_TERMS)
        ]
        conflicts: list[EvidenceConflict] = []
        if prohibitions and exceptions:
            prohibition_ids = [item.chunk_id for item in prohibitions]
            exception_ids = [item.chunk_id for item in exceptions]
            pair = next(
                (
                    (prohibition, exception)
                    for prohibition in prohibition_ids
                    for exception in exception_ids
                    if prohibition != exception
                ),
                None,
            )
            if pair is not None:
                conflicts.append(
                    EvidenceConflict(
                        chunk_ids=[pair[0], pair[1]],
                        reason=(
                            "检索到普通退票限制条款与异常运输情形退票规则，"
                            "两类条款适用条件不同，需先确认个案情形"
                        ),
                    )
                )
        reason_text = (
            "列车开车后能否退票取决于是否属于列车晚点、停运、运行中断、"
            "自然灾害或铁路运输企业责任等异常情形；请先补充具体情形后再作答。"
        )
        return EvidenceSufficiency(
            level="CONFLICT" if conflicts else "NEEDS_CLARIFICATION",
            sufficient=False,
            requires_clarification=True,
            missing_fields=["conditions.refund_reason"],
            reasons=[reason_text],
            conflicts=conflicts,
            official_lookup_url=OFFICIAL_LOOKUP_URL,
        )

    reason = (
        "检索到可引用的官方证据；检索排名与相似度不能单独证明问题可回答，"
        "仍需结合个案事实核对条款条件、例外与时效。"
    )
    return EvidenceSufficiency(
        level="SUFFICIENT",
        sufficient=True,
        requires_clarification=False,
        missing_fields=[],
        reasons=[reason],
        conflicts=[],
        official_lookup_url=OFFICIAL_LOOKUP_URL,
    )


def run_retrieval(
    *,
    index: LoadedIndex,
    resolved_query: str,
    conditions: dict[str, str],
    category: str | None,
    encoder: QueryEncoder,
    reranker: Reranker,
    today: date,
    queried_at: datetime,
    min_vector_similarity: float = DEFAULT_MIN_VECTOR_SIMILARITY,
) -> RetrievalRun:
    start = time.perf_counter()
    degraded_reasons: list[str] = []
    eligible = select_eligible_indices(index, today=today, category=category)
    query_text = retrieval_query_text(resolved_query, conditions)

    lexical_start = time.perf_counter()
    query_tokens = tokenize(query_text)
    bm25_hits = (
        search_bm25(index.bm25, query_tokens, eligible, top_k=HYBRID_TOP_K)
        if eligible
        else []
    )
    lexical_ms = _elapsed_ms(lexical_start)

    vector_start = time.perf_counter()
    vector_hits = (
        _vector_hits(
            index,
            eligible,
            query_text,
            encoder,
            min_vector_similarity,
            degraded_reasons,
        )
        if eligible
        else []
    )
    vector_ms = _elapsed_ms(vector_start)
    if (
        bm25_hits
        and not vector_hits
        and not _lexical_evidence_is_strong(index, query_tokens, bm25_hits)
    ):
        bm25_hits = []

    fusion_start = time.perf_counter()
    entries = reciprocal_rank_fusion(
        [
            [chunk_index for chunk_index, _ in bm25_hits],
            [chunk_index for chunk_index, _ in vector_hits],
        ]
    )
    fusion_ms = _elapsed_ms(fusion_start)
    fusion_ranks = {entry.chunk_index: rank for rank, entry in enumerate(entries, start=1)}

    rerank_start = time.perf_counter()
    candidates = entries[:RERANK_CANDIDATES]
    reranked = False
    rerank_hits: list[RerankHit] | None = None
    base: list[tuple[RrfEntry, float | None, RankSource]] = []
    if candidates:
        passages = [
            passage_text(
                index.documents_by_id[index.chunks[entry.chunk_index].document_id],
                index.chunks[entry.chunk_index],
            )
            for entry in candidates
        ]
        try:
            raw_scores = reranker.score(query_text, passages)
            scores = [float(score) for score in raw_scores]
            if len(scores) != len(candidates) or not all(
                math.isfinite(score) for score in scores
            ):
                raise ValueError("invalid reranker output")
            reranked = True
            _append_reason(degraded_reasons, getattr(reranker, "degraded_reason", None))
            order = sorted(
                range(len(candidates)),
                key=lambda position: (-scores[position], candidates[position].best_rank),
            )
            rerank_hits = [
                RerankHit(
                    rank=rerank_rank,
                    chunk_id=index.chunks[candidates[position].chunk_index].chunk_id,
                    score=scores[position],
                    rrf_rank=fusion_ranks[candidates[position].chunk_index],
                )
                for rerank_rank, position in enumerate(order, start=1)
            ]
            base = [
                (candidates[position], scores[position], "RERANK")
                for position in order[:FINAL_BASE_COUNT]
            ]
        except Exception as error:
            logger.warning("knowledge rerank degraded: %s", type(error).__name__)
            _append_reason(degraded_reasons, _reranker_degradation_reason(error))
            reranked = False
            rerank_hits = None
            base = [
                (entry, None, "RRF_FALLBACK")
                for entry in candidates[:FINAL_BASE_COUNT]
            ]
    rerank_ms = _elapsed_ms(rerank_start)
    elapsed_after_ranking = _elapsed_ms(start)

    items: list[Evidence] = []
    used_chunk_ids: set[uuid.UUID] = set()
    for entry, score, rank_source in base:
        chunk_id = index.chunks[entry.chunk_index].chunk_id
        if chunk_id in used_chunk_ids:
            continue
        used_chunk_ids.add(chunk_id)
        items.append(
            _evidence(
                index,
                entry.chunk_index,
                rank=len(items) + 1,
                rank_source=rank_source,
                rrf_rank=fusion_ranks[entry.chunk_index],
                bm25_rank=entry.bm25_rank,
                vector_rank=entry.vector_rank,
                rerank_score=score,
                expanded_from=None,
                expansion_reason=None,
                elapsed_ms=elapsed_after_ranking,
            )
        )

    expansion_start = time.perf_counter()
    expanded_count = 0

    def add_expansion(target_id: uuid.UUID, reason: str, seed_chunk: IndexChunk) -> None:
        nonlocal expanded_count
        if expanded_count >= MAX_EXPANSIONS or target_id in used_chunk_ids:
            return
        target_chunk = index.chunks_by_id.get(target_id)
        if target_chunk is None or target_chunk.document_id != seed_chunk.document_id:
            return
        target_index = index.chunk_indices_by_id.get(target_id)
        if target_index is None:
            return
        used_chunk_ids.add(target_id)
        expanded_count += 1
        items.append(
            _evidence(
                index,
                target_index,
                rank=len(items) + 1,
                rank_source="RELATED_EXPANSION",
                rrf_rank=None,
                bm25_rank=None,
                vector_rank=None,
                rerank_score=None,
                expanded_from=seed_chunk.chunk_id,
                expansion_reason=reason,
                elapsed_ms=_elapsed_ms(start),
            )
        )

    for entry, _score, _rank_source in base:
        if expanded_count >= MAX_EXPANSIONS:
            break
        seed_chunk = index.chunks[entry.chunk_index]
        if seed_chunk.parent_id is not None:
            add_expansion(seed_chunk.parent_id, "parent", seed_chunk)
        for related_id in seed_chunk.related_ids:
            if expanded_count >= MAX_EXPANSIONS:
                break
            add_expansion(related_id, "related", seed_chunk)
        for child_id in index.children_by_parent.get(seed_chunk.chunk_id, ()):
            if expanded_count >= MAX_EXPANSIONS:
                break
            add_expansion(child_id, "child", seed_chunk)
    expansion_ms = _elapsed_ms(expansion_start)
    total_ms = _elapsed_ms(start)

    trace = RetrievalTrace(
        bm25=[
            RankedHit(rank=rank, chunk_id=index.chunks[chunk_index].chunk_id, score=score)
            for rank, (chunk_index, score) in enumerate(bm25_hits, start=1)
        ],
        vector=[
            RankedHit(rank=rank, chunk_id=index.chunks[chunk_index].chunk_id, score=score)
            for rank, (chunk_index, score) in enumerate(vector_hits, start=1)
        ],
        rrf=[
            RrfHit(
                rank=rank,
                chunk_id=index.chunks[entry.chunk_index].chunk_id,
                rrf_score=entry.rrf_score,
                bm25_rank=entry.bm25_rank,
                vector_rank=entry.vector_rank,
            )
            for rank, entry in enumerate(entries, start=1)
        ],
        rerank=rerank_hits,
        reranked=reranked,
        final_chunk_ids=[item.chunk_id for item in items],
    )
    sufficiency = _assess_sufficiency(resolved_query, conditions, items)
    timings = RetrievalTimings(
        lexical_ms=lexical_ms,
        vector_ms=vector_ms,
        fusion_ms=fusion_ms,
        rerank_ms=rerank_ms,
        expansion_ms=expansion_ms,
        total_ms=total_ms,
    )
    return RetrievalRun(
        items=tuple(items),
        sufficiency=sufficiency,
        trace=trace,
        timings=timings,
        degraded_reasons=tuple(degraded_reasons),
    )
