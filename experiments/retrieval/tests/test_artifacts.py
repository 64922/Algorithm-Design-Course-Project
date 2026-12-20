from __future__ import annotations

import json
from pathlib import Path

import pytest

from experiments.retrieval.artifacts import (
    RETRIEVAL_EXPERIMENT_GROUP,
    RETRIEVAL_EXPERIMENT_ID,
    RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
    RetrievalArtifactValidationError,
    load_retrieval_experiment,
    validate_retrieval_record,
    write_retrieval_artifacts,
)


def _payloads() -> tuple[dict, dict, dict]:
    config = {
        "experiment_schema_version": RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
        "questions": {"total": 30, "sha256": "a" * 64},
        "corpus": {"fingerprint": "b" * 64, "documents": 7, "chunks": 68},
        "retrieval": {"top_k": 10, "rerank_candidates": 6, "final_base_count": 3},
        "scoring": {"top_k": 5, "base_top_k": 3},
        "protocol": {"splits": ["calibration", "final"]},
        "environment": {"python": "3.11"},
        "timing": {"measure_timing": False, "repeats": 1},
    }
    metrics = {
        "question_count": 30,
        "category_counts": {"exact_term": 6},
        "split_counts": {"calibration": 15, "final": 15},
        "splits": {"all": {}, "calibration": {}, "final": {}},
        "failures": {},
        "latency_ms": None,
        "memory": {"cuda_available": False},
        "models": {"encoder": "fake", "reranker": "fake"},
    }
    results = {"schema_version": RETRIEVAL_EXPERIMENT_SCHEMA_VERSION, "question_results": []}
    return config, metrics, results


def test_write_and_read_only_load_retrieval_artifacts_with_unified_schema(tmp_path: Path) -> None:
    config, metrics, results = _payloads()
    output_dir = tmp_path / "run"
    record = write_retrieval_artifacts(
        output_dir,
        config=config,
        metrics=metrics,
        results=results,
        artifact_path="artifacts/experiments/retrieval/test-run",
        created_at="2026-12-21T00:00:00+00:00",
    )
    assert record["schema_version"] == "railmind-experiment-run-v1"
    assert record["experiment_id"] == RETRIEVAL_EXPERIMENT_ID
    assert record["experiment_group"] == RETRIEVAL_EXPERIMENT_GROUP
    assert record["artifact_files"] == [
        "config.json",
        "experiment_run.json",
        "metrics.json",
        "results.json",
    ]
    assert (output_dir / "experiment_run.json").is_file()
    assert (output_dir / "config.json").is_file()
    assert (output_dir / "metrics.json").is_file()
    assert (output_dir / "results.json").is_file()
    before = (output_dir / "experiment_run.json").read_bytes()

    loaded = load_retrieval_experiment(output_dir)
    assert loaded["record"] == record
    assert loaded["config"] == config
    assert loaded["metrics"] == metrics
    assert loaded["results"] == results
    assert (output_dir / "experiment_run.json").read_bytes() == before

    loaded_file = load_retrieval_experiment(output_dir / "experiment_run.json")
    assert loaded_file == loaded


def test_loader_rejects_malformed_schema_or_missing_retrieval_fields(tmp_path: Path) -> None:
    config, metrics, results = _payloads()
    output_dir = tmp_path / "run"
    record = write_retrieval_artifacts(
        output_dir,
        config=config,
        metrics=metrics,
        results=results,
        artifact_path="artifacts/experiments/retrieval/test-run",
    )

    bad = json.loads(json.dumps(record))
    bad["config"].pop("corpus")
    with pytest.raises(RetrievalArtifactValidationError):
        validate_retrieval_record(bad)

    bad_group = json.loads(json.dumps(record))
    bad_group["experiment_group"] = "nlp"
    with pytest.raises(RetrievalArtifactValidationError):
        validate_retrieval_record(bad_group)

    bad_schema = json.loads(json.dumps(record))
    bad_schema["schema_version"] = "wrong"
    with pytest.raises(RetrievalArtifactValidationError):
        validate_retrieval_record(bad_schema)

    (output_dir / "results.json").unlink()
    with pytest.raises(FileNotFoundError):
        load_retrieval_experiment(output_dir)
