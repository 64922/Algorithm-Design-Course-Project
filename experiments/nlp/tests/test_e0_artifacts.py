import copy
import json

import pytest

from experiments.experiment_artifacts import (
    EXPERIMENT_RUN_SCHEMA_VERSION,
    build_experiment_run,
    read_experiment_run,
    read_experiment_runs,
    validate_experiment_run,
    write_experiment_run,
)


def sample_record(experiment_id="nlp-e0", created_at="2026-12-20T00:00:00+00:00"):
    return build_experiment_run(
        experiment_id=experiment_id,
        experiment_group="nlp",
        name="E0",
        config={"seed": 20261220, "model_version": "m1"},
        metrics={"intent_macro_f1": 0.5},
        artifact_path="artifacts/experiments/nlp/e0",
        created_at=created_at,
        artifact_files=["config.json", "metrics.json"],
    )


def test_write_read_and_validate_experiment_run(tmp_path):
    record = sample_record()
    assert record["schema_version"] == EXPERIMENT_RUN_SCHEMA_VERSION
    for field in (
        "experiment_group",
        "config",
        "metrics",
        "artifact_path",
        "created_at",
    ):
        assert field in record
    validate_experiment_run(record)

    run_dir = tmp_path / "artifacts" / "experiments" / "nlp" / "e0"
    written = write_experiment_run(run_dir, record)
    assert written == run_dir / "experiment_run.json"
    assert read_experiment_run(run_dir) == record
    assert read_experiment_run(written) == record


def test_validate_rejects_malformed_records():
    base = sample_record()
    validate_experiment_run(base)

    cases = []
    missing = copy.deepcopy(base)
    missing.pop("metrics")
    cases.append(missing)

    absolute = copy.deepcopy(base)
    absolute["artifact_path"] = "/abs/path"
    cases.append(absolute)

    drive = copy.deepcopy(base)
    drive["artifact_path"] = "C:/tmp/run"
    cases.append(drive)

    parent = copy.deepcopy(base)
    parent["artifact_path"] = "../outside"
    cases.append(parent)

    bad_config = copy.deepcopy(base)
    bad_config["config"] = []
    cases.append(bad_config)

    bad_metrics = copy.deepcopy(base)
    bad_metrics["metrics"] = []
    cases.append(bad_metrics)

    bad_created = copy.deepcopy(base)
    bad_created["created_at"] = "2026-12-20T00:00:00"
    cases.append(bad_created)

    bad_group = copy.deepcopy(base)
    bad_group["experiment_group"] = ""
    cases.append(bad_group)

    bad_schema = copy.deepcopy(base)
    bad_schema["schema_version"] = "other"
    cases.append(bad_schema)

    for record in cases:
        with pytest.raises(ValueError):
            validate_experiment_run(record)


def test_read_experiment_runs_discovers_nested_runs(tmp_path):
    first = sample_record("nlp-e0", "2026-12-20T00:00:00+00:00")
    second = sample_record("nlp-e1", "2026-12-20T01:00:00+00:00")
    write_experiment_run(tmp_path / "nlp" / "e0", first)
    write_experiment_run(tmp_path / "nlp" / "e1", second)
    runs = read_experiment_runs(tmp_path)
    assert [run["experiment_id"] for run in runs] == ["nlp-e0", "nlp-e1"]
    assert json.loads(json.dumps(runs, ensure_ascii=False)) == runs
