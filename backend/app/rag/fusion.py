"""RRF（Reciprocal Rank Fusion）融合：各命中列表从第 1 名起累加 1/(k+名次)。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

RRF_K = 60


@dataclass(frozen=True)
class RrfEntry:
    chunk_index: int
    rrf_score: float
    bm25_rank: int | None
    vector_rank: int | None

    @property
    def best_rank(self) -> int:
        ranks = [rank for rank in (self.bm25_rank, self.vector_rank) if rank is not None]
        return min(ranks) if ranks else 0


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[int]],
) -> list[RrfEntry]:
    """ranked_lists 按固定通道顺序传入（第 1 个为 BM25，第 2 个为向量）。"""

    scores: dict[int, float] = {}
    bm25_ranks: dict[int, int] = {}
    vector_ranks: dict[int, int] = {}
    for channel, ranked in enumerate(ranked_lists):
        seen: set[int] = set()
        rank = 0
        for chunk_index in ranked:
            if chunk_index in seen:
                continue
            seen.add(chunk_index)
            rank += 1
            scores[chunk_index] = scores.get(chunk_index, 0.0) + 1.0 / (RRF_K + rank)
            if channel == 0:
                bm25_ranks[chunk_index] = rank
            elif channel == 1:
                vector_ranks[chunk_index] = rank
    entries = [
        RrfEntry(
            chunk_index=chunk_index,
            rrf_score=score,
            bm25_rank=bm25_ranks.get(chunk_index),
            vector_rank=vector_ranks.get(chunk_index),
        )
        for chunk_index, score in scores.items()
    ]
    entries.sort(key=lambda item: (-item.rrf_score, item.best_rank, item.chunk_index))
    return entries
