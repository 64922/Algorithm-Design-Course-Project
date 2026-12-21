"""E2/E3 config alignment with E1 and artifact path helpers."""

from __future__ import annotations

from pathlib import Path

from e1.config import build_config as build_e1_config
from e2e3.config import build_context_config
from e23_helpers import SEED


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
