from __future__ import annotations

import uuid
from pathlib import Path

from experiments.retrieval.metrics import (
    aggregate_metrics,
    dedupe_top,
    evaluate_final_evidence,
    p95_nearest_rank,
    score_answerable_question,
    summarize_latency,
)
from experiments.retrieval.questions import load_questions

ROOT = Path(__file__).resolve().parents[3]


def test_dedupe_top_keeps_first_occurrence_and_limit() -> None:
    ids = [uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=1), uuid.UUID(int=3)]
    assert dedupe_top(ids, limit=5) == [uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)]
    assert dedupe_top(ids, limit=2) == [uuid.UUID(int=1), uuid.UUID(int=2)]


def test_score_answerable_question_computes_recall_mrr_required_groups_and_dedupes() -> None:
    question_set = load_questions()
    question = question_set.by_id["EX-02"]
    refs = {ref.key: ref.chunk_id for ref in question.acceptable_evidence}
    required_ids = list(refs.values())
    assert len(required_ids) == 2
    first, second = required_ids
    noise = [uuid.UUID(int=9999 + offset) for offset in range(6)]

    scores = score_answerable_question(
        question,
        {
            "R0": [noise[0], first, first, second],
            "R1": [noise[0], noise[1], noise[2], noise[3], second, first],
            "R2": [noise[0], noise[1], noise[2], noise[3], noise[4], first],
            "R3": [first, second],
        },
    )

    r0 = scores["R0"]
    assert r0["top5_ids"] == [str(noise[0]), str(first), str(second)]
    assert r0["relevant_hits"] == 2 and r0["relevant_total"] == 2
    assert r0["recall_at_5"] == 1.0
    assert r0["first_relevant_rank"] == 2 and r0["mrr_at_5"] == 0.5
    assert r0["required_full_hit"] is True

    r1 = scores["R1"]
    expected_r1 = (noise[0], noise[1], noise[2], noise[3], second)
    assert r1["top5_ids"] == [str(item) for item in expected_r1]
    assert r1["recall_at_5"] == 0.5
    assert r1["first_relevant_rank"] == 5 and r1["mrr_at_5"] == 0.2
    assert r1["required_full_hit"] is True
    assert r1["required_group_hits"] == [True]

    r2 = scores["R2"]
    assert r2["recall_at_5"] == 0.0
    assert r2["mrr_at_5"] == 0.0
    assert r2["required_full_hit"] is False

    r3 = scores["R3"]
    assert r3["recall_at_5"] == 1.0
    assert r3["mrr_at_5"] == 1.0
    assert r3["required_full_hit"] is True

    multi_group = score_answerable_question(
        question_set.by_id["CF-01"],
        {"R0": [first], "R1": [], "R2": [first], "R3": [first]},
    )
    assert multi_group["R0"]["required_group_hits"] == [True, False]
    assert multi_group["R0"]["required_full_hit"] is False


def test_final_evidence_scores_base_top3_and_expected_expansion_separately() -> None:
    question_set = load_questions()
    clarify = question_set.by_id["CF-01"]
    ordinary_id = question_set.resolve(clarify.required_evidence_groups[0][0]).chunk_id
    exception_id = question_set.resolve(clarify.required_evidence_groups[1][0]).chunk_id
    other_id = question_set.resolve(clarify.required_evidence_groups[1][1]).chunk_id

    hit = evaluate_final_evidence(
        clarify,
        base_chunk_ids=[ordinary_id, exception_id, other_id],
        expanded_chunk_ids=[],
    )
    assert hit["base_top3_required_full_hit"] is True
    assert hit["base_top3_required_group_hits"] == [True, True]
    assert hit["expansion_required_full_hit"] is None

    missed = evaluate_final_evidence(
        clarify,
        base_chunk_ids=[ordinary_id, uuid.UUID(int=7), uuid.UUID(int=8)],
        expanded_chunk_ids=[],
    )
    assert missed["base_top3_required_full_hit"] is False
    assert missed["base_top3_required_group_hits"] == [True, False]

    expansion_question = question_set.by_id["FU-02"]
    article_51 = question_set.resolve(expansion_question.acceptable_evidence[0]).chunk_id
    expansion_targets = [
        question_set.resolve(ref).chunk_id
        for ref in expansion_question.expected_expansion_groups[0]
    ]
    expansion_hit = evaluate_final_evidence(
        expansion_question,
        base_chunk_ids=[article_51],
        expanded_chunk_ids=[expansion_targets[0]],
    )
    assert expansion_hit["expansion_required_full_hit"] is True
    expansion_miss = evaluate_final_evidence(
        expansion_question,
        base_chunk_ids=[article_51],
        expanded_chunk_ids=[uuid.UUID(int=42)],
    )
    assert expansion_miss["expansion_required_full_hit"] is False


def test_aggregate_metrics_reports_counts_ratios_refusal_gain_and_failures() -> None:
    base = {
        "id": "Q-ans",
        "category": "exact_term",
        "split": "final",
        "expected_behavior": "answer",
        "behavior_match": True,
        "refusal_correct": None,
        "retrieval": {
            group: {
                "top5_ids": [f"{group}-id"],
                "relevant_hits": hits,
                "relevant_total": 1,
                "recall_at_5": recall,
                "first_relevant_rank": rank,
                "mrr_at_5": mrr,
                "required_group_hits": [True],
                "required_full_hit": full,
            }
            for group, hits, recall, rank, mrr, full in (
                ("R0", 1, 1.0, 1, 1.0, True),
                ("R1", 0, 0.0, None, 0.0, False),
                ("R2", 1, 1.0, 2, 0.5, True),
                ("R3", 1, 1.0, 1, 1.0, True),
            )
        },
        "final_evidence": {
            "base_top3_ids": ["id"],
            "base_top3_required_group_hits": [True],
            "base_top3_required_full_hit": True,
            "expanded_ids": ["exp"],
            "expansion_required_group_hits": [],
            "expansion_required_full_hit": None,
        },
        "citation": {
            "total_items": 1,
            "verified_items": 1,
            "all_verified": True,
            "failures": [],
        },
        "expansion_expected": False,
    }
    refuse = {
        "id": "Q-ref",
        "category": "no_evidence",
        "split": "final",
        "expected_behavior": "refuse",
        "behavior_match": False,
        "refusal_correct": False,
        "retrieval": None,
        "final_evidence": None,
        "citation": {"total_items": 1, "verified_items": 1, "all_verified": True, "failures": []},
        "expansion_expected": False,
    }
    results = [base, {**base, "id": "Q-cal", "split": "calibration"}, refuse]

    metrics = aggregate_metrics(
        results,
        latency={
            "R0": {"sample_count": 1, "p50_ms": 1.0, "p95_ms": 1.0, "max_ms": 1.0},
        },
        memory={"cuda_available": False, "cuda_peak_allocated_mb": None},
        models={"encoder": "fake", "reranker": "fake"},
    )

    assert metrics["question_count"] == 3
    assert metrics["splits"]["all"]["retrieval"]["R0"]["recall_at_5"] == 1.0
    assert metrics["splits"]["all"]["retrieval"]["R0"]["required_full_hit"] == {
        "numerator": 2,
        "denominator": 2,
        "rate": 1.0,
    }
    assert metrics["splits"]["all"]["retrieval"]["R1"]["mrr_at_5"] == 0.0
    assert metrics["splits"]["final"]["retrieval"]["R2"]["mrr_at_5"] == 0.5
    assert metrics["splits"]["final"]["retrieval"]["R3"]["mrr_at_5"] == 1.0
    assert metrics["splits"]["final"]["rerank_gain"]["mrr_at_5_delta"] == 0.5
    assert metrics["splits"]["final"]["rerank_gain"]["improved_question_ids"] == ["Q-ans"]
    assert metrics["splits"]["final"]["refusal"] == {
        "numerator": 0,
        "denominator": 1,
        "rate": 0.0,
    }
    assert metrics["splits"]["final"]["generation_top3"]["required_full_hit"] == {
        "numerator": 1,
        "denominator": 1,
        "rate": 1.0,
    }
    assert metrics["splits"]["final"]["citation_check"] == {
        "verified_items_numerator": 2,
        "verified_items_denominator": 2,
        "verified_items_rate": 1.0,
        "all_citations_verified_questions": {
            "numerator": 2,
            "denominator": 2,
            "rate": 1.0,
        },
    }
    assert metrics["failures"]["no_evidence_false_accepts"] == ["Q-ref"]
    assert metrics["latency_ms"]["R0"]["p95_ms"] == 1.0
    assert metrics["memory"]["cuda_available"] is False
    assert metrics["models"]["encoder"] == "fake"


def test_p95_and_latency_summary_use_nearest_rank() -> None:
    assert p95_nearest_rank([5.0, 1.0, 3.0, 2.0, 4.0]) == 5.0
    assert p95_nearest_rank([1.0, 2.0]) == 2.0
    summary = summarize_latency({"R0": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]})
    assert summary["R0"]["sample_count"] == 10
    assert summary["R0"]["p95_ms"] == 10.0
    assert summary["R0"]["max_ms"] == 10.0
