import json

import pytest
import torch
from e1.verify import verify_saved_artifacts
from e1_helpers import (
    FIXED_TIME,
    mutate_test_labels,
    prepare_tiny_e1_dataset,
)
from e1_helpers import read_json as _load_json
from e1_helpers import read_jsonl as _load_jsonl
from e1_helpers import run_tiny_e1 as _run
from safetensors.torch import load_file


def test_verification_only_reproduces_saved_artifact_and_detects_tamper(tmp_path):
    dataset = prepare_tiny_e1_dataset(tmp_path)
    report_path = tmp_path / "report.md"
    project_root, output_dir, model_dir, _ = _run(
        tmp_path, dataset, report_path=report_path
    )
    verification = verify_saved_artifacts(
        dataset["processed_dir"],
        output_dir,
        model_dir=model_dir,
        device="cpu",
        project_root=project_root,
        invocation="python experiments/nlp/run_e1.py --verify-only --tiny-test",
        created_at=FIXED_TIME,
        report_path=report_path,
    )
    verification_path = output_dir / "verification.json"
    assert verification_path.is_file()
    assert verification == _load_json(verification_path)
    assert verification["schema_version"] == "e1-verification-v1"
    assert verification["device"] == "cpu"
    assert verification["labels_verified"] is True
    assert verification["saved_thresholds_match_config"] is True
    saved_thresholds = _load_json(model_dir / "thresholds.json")["thresholds"]
    assert verification["restored_thresholds"] == saved_thresholds
    assert verification["fully_reproduced"] is True
    assert verification["all_metrics_match"] is True
    assert verification["all_predictions_match"] is True
    assert verification["max_probability_abs_diff"] <= 1e-6
    assert verification["max_metric_abs_diff"] <= 1e-9
    assert verification["sample_counts"]["dev"] == {
        "source_sample_count": 3,
        "evaluated_sample_count": 3,
        "quarantined_sample_count": 0,
    }
    assert verification["sample_counts"]["test"] == {
        "source_sample_count": 5,
        "evaluated_sample_count": 5,
        "quarantined_sample_count": 0,
    }
    for split in ("dev", "test"):
        info = verification["splits"][split]
        assert info["predictions_match"] is True
        assert info["metrics_match"] is True
        assert info["quarantine_match"] is True
        assert info["saved_prediction_count"] == info["reproduced_prediction_count"]
        assert info["max_metric_abs_diff"] <= 1e-9

    report = report_path.read_text(encoding="utf-8")
    assert "加载复现验证结果" in report
    assert "完全一致" in report or "一致" in report
    assert "python experiments/nlp/run_e1.py --verify-only --tiny-test" in report

    # Tampering with saved metrics must be detected.
    metrics_path = output_dir / "metrics.json"
    metrics = _load_json(metrics_path)
    metrics["intent_macro_f1"] = round(metrics["intent_macro_f1"] + 0.123456, 6)
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tampered = verify_saved_artifacts(
        dataset["processed_dir"],
        output_dir,
        model_dir=model_dir,
        device="cpu",
        project_root=project_root,
        created_at=FIXED_TIME,
        report_path=report_path,
    )
    assert tampered["fully_reproduced"] is False
    assert tampered["all_metrics_match"] is False
    assert tampered["splits"]["test"]["metrics_match"] is False
    assert "intent_macro_f1" in " ".join(tampered["splits"]["test"]["mismatched_paths"])
    assert tampered["splits"]["dev"]["metrics_match"] is True


def test_deterministic_cpu_rerun_has_identical_selection_predictions_and_weights(tmp_path):
    dataset = prepare_tiny_e1_dataset(tmp_path)
    root_a, out_a, model_a, result_a = _run(tmp_path, dataset, name="project_a")
    root_b, out_b, model_b, result_b = _run(tmp_path, dataset, name="project_b")
    for name in (
        "dev_selection.json",
        "predictions_dev.jsonl",
        "predictions_test.jsonl",
        "error_cases.jsonl",
        "error_cases_dev.jsonl",
    ):
        assert (out_a / name).read_bytes() == (out_b / name).read_bytes(), name
    assert result_a["config"]["selected"] == result_b["config"]["selected"]
    assert result_a["config"]["selected"]["best_epoch"] == result_b["config"]["selected"][
        "best_epoch"
    ]
    metrics_a = _load_json(out_a / "metrics.json")
    metrics_b = _load_json(out_b / "metrics.json")
    for key in ("intent", "slot", "groups", "error_summary", "intent_macro_f1", "sample_count"):
        assert metrics_a[key] == metrics_b[key], key
    history_a = _load_json(out_a / "training_history.json")["entries"]
    history_b = _load_json(out_b / "training_history.json")["entries"]
    for entry_a, entry_b in zip(history_a, history_b, strict=True):
        assert entry_a["selected"] == entry_b["selected"]
        assert entry_a["dev_metrics_tuned"] == entry_b["dev_metrics_tuned"]
        assert entry_a["train_loss_total"] == pytest.approx(entry_b["train_loss_total"], abs=1e-6)
    weights_a = load_file(model_a / "model.safetensors")
    weights_b = load_file(model_b / "model.safetensors")
    assert set(weights_a) == set(weights_b)
    for key in weights_a:
        assert torch.allclose(weights_a[key], weights_b[key], atol=1e-6), key
    heads_a = load_file(model_a / "heads.safetensors")
    heads_b = load_file(model_b / "heads.safetensors")
    for key in heads_a:
        assert torch.allclose(heads_a[key], heads_b[key], atol=1e-6), key


def test_mutating_test_labels_does_not_change_selection_thresholds_or_checkpoint(tmp_path):
    dataset = prepare_tiny_e1_dataset(tmp_path)
    mutated_dir = mutate_test_labels(dataset["processed_dir"], tmp_path / "mutated")
    root_base, out_base, model_base, result_base = _run(
        tmp_path, dataset, name="base_project"
    )
    root_mut, out_mut, model_mut, result_mut = _run(
        tmp_path,
        dataset,
        name="mutated_project",
        processed_dir=mutated_dir,
    )
    assert result_base["dev_selection"] == result_mut["dev_selection"]
    assert result_base["config"]["selected"] == result_mut["config"]["selected"]
    assert (out_base / "dev_selection.json").read_bytes() == (
        out_mut / "dev_selection.json"
    ).read_bytes()
    for name in (
        "predictions_dev.jsonl",
        "error_cases_dev.jsonl",
        "dev_metrics.json",
        "training_history.json",
    ):
        if name == "training_history.json":
            # Only wall-clock timing fields may differ.
            entries_a = _load_json(out_base / name)["entries"]
            entries_b = _load_json(out_mut / name)["entries"]
            for entry_a, entry_b in zip(entries_a, entries_b, strict=True):
                for key in entry_a:
                    if key not in ("train_seconds",):
                        assert entry_a[key] == entry_b[key], key
            continue
        assert (out_base / name).read_bytes() == (out_mut / name).read_bytes(), name
    for name in (
        "model.safetensors",
        "heads.safetensors",
        "thresholds.json",
        "labels.json",
        "metadata.json",
        "config.json",
    ):
        if name == "config.json":
            config_a = _load_json(out_base / name)
            config_b = _load_json(out_mut / name)
            assert config_a["selected"] == config_b["selected"]
            assert config_a["data_version"]["splits"]["test"]["sha256"] != (
                config_b["data_version"]["splits"]["test"]["sha256"]
            )
            assert config_a["data_version"]["splits"]["train"] == (
                config_b["data_version"]["splits"]["train"]
            )
            # Encoder config file inside model dir is also test-independent.
            assert (model_base / name).read_bytes() == (model_mut / name).read_bytes(), name
            continue
        assert (model_base / name).read_bytes() == (model_mut / name).read_bytes(), name
    predictions_base = _load_jsonl(out_base / "predictions_test.jsonl")
    predictions_mut = _load_jsonl(out_mut / "predictions_test.jsonl")
    assert len(predictions_base) == len(predictions_mut)
    for row_a, row_b in zip(predictions_base, predictions_mut, strict=True):
        assert row_b["sample_id"] == row_a["sample_id"]
        assert row_b["predicted_intent_labels"] == row_a["predicted_intent_labels"]
        assert row_b["predicted_intent_multi_hot"] == row_a["predicted_intent_multi_hot"]
        assert row_b["predicted_entities"] == row_a["predicted_entities"]
        assert row_b["predicted_char_labels"] == row_a["predicted_char_labels"]
    metrics_base = _load_json(out_base / "metrics.json")
    metrics_mut = _load_json(out_mut / "metrics.json")
    assert metrics_base != metrics_mut


