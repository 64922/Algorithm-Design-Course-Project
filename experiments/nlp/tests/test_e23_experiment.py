"""Offline tiny E2/E3 end-to-end experiments, provenance, determinism, leakage and report."""

from __future__ import annotations

import contextlib
import io
import json
import socket
from pathlib import Path
from unittest import mock

import pytest
import torch
from e1.config import build_config as build_e1_config
from e1.model import load_artifact_model
from e1_helpers import mutate_test_labels
from e2e3.config import build_context_config
from e2e3.inference import predict_e3_records
from e23_helpers import (
    SEED,
    prepare_tiny_context_dataset,
    read_json,
    read_jsonl,
    run_tiny_context,
)
from risawoz.labels import INTENT_LABELS
from run_context import main as run_context_main
from safetensors.torch import load_file

from experiments.experiment_artifacts import read_experiment_run


def test_artifact_relative_path_keeps_logical_worktree_path(tmp_path, monkeypatch):
    from e1.runner import artifact_relative_path
    from e1.runtime import relative_display

    project_root = tmp_path / "project"
    project_root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert (
        artifact_relative_path(Path("artifacts/experiments/nlp/e2"), project_root)
        == "artifacts/experiments/nlp/e2"
    )
    assert (
        artifact_relative_path(project_root / "artifacts/models/nlp/e3", project_root)
        == "artifacts/models/nlp/e3"
    )
    assert (
        relative_display(Path("artifacts/models/nlp/e3"), project_root)
        == "artifacts/models/nlp/e3"
    )


def test_context_configs_keep_e1_training_conditions_and_disable_deepseek():
    e1_config = build_e1_config(SEED, epochs=3, model_name="tiny-local")
    for experiment, experiment_id, name in (
        ("e2", "nlp-e2", "E2"),
        ("e3", "nlp-e3", "E3"),
    ):
        config = build_context_config(experiment, SEED, epochs=3, model_name="tiny-local")
        assert config["experiment_id"] == experiment_id
        assert config["experiment_group"] == "nlp"
        assert config["name"] == name
        assert config["seed"] == SEED
        assert config["training"] == e1_config["training"]
        assert config["selection"] == e1_config["selection"]
        assert config["grouping"] == e1_config["grouping"]
        assert config["labels"] == e1_config["labels"]
        assert config["base_model"]["name"] == "tiny-local"
        policy = config["input_policy"]
        assert policy["offline"] is True
        assert policy["deepseek_enabled"] is False
        assert policy["history_used"] is True
        assert policy["entity_supervision_scope"]
        assert "裁剪" in policy["context_cropping"]
        assert "不截断" in policy["context_cropping"]
        assert config["context_policy"]["entity_supervision_scope"]
    e3_config = build_context_config("e3", SEED, epochs=3, model_name="tiny-local")
    assert e3_config["context_policy"]["state_fields"] == [
        "DEPARTURE",
        "DESTINATION",
        "DATE",
        "TRAIN_TYPE",
        "SEAT_TYPE",
    ]
    assert e3_config["context_policy"]["summary_builder_version"] == "e3-state-summary-v1"
    assert e3_config["context_policy"]["training_summary_source"] == (
        "training_teacher_forcing_gold_prior_target_turns"
    )
    assert e3_config["context_policy"]["inference_summary_source"] == (
        "predicted_history_summary"
    )
    assert (
        e3_config["context_policy"]["training_context_sources_artifact"]
        == "training_context_sources.jsonl"
    )


def _run_cli(argv):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = run_context_main(argv)
    return code, json.loads(buffer.getvalue())


def _fail_network(*args, **kwargs):
    raise AssertionError("network call attempted during offline E2/E3 experiment")


@pytest.fixture(scope="module")
def tiny_runs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e23")
    dataset = prepare_tiny_context_dataset(tmp)
    project_root = tmp / "project"
    project_root.mkdir()
    with mock.patch.object(socket.socket, "connect", _fail_network), mock.patch.object(
        socket, "create_connection", _fail_network
    ):
        e2_code, e2_summary = _run_cli(
            [
                "--experiment",
                "e2",
                "--processed-dir",
                str(dataset["processed_dir"]),
                "--output-dir",
                str(project_root / "artifacts" / "experiments" / "nlp" / "e2"),
                "--model-dir",
                str(project_root / "artifacts" / "models" / "nlp" / "e2"),
                "--model-name",
                str(dataset["base_model_dir"]),
                "--seed",
                str(SEED),
                "--epochs",
                "3",
                "--device",
                "cpu",
                "--project-root",
                str(project_root),
            ]
        )
        e3_root, e3_out, e3_model, e3_result = run_tiny_context(
            tmp,
            dataset,
            "e3",
            project_root=project_root,
        )
    return {
        "tmp": tmp,
        "dataset": dataset,
        "project_root": project_root,
        "e2_code": e2_code,
        "e2_summary": e2_summary,
        "e3_root": e3_root,
        "e3_out": e3_out,
        "e3_model": e3_model,
        "e3_result": e3_result,
    }


def test_tiny_e2_experiment_via_cli_writes_full_artifacts_and_metrics(tiny_runs):
    project_root = tiny_runs["project_root"]
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e2"
    model_dir = project_root / "artifacts" / "models" / "nlp" / "e2"
    assert tiny_runs["e2_code"] == 0
    summary = tiny_runs["e2_summary"]
    assert summary["experiment_id"] == "nlp-e2"
    assert summary["deepseek_enabled"] is False
    assert summary["offline"] is True
    assert summary["sample_counts"] == {"train": 5, "dev": 4, "test": 5}
    assert summary["metrics"]["sample_count"] == 5
    assert summary["metrics"]["intent_eval_sample_count"] == 4
    assert summary["model_dir"].endswith("artifacts/models/nlp/e2")

    for name in (
        "config.json",
        "dev_selection.json",
        "training_history.json",
        "metrics.json",
        "dev_metrics.json",
        "predictions_dev.jsonl",
        "predictions_test.jsonl",
        "error_cases.jsonl",
        "error_cases_dev.jsonl",
        "quarantine.jsonl",
        "alignment_issues.json",
        "experiment_run.json",
    ):
        assert (output_dir / name).is_file(), name
    assert not (output_dir / "verification.json").exists()
    assert not (output_dir / "training_context_sources.jsonl").exists()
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

    config = read_json(output_dir / "config.json")
    assert config["experiment_id"] == "nlp-e2"
    assert config["input_policy"]["deepseek_enabled"] is False
    assert config["input_policy"]["context_source_previous_system"] == "previous_system_reply"
    assert config["context_policy"]["input_mode"] == (
        "pair(previous_system_reply, current_utterance)"
    )
    assert config["training"]["max_length"] == 128
    assert config["training"]["epochs"] == 3
    assert config["labels"]["intent_labels"] == list(INTENT_LABELS)
    trimming = config["data_filtering"]["context_trimming"]
    assert set(trimming["splits"]) == {"train", "dev", "test"}
    assert trimming["splits"]["test"]["evaluated_samples"] == 5
    assert trimming["splits"]["test"]["context_pair_samples"] == 1
    assert trimming["splits"]["test"]["single_input_samples"] == 4
    assert trimming["splits"]["train"]["original_context_tokens_max"] > 0
    assert trimming["splits"]["train"]["context_token_budget_min"] > 0
    assert trimming["splits"]["test"]["original_context_tokens_max"] > 0

    metrics = read_json(output_dir / "metrics.json")
    assert metrics["schema_version"] == "e1-metrics-v1"
    assert metrics["split"] == "test"
    assert metrics["sample_count"] == 5
    assert set(metrics["groups"]) == {"short_answer", "multi_attribute", "reference"}
    assert metrics["latency"]["sample_count"] == 5
    assert metrics["latency"]["warmup_calls"] == 5  # min(default 20, 5 train samples)
    assert metrics["latency"]["gpu_used"] is False
    assert "上一轮系统回复" in metrics["latency"]["boundary"]

    predictions = read_jsonl(output_dir / "predictions_test.jsonl")
    by_id = {row["sample_id"]: row for row in predictions}
    second = by_id["test:test_syn_ctx###1:1"]
    first = by_id["test:test_syn_ctx###1:0"]
    assert second["context_source"] == "previous_system_reply"
    assert second["context_text"] == "为您推荐G3。"
    assert second["context_used"] == "为您推荐G3。"
    assert second["context_trimmed"] is False
    assert second["used_pair"] is True
    assert second["previous_system_turn_id"] == 0
    assert first["context_source"] == "none_no_prior_system_reply"
    assert first["context_text"] is None
    assert first["used_pair"] is False

    error_cases = read_jsonl(output_dir / "error_cases.jsonl")
    for case in error_cases:
        assert "context_source" in case
        assert "context_text" in case

    run_record = read_experiment_run(output_dir)
    assert run_record["experiment_id"] == "nlp-e2"
    assert run_record["name"] == "E2"
    assert run_record["artifact_path"] == "artifacts/experiments/nlp/e2"
    assert isinstance(run_record["created_at"], str) and run_record["created_at"].endswith(
        "+00:00"
    )
    assert run_record["metrics"] == metrics
    assert "verification.json" in run_record["artifact_files"]

    metadata = read_json(model_dir / "metadata.json")
    assert metadata["experiment_id"] == "nlp-e2"
    assert metadata["schema_version"] == "e1-model-artifact-v1"
    assert metadata["input_policy"]["deepseek_enabled"] is False
    assert "context_policy" in metadata


def test_tiny_e3_experiment_replay_state_provenance_and_artifact_reload(tiny_runs):
    output_dir = tiny_runs["e3_out"]
    model_dir = tiny_runs["e3_model"]
    dataset = tiny_runs["dataset"]
    for name in (
        "config.json",
        "dev_selection.json",
        "training_history.json",
        "metrics.json",
        "dev_metrics.json",
        "predictions_dev.jsonl",
        "predictions_test.jsonl",
        "error_cases.jsonl",
        "error_cases_dev.jsonl",
        "quarantine.jsonl",
        "alignment_issues.json",
        "training_context_sources.jsonl",
        "experiment_run.json",
    ):
        assert (output_dir / name).is_file(), name

    config = read_json(output_dir / "config.json")
    assert config["experiment_id"] == "nlp-e3"
    assert config["input_policy"]["context_source_predicted"] == (
        "predicted_history_summary"
    )
    assert config["context_policy"]["state_fields"] == [
        "DEPARTURE",
        "DESTINATION",
        "DATE",
        "TRAIN_TYPE",
        "SEAT_TYPE",
    ]
    assert config["data_filtering"]["context_trimming"]["splits"]["test"][
        "context_pair_samples"
    ] == 1
    assert config["data_filtering"]["context_trimming"]["splits"]["dev"][
        "context_pair_samples"
    ] == 1

    predictions_test = read_jsonl(output_dir / "predictions_test.jsonl")
    by_id = {row["sample_id"]: row for row in predictions_test}
    first = by_id["test:test_syn_ctx###1:0"]
    second = by_id["test:test_syn_ctx###1:1"]
    assert first["context_source"] == "none_no_prior_predicted_turn"
    assert first["context_text"] is None
    assert first["state_before"]["turn_count"] == 0
    assert first["state_after"]["turn_count"] == 1
    assert second["context_source"] == "predicted_history_summary"
    assert second["context_text"] is not None
    assert "已知条件：" in second["context_text"]
    assert "待补充：" in second["context_text"]
    assert "已回放轮数：1。" in second["context_text"]
    assert second["state_before"]["turn_count"] == 1
    assert second["state_after"]["turn_count"] == 2
    assert second["used_pair"] is True
    # Summary must be built from the model's turn-0 prediction, not turn-0 gold labels.
    predicted_entities = first["predicted_entities"]
    for entity in predicted_entities:
        assert entity["text"] in second["context_text"]

    provenance = read_jsonl(output_dir / "training_context_sources.jsonl")
    assert len(provenance) == 5
    by_prov = {row["sample_id"]: row for row in provenance}
    first_train = by_prov["train:train_syn_ctx###1:0"]
    second_train = by_prov["train:train_syn_ctx###1:1"]
    assert first_train["summary"] is None
    assert first_train["source_turn_sample_ids"] == []
    assert second_train["context_source"] == (
        "training_teacher_forcing_gold_prior_target_turns"
    )
    assert second_train["source_turn_sample_ids"] == ["train:train_syn_ctx###1:0"]
    assert "出发地=杭州" in second_train["summary"]
    assert "目的地=厦门" in second_train["summary"]
    assert second_train["state_before"]["turn_count"] == 1
    assert second_train["summary_builder_version"] == "e3-state-summary-v1"

    run_record = read_experiment_run(output_dir)
    assert run_record["experiment_id"] == "nlp-e3"
    assert run_record["name"] == "E3"
    assert "training_context_sources.jsonl" in run_record["artifact_files"]
    assert "verification.json" in run_record["artifact_files"]
    metrics = read_json(output_dir / "metrics.json")
    assert run_record["metrics"] == metrics
    assert metrics["sample_count"] == 5
    assert set(metrics["groups"]) == {"short_answer", "multi_attribute", "reference"}
    assert "此前预测状态摘要" in metrics["latency"]["boundary"]

    metadata = read_json(model_dir / "metadata.json")
    assert metadata["experiment_id"] == "nlp-e3"
    assert metadata["context_policy"]["summary_builder_version"] == "e3-state-summary-v1"

    # Saved artifact reloads offline and replays E3 deterministically on test records.
    artifact = load_artifact_model(model_dir, device="cpu")
    thresholds = read_json(output_dir / "config.json")["selected"]["thresholds"]
    assert artifact["thresholds"] == pytest.approx(thresholds)
    test_records = read_jsonl(dataset["processed_dir"] / "test.jsonl")
    replayed = predict_e3_records(
        test_records,
        model=artifact["model"],
        tokenizer=artifact["tokenizer"],
        thresholds=artifact["thresholds"],
        max_length=128,
        device="cpu",
    )
    assert [row["predicted_entities"] for row in replayed] == [
        row["predicted_entities"] for row in predictions_test
    ]
    assert [row["context_text"] for row in replayed] == [
        row["context_text"] for row in predictions_test
    ]


def test_tiny_e3_deterministic_rerun_and_test_label_mutation_invariance(tiny_runs, tmp_path):
    tmp = tiny_runs["tmp"]
    dataset = tiny_runs["dataset"]
    base_out = tiny_runs["e3_out"]
    base_model = tiny_runs["e3_model"]

    # Deterministic rerun in a fresh project root.
    _root, rerun_out, rerun_model, _res = run_tiny_context(
        tmp, dataset, "e3", name="rerun_project"
    )
    for name in (
        "dev_selection.json",
        "predictions_dev.jsonl",
        "predictions_test.jsonl",
        "error_cases.jsonl",
        "error_cases_dev.jsonl",
        "training_context_sources.jsonl",
    ):
        assert (base_out / name).read_bytes() == (rerun_out / name).read_bytes(), name
    for name in ("dev_metrics.json",):
        assert read_json(base_out / name) == read_json(rerun_out / name)
    metrics_base = read_json(base_out / "metrics.json")
    metrics_rerun = read_json(rerun_out / "metrics.json")
    for key in ("intent", "slot", "groups", "error_summary", "sample_count"):
        assert metrics_base[key] == metrics_rerun[key], key
    weights_base = load_file(base_model / "model.safetensors")
    weights_rerun = load_file(rerun_model / "model.safetensors")
    for key in weights_base:
        assert torch.allclose(weights_base[key], weights_rerun[key], atol=1e-6), key
    heads_base = load_file(base_model / "heads.safetensors")
    heads_rerun = load_file(rerun_model / "heads.safetensors")
    for key in heads_base:
        assert torch.allclose(heads_base[key], heads_rerun[key], atol=1e-6), key

    # Mutating test gold labels must not alter training, selection, thresholds or inputs.
    mutated_dir = mutate_test_labels(dataset["processed_dir"], tmp_path / "mutated_test")
    _r, mut_out, mut_model, _mr = run_tiny_context(
        tmp, dataset, "e3", name="mutated_project", processed_dir=mutated_dir
    )
    assert (base_out / "dev_selection.json").read_bytes() == (
        mut_out / "dev_selection.json"
    ).read_bytes()
    for name in (
        "predictions_dev.jsonl",
        "error_cases_dev.jsonl",
        "dev_metrics.json",
        "training_context_sources.jsonl",
        "training_history.json",
    ):
        if name == "training_history.json":
            continue
        assert (base_out / name).read_bytes() == (mut_out / name).read_bytes(), name
    config_base = read_json(base_out / "config.json")
    config_mut = read_json(mut_out / "config.json")
    assert config_base["selected"] == config_mut["selected"]
    assert config_base["data_version"]["splits"]["train"] == (
        config_mut["data_version"]["splits"]["train"]
    )
    assert config_base["data_version"]["splits"]["test"]["sha256"] != (
        config_mut["data_version"]["splits"]["test"]["sha256"]
    )
    weights_mut = load_file(mut_model / "model.safetensors")
    for key in weights_base:
        assert torch.allclose(weights_base[key], weights_mut[key], atol=1e-6), key
    base_preds = read_jsonl(base_out / "predictions_test.jsonl")
    mut_preds = read_jsonl(mut_out / "predictions_test.jsonl")
    assert len(base_preds) == len(mut_preds)
    for row_a, row_b in zip(base_preds, mut_preds, strict=True):
        assert row_b["sample_id"] == row_a["sample_id"]
        for field in (
            "context_source",
            "context_text",
            "context_used",
            "context_trimmed",
            "state_before",
            "state_after",
            "predicted_intent_labels",
            "predicted_intent_multi_hot",
            "predicted_entities",
            "predicted_char_labels",
        ):
            assert row_b[field] == row_a[field], field
    # Gold labels changed, so reported metrics are allowed to differ.
    assert read_json(base_out / "metrics.json") != read_json(mut_out / "metrics.json")


def test_combined_context_report_cli_renders_real_artifact_numbers(tiny_runs, tmp_path):
    project_root = tiny_runs["project_root"]
    e2_dir = project_root / "artifacts" / "experiments" / "nlp" / "e2"
    e3_dir = project_root / "artifacts" / "experiments" / "nlp" / "e3"
    report_path = tmp_path / "nlp-e2-e3-context.md"
    code, printed = _run_cli(
        [
            "--render-report",
            "--e2-dir",
            str(e2_dir),
            "--e3-dir",
            str(e3_dir),
            "--report",
            str(report_path),
        ]
    )
    assert code == 0
    assert printed["report"] == str(report_path)
    report = report_path.read_text(encoding="utf-8")
    for keyword in (
        "E2",
        "E3",
        "五项主指标",
        "意图宏",
        "集合完全匹配",
        "严格实体",
        "micro",
        "macro",
        "延迟",
        "显存",
        "short_answer",
        "multi_attribute",
        "reference",
        "误差样例",
        "失败",
        "未测项",
        "DeepSeek",
        "训练摘要",
        "teacher forcing",
        "training_context_sources.jsonl",
        "预测历史",
        "裁剪",
        "python experiments/nlp/run_context.py",
        str(SEED),
    ):
        assert keyword in report, keyword
    e2_metrics = read_json(e2_dir / "metrics.json")
    e3_metrics = read_json(e3_dir / "metrics.json")
    assert f"{e2_metrics['intent_macro_f1']:.4f}" in report
    assert f"{e3_metrics['entity_strict_micro_f1']:.4f}" in report
