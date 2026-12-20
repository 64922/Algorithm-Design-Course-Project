from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from experiments.retrieval.artifacts import (
    load_retrieval_experiment,
    write_retrieval_artifacts,
)
from experiments.retrieval.questions import load_questions
from experiments.retrieval.runner import (
    RetrievalExperimentError,
    run_retrieval_experiment,
)

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
FIXED_ENV = {"test": "offline-fake", "network_calls": 0}


def _run(**overrides):
    question_set = overrides.pop("question_set", None) or load_questions()
    encoder = overrides.pop("encoder", None)
    reranker = overrides.pop("reranker", None)
    from support import FakeEncoder, FakeOverlapReranker

    return run_retrieval_experiment(
        question_set,
        encoder=encoder or FakeEncoder(),
        reranker=reranker or FakeOverlapReranker(),
        clock=lambda: NOW,
        environment=FIXED_ENV,
        **overrides,
    )


def test_runner_runs_all_30_questions_offline_and_reports_required_metrics(tmp_path: Path) -> None:
    result = _run(measure_timing=False)

    config = result["config"]
    metrics = result["metrics"]
    results = result["results"]
    assert config["corpus"]["documents"] == 7
    assert config["corpus"]["chunks"] == 68
    assert len(config["corpus"]["corpus_fingerprint"]) == 64
    assert config["questions"]["total"] == 30
    assert len(config["questions"]["sha256"]) == 64
    assert config["timing"]["measure_timing"] is False
    assert config["protocol"]["splits"]["calibration"]["total"] == 15
    assert config["protocol"]["splits"]["final"]["total"] == 15
    assert "calibration" in config["protocol"]["isolation"]
    assert config["retrieval"]["hybrid_top_k"] == 10
    assert config["retrieval"]["rerank_candidates"] == 6
    assert config["retrieval"]["final_base_count"] == 3
    assert config["retrieval"]["rrf_k"] == 60
    assert config["scoring"]["retrieval_top_k"] == 5

    assert metrics["question_count"] == 30
    assert metrics["category_counts"] == {
        "exact_term": 6,
        "colloquial": 6,
        "follow_up": 6,
        "confusable_clause": 6,
        "no_evidence": 6,
    }
    assert metrics["split_counts"] == {"calibration": 15, "final": 15}
    assert metrics["latency_ms"] is None
    assert metrics["memory"]["measurement_scope"] == "not_measured"
    assert metrics["models"]["encoder_model_id"] == "offline-fake-encoder-v1"
    assert metrics["models"]["reranker_model_id"] == "offline-fake-reranker-v1"
    for split in ("all", "calibration", "final"):
        split_metrics = metrics["splits"][split]
        assert set(split_metrics["retrieval"]) == {"R0", "R1", "R2", "R3"}
        for group in ("R0", "R1", "R2", "R3"):
            row = split_metrics["retrieval"][group]
            assert row["answerable_questions"] == split_metrics["answerable_count"]
            assert row["recall_at_5_denominator"] == split_metrics["answerable_count"]
            assert 0.0 <= row["recall_at_5"] <= 1.0
            assert 0.0 <= row["mrr_at_5"] <= 1.0
            assert row["required_full_hit"]["denominator"] == split_metrics["answerable_count"]
        assert split_metrics["refusal"]["denominator"] == split_metrics["no_evidence_count"]
        assert split_metrics["refusal"]["denominator"] > 0
        assert "rerank_gain" in split_metrics
    assert metrics["splits"]["all"]["answerable_count"] == 24
    assert metrics["splits"]["all"]["no_evidence_count"] == 6
    assert "no_evidence_false_accepts" in metrics["failures"]

    question_results = results["question_results"]
    assert len(question_results) == 30
    for item in question_results:
        assert set(item["rankings"]) == {"R0", "R1", "R2", "R3"}
        for entries in item["rankings"].values():
            assert len(entries) <= 5
            ids = [entry["chunk_id"] for entry in entries]
            assert len(ids) == len(set(ids))
        assert item["citation"]["verified_items"] == item["citation"]["total_items"]
        if item["expected_behavior"] == "refuse":
            assert item["retrieval"] is None
            assert item["final_evidence"] is None
            assert item["refusal_correct"] is not None
        else:
            assert item["retrieval"] is not None
            assert item["final_evidence"] is not None
            assert len(item["final_evidence"]["base_top3_ids"]) <= 3
            assert len(item["final_evidence"]["expanded_ids"]) <= 4
            assert item["refusal_correct"] is None
        assert item["timings_ms"] is None

    output_dir = tmp_path / "run"
    record = write_retrieval_artifacts(
        output_dir,
        config=config,
        metrics=metrics,
        results=results,
        artifact_path="artifacts/experiments/retrieval/test-run",
        created_at="2026-12-21T00:00:00+00:00",
    )
    loaded = load_retrieval_experiment(output_dir)
    assert loaded["record"] == record
    assert loaded["config"] == config
    assert loaded["metrics"] == metrics
    assert loaded["results"] == results


def test_structural_output_is_reproducible_offline_and_deterministic() -> None:
    first = _run(measure_timing=False)
    second = _run(measure_timing=False)
    assert first == second


def test_timing_mode_records_warm_latency_samples_and_memory_scope() -> None:
    untimed = _run(measure_timing=False)
    timed = _run(measure_timing=True, timing_repeats=1)

    latency = timed["metrics"]["latency_ms"]
    assert latency is not None
    for key in ("R0", "R1", "R2", "R3", "vector_ms", "rerank_ms", "expansion_ms", "total_ms"):
        assert latency[key]["sample_count"] == 30
        assert latency[key]["p95_ms"] >= latency[key]["p50_ms"] >= 0.0
    assert timed["config"]["timing"]["measure_timing"] is True
    assert timed["config"]["timing"]["repeats"] == 1
    assert timed["metrics"]["memory"]["measurement_scope"] == "timed_phase_after_warmup"
    for item in timed["results"]["question_results"]:
        assert item["timings_ms"] is not None
        assert item["timings_ms"]["total_ms"] >= 0.0

    assert timed["metrics"]["splits"] == untimed["metrics"]["splits"]
    assert timed["results"]["schema_version"] == untimed["results"]["schema_version"]
    for left, right in zip(
        untimed["results"]["question_results"],
        timed["results"]["question_results"],
        strict=True,
    ):
        assert left["id"] == right["id"]
        assert left["rankings"] == right["rankings"]
        assert left["retrieval"] == right["retrieval"]
        assert left["behavior_match"] == right["behavior_match"]


def test_runner_rejects_invalid_timing_repeats() -> None:
    with pytest.raises(RetrievalExperimentError):
        _run(measure_timing=False, timing_repeats=0)
