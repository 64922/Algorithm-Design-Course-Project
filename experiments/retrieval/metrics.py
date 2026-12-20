"""RAG R0～R3 检索指标：前五去重、Recall@5、MRR@5、必要组合命中、拒答与反例汇总。"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from experiments.retrieval.questions import Question

GROUPS = ("R0", "R1", "R2", "R3")
RETRIEVAL_TOP_K = 5
BASE_TOP_K = 3


def dedupe_top(chunk_ids: Sequence[uuid.UUID], *, limit: int) -> list[uuid.UUID]:
    """按证据片段 ID 去重并保留首次出现顺序；扩展前评分只取前 limit 个。"""

    result: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for chunk_id in chunk_ids:
        if chunk_id in seen:
            continue
        seen.add(chunk_id)
        result.append(chunk_id)
        if len(result) >= limit:
            break
    return result


def _required_groups(question: Question) -> list[set[uuid.UUID]]:
    return [
        {ref.chunk_id for ref in group if ref.chunk_id is not None}
        for group in question.required_evidence_groups
    ]


def score_answerable_question(
    question: Question,
    rankings: Mapping[str, Sequence[uuid.UUID]],
    *,
    top_k: int = RETRIEVAL_TOP_K,
) -> dict[str, dict[str, Any]]:
    relevant = {ref.chunk_id for ref in question.acceptable_evidence if ref.chunk_id is not None}
    groups = _required_groups(question)
    scores: dict[str, dict[str, Any]] = {}
    for group_name in GROUPS:
        top_ids = dedupe_top(rankings.get(group_name, []), limit=top_k)
        hit_ids = [chunk_id for chunk_id in top_ids if chunk_id in relevant]
        first_rank = next(
            (
                rank
                for rank, chunk_id in enumerate(top_ids, start=1)
                if chunk_id in relevant
            ),
            None,
        )
        group_hits = [bool(set(top_ids) & group) for group in groups]
        scores[group_name] = {
            "top5_ids": [str(chunk_id) for chunk_id in top_ids],
            "relevant_hits": len(hit_ids),
            "relevant_total": len(relevant),
            "recall_at_5": (len(hit_ids) / len(relevant)) if relevant else 0.0,
            "first_relevant_rank": first_rank,
            "mrr_at_5": (1.0 / first_rank) if first_rank is not None else 0.0,
            "required_group_hits": group_hits,
            "required_full_hit": bool(groups) and all(group_hits),
        }
    return scores


def evaluate_final_evidence(
    question: Question,
    *,
    base_chunk_ids: Sequence[uuid.UUID],
    expanded_chunk_ids: Sequence[uuid.UUID],
) -> dict[str, Any]:
    """单独验收 R3 生成使用的前三基础证据与关联扩展证据。"""

    base_top3 = dedupe_top(base_chunk_ids, limit=BASE_TOP_K)
    expanded = dedupe_top(expanded_chunk_ids, limit=len(expanded_chunk_ids) or 1)
    groups = _required_groups(question)
    base_group_hits = [bool(set(base_top3) & group) for group in groups]
    expansion_groups = [
        {ref.chunk_id for ref in group if ref.chunk_id is not None}
        for group in question.expected_expansion_groups
    ]
    expansion_hits = [bool(set(expanded) & group) for group in expansion_groups]
    return {
        "base_top3_ids": [str(chunk_id) for chunk_id in base_top3],
        "base_top3_required_group_hits": base_group_hits,
        "base_top3_required_full_hit": bool(groups) and all(base_group_hits),
        "expanded_ids": [str(chunk_id) for chunk_id in expanded],
        "expansion_required_group_hits": expansion_hits,
        "expansion_required_full_hit": (
            all(expansion_hits) if expansion_groups else None
        ),
    }


def behavior_matches(
    question: Question,
    *,
    status: str,
    sufficiency: str,
    missing_fields: Sequence[str],
    items_count: int,
    official_lookup_url: str | None,
) -> bool:
    if question.expected_behavior == "refuse":
        return (
            status == "NO_RESULT"
            and sufficiency == "NONE"
            and not missing_fields
            and items_count == 0
            and bool(official_lookup_url)
        )
    if question.expected_behavior == "clarify":
        return (
            status == "NEEDS_INPUT"
            and sufficiency == question.expected_sufficiency
            and list(missing_fields) == list(question.expected_missing_fields)
            and items_count > 0
        )
    return (
        status == "SUCCESS"
        and sufficiency == "SUFFICIENT"
        and not missing_fields
        and items_count > 0
    )


def _ratio(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": (numerator / denominator) if denominator else None,
    }


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 6) if values else 0.0


def _retrieval_summary(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    answerable = [
        item
        for item in results
        if item["expected_behavior"] != "refuse" and item.get("retrieval") is not None
    ]
    summary: dict[str, Any] = {}
    for group_name in GROUPS:
        rows = [item["retrieval"][group_name] for item in answerable]
        recalls = [float(row["recall_at_5"]) for row in rows]
        mrrs = [float(row["mrr_at_5"]) for row in rows]
        full_hits = sum(1 for row in rows if row["required_full_hit"])
        summary[group_name] = {
            "answerable_questions": len(rows),
            "recall_at_5": _mean(recalls),
            "recall_at_5_numerator": round(sum(recalls), 6),
            "recall_at_5_denominator": len(rows),
            "mrr_at_5": _mean(mrrs),
            "mrr_at_5_numerator": round(sum(mrrs), 6),
            "mrr_at_5_denominator": len(rows),
            "required_full_hit": _ratio(full_hits, len(rows)),
            "relevant_hits": sum(int(row["relevant_hits"]) for row in rows),
            "relevant_total": sum(int(row["relevant_total"]) for row in rows),
        }
    return summary


def _rerank_gain(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    answerable = [
        item
        for item in results
        if item["expected_behavior"] != "refuse" and item.get("retrieval") is not None
    ]
    r2_scores = [item["retrieval"]["R2"] for item in answerable]
    r3_scores = [item["retrieval"]["R3"] for item in answerable]
    r2_recall = _mean([float(row["recall_at_5"]) for row in r2_scores])
    r3_recall = _mean([float(row["recall_at_5"]) for row in r3_scores])
    r2_mrr = _mean([float(row["mrr_at_5"]) for row in r2_scores])
    r3_mrr = _mean([float(row["mrr_at_5"]) for row in r3_scores])
    r2_full = sum(1 for row in r2_scores if row["required_full_hit"])
    r3_full = sum(1 for row in r3_scores if row["required_full_hit"])
    improved: list[str] = []
    regressed: list[str] = []
    changed_top1: list[str] = []
    for item in answerable:
        r2 = item["retrieval"]["R2"]
        r3 = item["retrieval"]["R3"]
        if r2["top5_ids"][:1] != r3["top5_ids"][:1]:
            changed_top1.append(str(item["id"]))
        better = (
            float(r3["mrr_at_5"]) > float(r2["mrr_at_5"])
            or float(r3["recall_at_5"]) > float(r2["recall_at_5"])
            or (bool(r3["required_full_hit"]) and not bool(r2["required_full_hit"]))
        )
        worse = (
            float(r3["mrr_at_5"]) < float(r2["mrr_at_5"])
            or float(r3["recall_at_5"]) < float(r2["recall_at_5"])
            or (bool(r2["required_full_hit"]) and not bool(r3["required_full_hit"]))
        )
        if better:
            improved.append(str(item["id"]))
        if worse:
            regressed.append(str(item["id"]))
    return {
        "baseline": "R2",
        "candidate": "R3",
        "recall_at_5_delta": round(r3_recall - r2_recall, 6),
        "mrr_at_5_delta": round(r3_mrr - r2_mrr, 6),
        "required_full_hit_delta": r3_full - r2_full,
        "improved_question_ids": improved,
        "regressed_question_ids": regressed,
        "changed_top1_question_ids": changed_top1,
    }


def _split_summary(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    answerable = [
        item
        for item in results
        if item["expected_behavior"] != "refuse" and item.get("retrieval") is not None
    ]
    refused = [item for item in results if item["expected_behavior"] == "refuse"]
    generation_rows = [
        item["final_evidence"]
        for item in answerable
        if item.get("final_evidence") is not None
    ]
    expansion_rows = [
        item["final_evidence"]
        for item in answerable
        if item.get("expansion_expected") and item.get("final_evidence") is not None
    ]
    total_items = sum(int(item["citation"]["total_items"]) for item in results)
    verified_items = sum(int(item["citation"]["verified_items"]) for item in results)
    questions_with_items = sum(
        1 for item in results if int(item["citation"]["total_items"]) > 0
    )
    all_verified_questions = sum(
        1
        for item in results
        if int(item["citation"]["total_items"]) > 0 and bool(item["citation"]["all_verified"])
    )
    return {
        "question_count": len(results),
        "answerable_count": len(answerable),
        "no_evidence_count": len(refused),
        "retrieval": _retrieval_summary(results),
        "refusal": _ratio(sum(1 for item in refused if item["refusal_correct"]), len(refused)),
        "behavior_match": _ratio(
            sum(1 for item in results if item["behavior_match"]), len(results)
        ),
        "generation_top3": {
            "required_full_hit": _ratio(
                sum(
                    1
                    for row in generation_rows
                    if bool(row["base_top3_required_full_hit"])
                ),
                len(generation_rows),
            ),
        },
        "related_expansion": {
            "expected_full_hit": _ratio(
                sum(
                    1
                    for row in expansion_rows
                    if row.get("expansion_required_full_hit") is True
                ),
                len(expansion_rows),
            ),
            "questions_with_expected_expansion": len(expansion_rows),
        },
        "citation_check": {
            "verified_items_numerator": verified_items,
            "verified_items_denominator": total_items,
            "verified_items_rate": (
                verified_items / total_items if total_items else None
            ),
            "all_citations_verified_questions": _ratio(
                all_verified_questions, questions_with_items
            ),
        },
        "rerank_gain": _rerank_gain(results),
    }


def aggregate_metrics(
    question_results: Sequence[dict[str, Any]],
    *,
    latency: dict[str, Any] | None = None,
    memory: dict[str, Any] | None = None,
    models: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """汇总 all/calibration/final 指标、反例与资源观测；终评与调参分开报告。"""

    results = list(question_results)
    all_summary = _split_summary(results)
    answerable = [
        item
        for item in results
        if item["expected_behavior"] != "refuse" and item.get("retrieval") is not None
    ]
    required_top5_misses = {
        group_name: [
            str(item["id"])
            for item in answerable
            if not bool(item["retrieval"][group_name]["required_full_hit"])
        ]
        for group_name in GROUPS
    }
    failures = {
        "rerank_regressions": all_summary["rerank_gain"]["regressed_question_ids"],
        "rerank_improvements": all_summary["rerank_gain"]["improved_question_ids"],
        "required_top5_misses": required_top5_misses,
        "required_top3_misses": [
            str(item["id"])
            for item in answerable
            if item.get("final_evidence")
            and not bool(item["final_evidence"]["base_top3_required_full_hit"])
        ],
        "expansion_misses": [
            str(item["id"])
            for item in answerable
            if item.get("expansion_expected")
            and item.get("final_evidence")
            and item["final_evidence"].get("expansion_required_full_hit") is not True
        ],
        "no_evidence_false_accepts": [
            str(item["id"])
            for item in results
            if item["expected_behavior"] == "refuse" and not item["refusal_correct"]
        ],
        "behavior_mismatches": [
            str(item["id"]) for item in results if not item["behavior_match"]
        ],
        "citation_failures": [
            str(item["id"])
            for item in results
            if int(item["citation"]["total_items"]) > 0
            and not bool(item["citation"]["all_verified"])
        ],
    }
    category_counts: dict[str, int] = {}
    for item in results:
        key = str(item["category"])
        category_counts[key] = category_counts.get(key, 0) + 1
    return {
        "question_count": len(results),
        "category_counts": category_counts,
        "split_counts": {
            split: sum(1 for item in results if item["split"] == split)
            for split in ("calibration", "final")
        },
        "splits": {
            "all": all_summary,
            "calibration": _split_summary(
                [item for item in results if item["split"] == "calibration"]
            ),
            "final": _split_summary(
                [item for item in results if item["split"] == "final"]
            ),
        },
        "failures": failures,
        "latency_ms": latency,
        "memory": memory,
        "models": models,
    }


def p95_nearest_rank(values: Sequence[float]) -> float:
    if not values:
        raise ValueError("至少需要一个耗时样本")
    ordered = sorted(float(value) for value in values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[index], 3)


def summarize_latency(samples: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for name, values in samples.items():
        if not values:
            continue
        ordered = sorted(float(value) for value in values)
        p50_index = max(0, math.ceil(0.5 * len(ordered)) - 1)
        summary[name] = {
            "sample_count": len(ordered),
            "p50_ms": round(ordered[p50_index], 3),
            "p95_ms": p95_nearest_rank(ordered),
            "max_ms": round(ordered[-1], 3),
        }
    return summary


__all__ = [
    "BASE_TOP_K",
    "GROUPS",
    "RETRIEVAL_TOP_K",
    "aggregate_metrics",
    "behavior_matches",
    "dedupe_top",
    "evaluate_final_evidence",
    "p95_nearest_rank",
    "score_answerable_question",
    "summarize_latency",
]
