"""E0 experiment orchestration: fit on train, select on dev, freeze, evaluate test."""

from __future__ import annotations

import copy
import json
import platform
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import joblib

from experiments.experiment_artifacts import build_experiment_run, write_experiment_run

from .config import (
    DEFAULT_SEED,
    build_config,
)
from .data import (
    build_data_version,
    load_split,
    model_input_utterance,
    verify_processed_dataset,
)
from .evaluation import (
    attach_evaluation_metadata,
    build_error_cases,
    evaluate_predictions,
    measure_latency,
    predict_utterances,
    summarize_errors,
)
from .intent import IntentModel, train_and_select_intent
from .lexicon import SlotExtractor, build_slot_lexicon

REPO_ROOT = Path(__file__).resolve().parents[3]

_TRACKED_PACKAGES = (
    "numpy",
    "scikit-learn",
    "scipy",
    "joblib",
    "threadpoolctl",
    "cloudpickle",
    "narwhals",
)

ARTIFACT_FILES = (
    "config.json",
    "dev_selection.json",
    "model.joblib",
    "lexicon.json",
    "metrics.json",
    "dev_metrics.json",
    "predictions_dev.jsonl",
    "predictions_test.jsonl",
    "error_cases.jsonl",
    "error_cases_dev.jsonl",
    "experiment_run.json",
)


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(
                json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )


def collect_environment() -> dict[str, Any]:
    packages = {}
    for name in _TRACKED_PACKAGES:
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    return {
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "packages": packages,
    }


def run_e0_experiment(
    processed_dir: str | Path,
    output_dir: str | Path,
    *,
    seed: int = DEFAULT_SEED,
    config: dict[str, Any] | None = None,
    project_root: str | Path = REPO_ROOT,
    invocation: str | None = None,
    created_at: str | None = None,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run E0 end-to-end and write reproducible artifacts and optional report."""
    processed_dir = Path(processed_dir)
    output_dir = Path(output_dir)
    project_root = Path(project_root)
    timestamp = (
        created_at
        if created_at is not None
        else datetime.now(UTC).isoformat(timespec="seconds")
    )
    effective_config = copy.deepcopy(config) if config is not None else build_config(seed)
    effective_config["seed"] = int(seed)
    effective_config["execution"] = {
        "command": invocation,
        "created_at": timestamp,
    }
    effective_config["environment"] = collect_environment()

    manifest = verify_processed_dataset(processed_dir, splits=("train", "dev", "test"))
    effective_config["data_version"] = build_data_version(
        processed_dir, manifest, project_root
    )

    # 1) Fit and select using train/dev only.
    train_records = load_split(processed_dir, "train")
    dev_records = load_split(processed_dir, "dev")
    lexicon = build_slot_lexicon(train_records)
    slot_extractor = SlotExtractor(lexicon)
    selection_result = train_and_select_intent(train_records, dev_records, effective_config)
    intent_model: IntentModel = selection_result["model"]
    selection = selection_result["selection"]

    # 2) Freeze model, lexicon, and thresholds before touching test.
    effective_config["selected"] = {
        "candidate_index": selection["selected_candidate_index"],
        "candidate_id": selection["selected_candidate_id"],
        "vectorizer": copy.deepcopy(selection["selected_vectorizer"]),
        "classifier": copy.deepcopy(selection["selected_classifier"]),
        "thresholds": copy.deepcopy(selection["selected_thresholds"]),
        "model_version": effective_config["model_version"],
        "lexicon_version": effective_config["lexicon_version"],
        "lexicon_hash": lexicon["hash"],
        "freeze_order": "train_fit -> dev_select -> freeze -> test_evaluate_once",
    }

    # 3) Test split is loaded only after the frozen model/thresholds exist.
    test_records = load_split(processed_dir, "test")
    dev_utterances = [model_input_utterance(record) for record in dev_records]
    dev_predictions = attach_evaluation_metadata(
        dev_records,
        predict_utterances(
            dev_utterances,
            intent_model=intent_model,
            slot_extractor=slot_extractor,
        ),
        split="dev",
        grouping_config=effective_config["grouping"],
    )
    test_utterances = [model_input_utterance(record) for record in test_records]
    test_predictions = attach_evaluation_metadata(
        test_records,
        predict_utterances(
            test_utterances,
            intent_model=intent_model,
            slot_extractor=slot_extractor,
        ),
        split="test",
        grouping_config=effective_config["grouping"],
    )
    dev_metrics = evaluate_predictions(
        dev_records, dev_predictions, effective_config["grouping"]
    )
    test_metrics = evaluate_predictions(
        test_records, test_predictions, effective_config["grouping"]
    )
    warmup_texts = [model_input_utterance(record) for record in train_records]
    test_metrics["latency"] = measure_latency(
        test_records,
        warmup_texts,
        intent_model=intent_model,
        slot_extractor=slot_extractor,
        warmup_calls=int(effective_config["latency"]["warmup_calls"]),
        boundary=str(effective_config["latency"]["boundary"]),
        timer_name=str(effective_config["latency"]["timer"]),
    )
    test_error_cases = build_error_cases(test_predictions)
    dev_error_cases = build_error_cases(dev_predictions)
    test_metrics["error_summary"] = summarize_errors(test_error_cases, test_predictions)
    dev_metrics["error_summary"] = summarize_errors(dev_error_cases, dev_predictions)

    # 4) Write artifacts.
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(output_dir / "config.json", effective_config)
    _write_json(output_dir / "dev_selection.json", selection)
    _write_json(output_dir / "lexicon.json", lexicon)
    joblib.dump(
        {
            "intent_model": intent_model,
            "slot_extractor": slot_extractor,
            "lexicon": lexicon,
            "thresholds": intent_model.threshold_map(),
            "config": {
                "seed": effective_config["seed"],
                "model_version": effective_config["model_version"],
                "lexicon_version": effective_config["lexicon_version"],
                "data_version": effective_config["data_version"],
            },
        },
        output_dir / "model.joblib",
    )
    _write_jsonl(output_dir / "predictions_dev.jsonl", dev_predictions)
    _write_jsonl(output_dir / "predictions_test.jsonl", test_predictions)
    _write_jsonl(output_dir / "error_cases.jsonl", test_error_cases)
    _write_jsonl(output_dir / "error_cases_dev.jsonl", dev_error_cases)
    _write_json(output_dir / "metrics.json", test_metrics)
    _write_json(output_dir / "dev_metrics.json", dev_metrics)

    try:
        artifact_path = output_dir.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(
            f"output_dir must be inside project_root ({project_root}): {output_dir}"
        ) from exc
    run_record = build_experiment_run(
        experiment_id=effective_config["experiment_id"],
        experiment_group=effective_config["experiment_group"],
        name="E0",
        config=effective_config,
        metrics=test_metrics,
        artifact_path=artifact_path,
        created_at=timestamp,
        artifact_files=list(ARTIFACT_FILES),
        description=(
            "E0 传统 NLP 基线：当前句字符 TF-IDF + 一对多逻辑回归与词典规则槽位抽取"
        ),
    )
    write_experiment_run(output_dir, run_record)

    result = {
        "config": effective_config,
        "dev_selection": selection,
        "dev_metrics": dev_metrics,
        "metrics": test_metrics,
        "error_cases": test_error_cases,
        "experiment_run": run_record,
        "artifact_dir": output_dir.as_posix(),
        "artifact_path": artifact_path,
        "lexicon": lexicon,
    }
    if report_path is not None:
        from .report import render_e0_report

        report_path = Path(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            render_e0_report(result), encoding="utf-8", newline="\n"
        )
    return result
