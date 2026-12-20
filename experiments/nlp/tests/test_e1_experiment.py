import json
import math
import socket

import pytest
import torch
from e1.experiment import (
    ARTIFACT_FILES,
    TRAINING_ARTIFACT_FILES,
    run_e1_experiment,
)
from e1.training import select_best_trial_index
from e1_helpers import (
    FIXED_TIME,
    SEED,
    prepare_tiny_e1_dataset,
)
from e1_helpers import read_json as _load_json
from e1_helpers import read_jsonl as _load_jsonl
from risawoz.labels import BIO_LABELS, INTENT_LABELS

from experiments.experiment_artifacts import read_experiment_run


def test_tiny_e1_experiment_writes_artifacts_metrics_history_and_report(tmp_path, monkeypatch):
    dataset = prepare_tiny_e1_dataset(tmp_path)
    project_root = tmp_path / "project"
    project_root.mkdir()
    report_path = tmp_path / "e1_report.md"

    def fail_network(*args, **kwargs):
        raise AssertionError("network call attempted during offline E1 experiment")

    monkeypatch.setattr(socket.socket, "connect", fail_network)
    monkeypatch.setattr(socket, "create_connection", fail_network)
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e1"
    model_dir = project_root / "artifacts" / "models" / "nlp" / "e1"
    result = run_e1_experiment(
        dataset["processed_dir"],
        output_dir,
        model_dir=model_dir,
        seed=SEED,
        config=dataset["config"],
        project_root=project_root,
        invocation="python experiments/nlp/run_e1.py --tiny-test",
        created_at=FIXED_TIME,
        report_path=report_path,
    )

    for name in TRAINING_ARTIFACT_FILES:
        assert (output_dir / name).is_file(), name
    assert not (output_dir / "verification.json").exists()
    for name in (
        "config.json",
        "model.safetensors",
        "heads.safetensors",
        "tokenizer.json",
        "vocab.txt",
        "labels.json",
        "thresholds.json",
        "metadata.json",
    ):
        assert (model_dir / name).is_file(), name
    assert not (model_dir / "pytorch_model.bin").exists()

    config = _load_json(output_dir / "config.json")
    assert config["seed"] == SEED
    assert config["base_model"]["name"] == str(dataset["base_model_dir"])
    assert config["training"]["max_length"] == 64
    assert config["training"]["epochs"] == 3
    assert config["training"]["device"] == "cpu"
    assert config["labels"]["intent_labels"] == list(INTENT_LABELS)
    assert config["labels"]["bio_labels"] == list(BIO_LABELS)
    assert config["data_version"]["splits"]["test"]["sha256"] == dataset["manifest"]["files"][
        "test.jsonl"
    ]["sha256"]
    assert config["data_version"]["splits"]["dev"]["sha256"] == dataset["manifest"]["files"][
        "dev.jsonl"
    ]["sha256"]
    assert config["data_filtering"]["overlong_counts"] == {
        "train": 0,
        "dev": 0,
        "test": 0,
    }
    assert set(config["data_filtering"]["alignment_issue_counts"]) == {
        "train",
        "dev",
        "test",
    }
    assert config["execution"]["command"] == "python experiments/nlp/run_e1.py --tiny-test"
    assert config["environment"]["python"]
    assert config["environment"]["packages"]["torch"] == torch.__version__
    assert config["environment"]["device"] == "cpu"
    assert config["environment"]["amp_used"] is False
    selected = config["selected"]
    assert selected["best_epoch"] in (1, 2, 3)
    assert set(selected["thresholds"]) == set(INTENT_LABELS)
    assert selected["model_dir"] == "artifacts/models/nlp/e1"
    assert selected["freeze_order"].endswith("test_evaluate_once")

    dev_selection = _load_json(output_dir / "dev_selection.json")
    assert dev_selection["split"] == "dev"
    assert dev_selection["primary_metric"] == "dev_intent_macro_f1_tuned"
    assert dev_selection["tie_break"] == config["selection"]["tie_break"]
    assert dev_selection["threshold_grid"] == config["selection"]["threshold_grid"]
    trials = dev_selection["trials"]
    assert [trial["epoch"] for trial in trials] == [1, 2, 3]
    assert sum(1 for trial in trials if trial["selected"]) == 1
    best_index = select_best_trial_index(trials)
    assert trials[best_index]["selected"] is True
    assert dev_selection["selected_epoch"] == trials[best_index]["epoch"]
    assert dev_selection["selected_epoch"] == selected["best_epoch"]
    assert dev_selection["selected_thresholds"] == selected["thresholds"]
    assert set(dev_selection["final_threshold_selection"]) == set(INTENT_LABELS)
    for label in INTENT_LABELS:
        value = dev_selection["selected_thresholds"][label]
        assert value in config["selection"]["threshold_grid"]
        assert dev_selection["final_threshold_selection"][label]["threshold"] == value
        assert set(trials[0]["selected_thresholds"]) == set(INTENT_LABELS)
    assert dev_selection["dev_unmasked_sample_count"] == 2
    assert dev_selection["dev_masked_excluded_count"] == 1

    history = _load_json(output_dir / "training_history.json")
    assert history["epochs_configured"] == 3
    assert history["best_epoch"] == selected["best_epoch"]
    assert history["device"] == "cpu"
    assert history["amp_used"] is False
    assert len(history["entries"]) == 3
    assert sum(1 for entry in history["entries"] if entry["selected"]) == 1
    for entry in history["entries"]:
        for field in (
            "train_loss_total",
            "train_loss_intent",
            "train_loss_slot",
        ):
            assert math.isfinite(entry[field])
        assert entry["train_seconds"] >= 0.0
        assert entry["peak_gpu_memory_mb"] is None
        assert entry["optimizer_steps"] >= 1
        assert entry["learning_rate"] == pytest.approx(2e-5)
        assert "intent_macro_f1" in entry["dev_metrics_tuned"]
        assert "entity_strict_micro_f1" in entry["dev_metrics_tuned"]
    selected_entries = [entry for entry in history["entries"] if entry["selected"]]
    assert selected_entries[0]["epoch"] == selected["best_epoch"]

    metrics = _load_json(output_dir / "metrics.json")
    assert metrics["schema_version"] == "e1-metrics-v1"
    assert metrics["split"] == "test"
    assert metrics["sample_count"] == 5
    assert metrics["evaluated_sample_count"] == 5
    assert metrics["source_sample_count"] == 5
    assert metrics["quarantined_sample_count"] == 0
    assert metrics["overlong_quarantined_count"] == 0
    assert metrics["intent_eval_sample_count"] == 4
    assert metrics["intent_excluded_masked_count"] == 1
    assert 0.0 <= metrics["intent_macro_f1"] <= 1.0
    assert 0.0 <= metrics["intent_micro_f1"] <= 1.0
    assert 0.0 <= metrics["intent_exact_match_rate"] <= 1.0
    assert 0.0 <= metrics["entity_strict_micro_f1"] <= 1.0
    assert 0.0 <= metrics["entity_strict_macro_f1"] <= 1.0
    assert set(metrics["intent"]["labels"]) == set(INTENT_LABELS)
    assert set(metrics["slot"]["by_type"]) == {
        "DEPARTURE",
        "DESTINATION",
        "DATE",
        "TRAIN_TYPE",
        "SEAT_TYPE",
    }
    assert set(metrics["groups"]) == {"short_answer", "multi_attribute", "reference"}
    assert metrics["error_summary"]["total_samples"] == 5
    latency = metrics["latency"]
    assert latency["sample_count"] == 5
    assert latency["warmup_calls"] == 2
    assert latency["device"] == "cpu"
    assert latency["gpu_used"] is False
    assert latency["mean_ms"] is not None and latency["mean_ms"] >= 0.0
    assert latency["p50_ms"] is not None and latency["p95_ms"] is not None
    assert latency["boundary"]

    dev_metrics = _load_json(output_dir / "dev_metrics.json")
    assert dev_metrics["split"] == "dev"
    assert dev_metrics["sample_count"] == 3
    assert dev_metrics["source_sample_count"] == 3
    assert dev_metrics["quarantined_sample_count"] == 0
    assert dev_metrics["intent_eval_sample_count"] == 2
    assert "error_summary" in dev_metrics
    assert set(dev_metrics["groups"]) == {"short_answer", "multi_attribute", "reference"}

    test_predictions = _load_jsonl(output_dir / "predictions_test.jsonl")
    dev_predictions = _load_jsonl(output_dir / "predictions_dev.jsonl")
    assert len(test_predictions) == 5
    assert len(dev_predictions) == 3
    for row in test_predictions + dev_predictions:
        for field in (
            "sample_id",
            "utterance",
            "gold_intent_labels",
            "predicted_intent_labels",
            "predicted_intent_multi_hot",
            "gold_entities",
            "predicted_entities",
            "predicted_char_labels",
            "gold_char_labels",
            "intent_probabilities",
            "intent_thresholds",
            "groups",
            "intent_loss_mask",
        ):
            assert field in row, field
        assert len(row["predicted_char_labels"]) == len(row["utterance"])
        assert set(row["intent_probabilities"]) == set(INTENT_LABELS)
        assert row["intent_thresholds"] == pytest.approx(selected["thresholds"])
    error_cases = _load_jsonl(output_dir / "error_cases.jsonl")
    error_cases_dev = _load_jsonl(output_dir / "error_cases_dev.jsonl")
    assert all(case["error_categories"] for case in error_cases + error_cases_dev)
    assert _load_jsonl(output_dir / "quarantine.jsonl") == []
    alignment = _load_json(output_dir / "alignment_issues.json")
    assert alignment["schema_version"] == "e1-alignment-issues-v1"
    assert alignment["total_count"] == len(alignment["issues"])
    assert set(alignment["by_split"]) == {"train", "dev", "test"}
    assert set(alignment["by_reason"]) == set(alignment["by_reason"])

    run_record = read_experiment_run(output_dir)
    assert run_record["experiment_id"] == "nlp-e1"
    assert run_record["experiment_group"] == "nlp"
    assert run_record["name"] == "E1"
    assert run_record["artifact_path"] == "artifacts/experiments/nlp/e1"
    assert run_record["created_at"] == FIXED_TIME
    assert run_record["metrics"] == metrics
    assert "verification.json" in run_record["artifact_files"]
    assert set(run_record["artifact_files"]) == set(ARTIFACT_FILES)
    assert list(result["experiment_run"]["artifact_files"]) == list(ARTIFACT_FILES)

    labels = _load_json(model_dir / "labels.json")
    assert labels["intent_labels"] == list(INTENT_LABELS)
    assert labels["bio_labels"] == list(BIO_LABELS)
    saved_thresholds = _load_json(model_dir / "thresholds.json")["thresholds"]
    assert saved_thresholds == selected["thresholds"]
    metadata = _load_json(model_dir / "metadata.json")
    assert metadata["seed"] == SEED
    assert metadata["best_epoch"] == selected["best_epoch"]
    assert metadata["labels"]["intent_labels"] == list(INTENT_LABELS)
    assert str(dataset["manifest"]["files"]["test.jsonl"]["sha256"]) not in json.dumps(
        metadata, ensure_ascii=False
    )

    report = report_path.read_text(encoding="utf-8")
    for keyword in (
        "E1",
        "MacBERT",
        "意图宏平均 F1",
        "严格实体 F1",
        "延迟",
        "分组",
        "错误案例",
        "对齐",
        "超长",
        "加载复现验证",
        "未测项",
        "DeepSeek",
        "python experiments/nlp/run_e1.py --tiny-test",
        str(SEED),
    ):
        assert keyword in report, keyword
    assert "尚未运行" in report or "待运行" in report


