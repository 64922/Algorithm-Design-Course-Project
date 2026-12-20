import json

import pytest
from e1.verify import verify_saved_artifacts
from e1_helpers import (
    FIXED_TIME,
    SEED,
    append_overlong_records,
    prepare_tiny_e1_dataset,
)
from e1_helpers import read_json as _load_json
from e1_helpers import read_jsonl as _load_jsonl
from e1_helpers import run_tiny_e1 as _run

from experiments.experiment_artifacts import read_experiment_run


def test_overlong_records_are_quarantined_from_train_dev_and_test_with_explicit_counts(tmp_path):
    dataset = prepare_tiny_e1_dataset(tmp_path)
    overlong_dir = append_overlong_records(
        dataset["processed_dir"],
        tmp_path / "overlong",
        max_length=dataset["config"]["training"]["max_length"],
        splits=("train", "dev", "test"),
    )
    project_root, output_dir, model_dir, result = _run(
        tmp_path, dataset, name="overlong_project", processed_dir=overlong_dir
    )
    quarantine = _load_jsonl(output_dir / "quarantine.jsonl")
    assert len(quarantine) == 3
    by_split = {row["split"]: row for row in quarantine}
    assert set(by_split) == {"train", "dev", "test"}
    for split, row in by_split.items():
        assert row["sample_id"] == f"{split}:overlong:0"
        assert row["reason"] == "overlong"
        assert row["max_length"] == 64
        assert row["token_length"] > 64
    config = _load_json(output_dir / "config.json")
    assert config["data_filtering"]["overlong_counts"] == {
        "train": 1,
        "dev": 1,
        "test": 1,
    }
    metrics = _load_json(output_dir / "metrics.json")
    assert metrics["source_sample_count"] == 6
    assert metrics["evaluated_sample_count"] == 5
    assert metrics["sample_count"] == 5
    assert metrics["quarantined_sample_count"] == 1
    assert metrics["overlong_quarantined_count"] == 1
    assert metrics["latency"]["sample_count"] == 5
    dev_metrics = _load_json(output_dir / "dev_metrics.json")
    assert dev_metrics["source_sample_count"] == 4
    assert dev_metrics["sample_count"] == 3
    assert dev_metrics["quarantined_sample_count"] == 1
    predictions = _load_jsonl(output_dir / "predictions_test.jsonl")
    assert len(predictions) == 5
    assert all(row["sample_id"] != "test:overlong:0" for row in predictions)
    dev_predictions = _load_jsonl(output_dir / "predictions_dev.jsonl")
    assert all(row["sample_id"] != "dev:overlong:0" for row in dev_predictions)

    verification = verify_saved_artifacts(
        overlong_dir,
        output_dir,
        model_dir=model_dir,
        device="cpu",
        project_root=project_root,
        created_at=FIXED_TIME,
    )
    assert verification["fully_reproduced"] is True
    assert verification["sample_counts"]["test"] == {
        "source_sample_count": 6,
        "evaluated_sample_count": 5,
        "quarantined_sample_count": 1,
    }
    assert verification["splits"]["test"]["quarantine_match"] is True

    report_path = tmp_path / "overlong_report.md"
    from e1.report import write_e1_report

    write_e1_report(output_dir, report_path)
    report = report_path.read_text(encoding="utf-8")
    assert "test:overlong:0" in report
    assert "train:overlong:0" in report


def test_cli_runs_tiny_experiment_and_verify_only_and_rejects_bad_epochs(tmp_path, capsys):
    import run_e1

    dataset = prepare_tiny_e1_dataset(tmp_path)
    project_root = tmp_path / "project"
    project_root.mkdir()
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e1"
    model_dir = project_root / "artifacts" / "models" / "nlp" / "e1"
    report_path = tmp_path / "cli_report.md"
    exit_code = run_e1.main(
        [
            "--processed-dir",
            str(dataset["processed_dir"]),
            "--output-dir",
            str(output_dir),
            "--model-dir",
            str(model_dir),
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
            "--report",
            str(report_path),
        ]
    )
    assert exit_code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["experiment_id"] == "nlp-e1"
    assert printed["best_epoch"] in (1, 2, 3)
    assert printed["metrics"]["sample_count"] == 5
    assert printed["model_dir"].endswith("artifacts/models/nlp/e1")
    read_experiment_run(output_dir)
    assert report_path.is_file()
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

    verify_code = run_e1.main(
        [
            "--verify-only",
            "--processed-dir",
            str(dataset["processed_dir"]),
            "--output-dir",
            str(output_dir),
            "--model-dir",
            str(model_dir),
            "--device",
            "cpu",
            "--project-root",
            str(project_root),
            "--report",
            str(report_path),
        ]
    )
    assert verify_code == 0
    verify_printed = json.loads(capsys.readouterr().out)
    assert verify_printed["verification"]["fully_reproduced"] is True
    assert (output_dir / "verification.json").is_file()
    assert "加载复现验证结果" in report_path.read_text(encoding="utf-8")

    # Tampered saved metrics make verify-only fail with non-zero exit code.
    metrics_path = output_dir / "metrics.json"
    metrics = _load_json(metrics_path)
    metrics["entity_strict_micro_f1"] = round(metrics["entity_strict_micro_f1"] + 0.2, 6)
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    failed_code = run_e1.main(
        [
            "--verify-only",
            "--processed-dir",
            str(dataset["processed_dir"]),
            "--output-dir",
            str(output_dir),
            "--model-dir",
            str(model_dir),
            "--device",
            "cpu",
            "--project-root",
            str(project_root),
        ]
    )
    assert failed_code != 0
    capsys.readouterr()

    with pytest.raises(SystemExit):
        run_e1.main(["--epochs", "2"])
