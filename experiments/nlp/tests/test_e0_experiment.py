import json
import socket
from pathlib import Path

import joblib
import pytest
from e0.experiment import ARTIFACT_FILES, run_e0_experiment
from e0_helpers import prepare_synthetic_processed, tiny_config
from risawoz.labels import INTENT_LABELS

from experiments.experiment_artifacts import read_experiment_run, read_experiment_runs

SEED = 20261220
FIXED_TIME = "2026-12-20T00:00:00+00:00"


def _load_jsonl(path: Path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run(tmp_path, project_root, name="run_a", report_path=None, processed_dir=None):
    if processed_dir is None:
        processed_dir, manifest = prepare_synthetic_processed(tmp_path)
    else:
        manifest = json.loads((processed_dir / "manifest.json").read_text(encoding="utf-8"))
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e0"
    result = run_e0_experiment(
        processed_dir,
        output_dir,
        seed=SEED,
        config=tiny_config(SEED),
        project_root=project_root,
        created_at=FIXED_TIME,
        report_path=report_path,
    )
    return output_dir, result, manifest


def test_experiment_writes_unified_artifacts_predictions_errors_and_report(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    report_path = tmp_path / "e0_report.md"
    output_dir, result, manifest = _run(
        tmp_path, project_root, report_path=report_path
    )
    for name in ARTIFACT_FILES:
        assert (output_dir / name).is_file(), name

    config = json.loads((output_dir / "config.json").read_text(encoding="utf-8"))
    assert config["seed"] == SEED
    assert config["model_version"] == "e0-char-tfidf-ovr-lr-v1"
    assert config["lexicon_version"] == "e0-slot-lexicon-v1"
    assert config["selected"]["candidate_index"] == 0
    assert set(config["selected"]["thresholds"]) == set(INTENT_LABELS)
    assert config["data_version"]["splits"]["test"]["sha256"] == manifest["files"][
        "test.jsonl"
    ]["sha256"]
    assert config["data_version"]["label_versions"]["intent"] == "risawoz-train-intent-v1"
    assert config["environment"]["packages"]["numpy"]

    dev_selection = json.loads(
        (output_dir / "dev_selection.json").read_text(encoding="utf-8")
    )
    assert dev_selection["split"] == "dev"
    assert len(dev_selection["candidates"]) == 1
    assert dev_selection["selected_candidate_index"] == 0
    assert set(dev_selection["selected_thresholds"]) == set(INTENT_LABELS)

    test_metrics = json.loads((output_dir / "metrics.json").read_text(encoding="utf-8"))
    assert test_metrics["split"] == "test"
    assert test_metrics["sample_count"] == manifest["splits"]["test"]["processed_count"]
    assert test_metrics["intent_eval_sample_count"] == test_metrics["sample_count"] - 1
    assert test_metrics["intent_excluded_masked_count"] == 1
    assert 0.0 <= test_metrics["intent_macro_f1"] <= 1.0
    assert 0.0 <= test_metrics["intent_exact_match_rate"] <= 1.0
    assert 0.0 <= test_metrics["entity_strict_micro_f1"] <= 1.0
    assert "latency" in test_metrics
    assert test_metrics["latency"]["sample_count"] == test_metrics["sample_count"]
    assert test_metrics["latency"]["boundary"]
    assert set(test_metrics["groups"]) == {"short_answer", "multi_attribute", "reference"}
    assert test_metrics["groups"]["short_answer"]["sample_count"] >= 1
    assert test_metrics["groups"]["multi_attribute"]["sample_count"] >= 1
    assert test_metrics["groups"]["reference"]["sample_count"] >= 1
    assert "error_summary" in test_metrics

    test_predictions = _load_jsonl(output_dir / "predictions_test.jsonl")
    assert len(test_predictions) == test_metrics["sample_count"]
    first = test_predictions[0]
    for field in (
        "sample_id",
        "utterance",
        "gold_intent_labels",
        "predicted_intent_labels",
        "gold_entities",
        "predicted_entities",
        "predicted_char_labels",
        "intent_probabilities",
        "groups",
    ):
        assert field in first
    # Every stored prediction uses the frozen 11-class BIO sequence.
    for prediction in test_predictions:
        assert len(prediction["predicted_char_labels"]) == len(prediction["utterance"])
    error_cases = _load_jsonl(output_dir / "error_cases.jsonl")
    for case in error_cases:
        assert case["error_categories"]
        assert "error_details" in case

    record = read_experiment_run(output_dir)
    assert record["experiment_id"] == "nlp-e0"
    assert record["experiment_group"] == "nlp"
    assert record["artifact_path"] == "artifacts/experiments/nlp/e0"
    assert record["created_at"] == FIXED_TIME
    assert record["config"]["seed"] == SEED
    assert record["metrics"]["intent_macro_f1"] == test_metrics["intent_macro_f1"]
    runs = read_experiment_runs(project_root / "artifacts")
    assert len(runs) == 1 and runs[0]["experiment_id"] == "nlp-e0"

    saved_model = joblib.load(output_dir / "model.joblib")
    probabilities = saved_model["intent_model"].predict_proba_texts(["杭州到厦门票价"])
    assert probabilities.shape == (1, len(INTENT_LABELS))
    assert saved_model["thresholds"] == config["selected"]["thresholds"]
    assert saved_model["lexicon"]["version"] == "e0-slot-lexicon-v1"

    report = report_path.read_text(encoding="utf-8")
    assert "E0" in report
    assert "意图宏平均 F1" in report
    assert "严格实体 F1" in report
    assert "延迟" in report
    assert "分组" in report
    assert "错误案例" in report
    assert "未测项" in report
    assert str(SEED) in report


def test_experiment_rerun_is_deterministic_for_predictions_and_selection(tmp_path):
    project_root_a = tmp_path / "project_a"
    project_root_b = tmp_path / "project_b"
    project_root_a.mkdir()
    project_root_b.mkdir()
    processed_dir, _ = prepare_synthetic_processed(tmp_path)
    out_a, result_a, _ = _run(
        tmp_path, project_root_a, processed_dir=processed_dir
    )
    out_b, result_b, _ = _run(
        tmp_path, project_root_b, processed_dir=processed_dir
    )
    for name in (
        "predictions_test.jsonl",
        "predictions_dev.jsonl",
        "error_cases.jsonl",
        "error_cases_dev.jsonl",
        "dev_selection.json",
        "lexicon.json",
        "config.json",
    ):
        assert (out_a / name).read_bytes() == (out_b / name).read_bytes(), name
    for key in ("intent", "slot", "groups", "error_summary", "intent_macro_f1"):
        assert result_a["metrics"][key] == result_b["metrics"][key], key
    model_a = joblib.load(out_a / "model.joblib")
    model_b = joblib.load(out_b / "model.joblib")
    probs_a = model_a["intent_model"].predict_proba_texts(["上海到北京", "那这趟呢"])
    probs_b = model_b["intent_model"].predict_proba_texts(["上海到北京", "那这趟呢"])
    assert (probs_a == probs_b).all()


def test_experiment_runs_offline_without_network_calls(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    processed_dir, _ = prepare_synthetic_processed(tmp_path)

    def fail_network(*args, **kwargs):
        raise AssertionError("network call attempted during offline E0 experiment")

    monkeypatch.setattr(socket.socket, "connect", fail_network)
    monkeypatch.setattr(socket, "create_connection", fail_network)
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e0"
    result = run_e0_experiment(
        processed_dir,
        output_dir,
        seed=SEED,
        config=tiny_config(SEED),
        project_root=project_root,
        created_at=FIXED_TIME,
    )
    assert result["metrics"]["sample_count"] > 0
    assert (output_dir / "experiment_run.json").is_file()


def test_cli_writes_artifacts_and_report_readable_by_shared_reader(tmp_path, capsys):
    import run_e0

    project_root = tmp_path / "project"
    project_root.mkdir()
    processed_dir, manifest = prepare_synthetic_processed(tmp_path)
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e0"
    report_path = tmp_path / "report.md"
    exit_code = run_e0.main(
        [
            "--processed-dir",
            str(processed_dir),
            "--output-dir",
            str(output_dir),
            "--seed",
            str(SEED),
            "--project-root",
            str(project_root),
            "--report",
            str(report_path),
        ]
    )
    assert exit_code == 0
    record = read_experiment_run(output_dir)
    assert record["experiment_group"] == "nlp"
    assert record["artifact_path"] == "artifacts/experiments/nlp/e0"
    assert (output_dir / "predictions_test.jsonl").is_file()
    assert (output_dir / "error_cases.jsonl").is_file()
    assert report_path.is_file()
    printed = json.loads(capsys.readouterr().out)
    assert printed["experiment_id"] == "nlp-e0"
    assert printed["metrics"]["intent_macro_f1"] == pytest.approx(
        record["metrics"]["intent_macro_f1"]
    )
    assert "experiment_run.json" in printed["artifact_files"]
