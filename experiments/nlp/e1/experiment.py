"""E1 orchestration: train on train, select on dev, freeze, evaluate test once."""

from __future__ import annotations

import copy
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import torch
from e0.data import (
    build_data_version,
    load_split,
    model_input_utterance,
    verify_processed_dataset,
)
from risawoz.labels import INTENT_LABELS

from e1.config import (
    ALIGNMENT_ISSUES_SCHEMA_VERSION,
    DEFAULT_BASE_MODEL,
    DEFAULT_EPOCHS,
    DEFAULT_SEED,
    EXPERIMENT_GROUP,
    EXPERIMENT_ID,
    MODEL_ARTIFACT_SCHEMA_VERSION,
    MODEL_VERSION,
    SELECTION_SCHEMA_VERSION,
    TRAINING_HISTORY_SCHEMA_VERSION,
    build_config,
    labels_payload,
    validate_epochs,
)
from e1.encoding import prepare_split_encoding
from e1.inference import measure_latency, predict_utterances
from e1.model import (
    build_joint_model,
    load_tokenizer,
    save_model_artifact,
)
from e1.runtime import (
    collect_environment,
    filter_evaluated_records,
    relative_display,
    resolve_device,
    segment_metrics,
    write_json,
    write_jsonl,
)
from e1.training import evaluate_dev_trial, set_seed, train_joint_model
from experiments.experiment_artifacts import build_experiment_run, write_experiment_run

REPO_ROOT = Path(__file__).resolve().parents[3]

ARTIFACT_FILES = (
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
    "verification.json",
    "experiment_run.json",
)
TRAINING_ARTIFACT_FILES = tuple(
    name for name in ARTIFACT_FILES if name != "verification.json"
)

def _run_dev_final_and_thresholds(
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    dev_eval_records: Sequence[dict[str, Any]],
    dev_utterances: Sequence[str],
    config: dict[str, Any],
    device: torch.device,
) -> dict[str, Any]:
    training_cfg = config["training"]
    base_thresholds = {label: 0.5 for label in INTENT_LABELS}
    base_predictions = predict_utterances(
        dev_utterances,
        model=model,
        tokenizer=tokenizer,
        thresholds=base_thresholds,
        max_length=int(training_cfg["max_length"]),
        device=device,
        batch_size=int(training_cfg.get("eval_batch_size", 32)),
    )
    final_trial = evaluate_dev_trial(
        dev_eval_records,
        base_predictions,
        list(config["selection"]["threshold_grid"]),
    )
    final_thresholds = final_trial["selected_thresholds"]
    final_predictions = predict_utterances(
        dev_utterances,
        model=model,
        tokenizer=tokenizer,
        thresholds=final_thresholds,
        max_length=int(training_cfg["max_length"]),
        device=device,
        batch_size=int(training_cfg.get("eval_batch_size", 32)),
    )
    return {
        "thresholds": final_thresholds,
        "threshold_selection": final_trial["threshold_selection"],
        "final_dev_metrics_tuned": final_trial["metrics"],
        "predictions": final_predictions,
    }


def run_e1_experiment(
    processed_dir: str | Path,
    output_dir: str | Path,
    *,
    model_dir: str | Path | None = None,
    seed: int = DEFAULT_SEED,
    config: dict[str, Any] | None = None,
    model_name: str = DEFAULT_BASE_MODEL,
    epochs: int = DEFAULT_EPOCHS,
    device: str | None = None,
    project_root: str | Path = REPO_ROOT,
    invocation: str | None = None,
    created_at: str | None = None,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run E1 end-to-end and write artifacts, model artifact, and optional report."""
    experiment_start = time.perf_counter()
    processed_dir = Path(processed_dir)
    output_dir = Path(output_dir)
    project_root = Path(project_root)
    if model_dir is None:
        model_dir = project_root / "artifacts" / "models" / "nlp" / "e1"
    model_dir = Path(model_dir)
    timestamp = (
        created_at
        if created_at is not None
        else datetime.now(UTC).isoformat(timespec="seconds")
    )
    if config is None:
        effective_config = build_config(seed, epochs=validate_epochs(epochs), model_name=model_name)
    else:
        effective_config = copy.deepcopy(config)
        effective_config["seed"] = int(seed)
        if "training" not in effective_config:
            raise ValueError("injected config must contain a training section")
        effective_config["training"]["epochs"] = validate_epochs(
            int(effective_config["training"].get("epochs", epochs))
        )
    effective_config["seed"] = int(seed)
    requested_device = (
        device
        if device is not None
        else effective_config["training"].get("device", "auto")
    )
    resolved_device = resolve_device(requested_device)
    effective_config["training"]["device"] = str(resolved_device)
    use_amp = (
        bool(effective_config["training"].get("use_amp", True))
        and resolved_device.type == "cuda"
    )
    effective_config["training"]["effective_use_amp"] = use_amp
    effective_config["execution"] = {
        "command": invocation,
        "created_at": timestamp,
    }

    verification_path = output_dir / "verification.json"
    if verification_path.exists():
        verification_path.unlink()

    manifest = verify_processed_dataset(processed_dir, splits=("train", "dev", "test"))
    effective_config["data_version"] = build_data_version(
        processed_dir, manifest, project_root
    )

    train_records = load_split(processed_dir, "train")
    dev_records = load_split(processed_dir, "dev")
    set_seed(seed)
    tokenizer = load_tokenizer(effective_config["base_model"]["name"])
    model, base_info = build_joint_model(effective_config["base_model"]["name"])
    effective_config["base_model"]["info"] = base_info
    effective_config["environment"] = collect_environment(
        resolved_device, amp_used=use_amp
    )

    training_cfg = effective_config["training"]
    selection_cfg = effective_config["selection"]
    max_length = int(training_cfg["max_length"])
    train_encoding = prepare_split_encoding(
        train_records, tokenizer, max_length, split="train"
    )
    dev_encoding = prepare_split_encoding(
        dev_records, tokenizer, max_length, split="dev"
    )
    train_eval_records = filter_evaluated_records(
        train_records, train_encoding["quarantine"]
    )
    dev_eval_records = filter_evaluated_records(dev_records, dev_encoding["quarantine"])
    if len(train_eval_records) != len(train_encoding["samples"]):
        raise RuntimeError("train encoding/quarantine count mismatch")
    if len(dev_eval_records) != len(dev_encoding["samples"]):
        raise RuntimeError("dev encoding/quarantine count mismatch")
    dev_utterances = [model_input_utterance(record) for record in dev_eval_records]

    train_result = train_joint_model(
        model=model,
        tokenizer=tokenizer,
        train_samples=train_encoding["samples"],
        dev_records=dev_eval_records,
        dev_utterances=dev_utterances,
        config=effective_config,
        device=resolved_device,
        seed=int(seed),
    )

    # Load best weights are already restored inside train_joint_model; tune
    # per-label thresholds on best-checkpoint dev probabilities and freeze.
    final_dev = _run_dev_final_and_thresholds(
        model=model,
        tokenizer=tokenizer,
        dev_eval_records=dev_eval_records,
        dev_utterances=dev_utterances,
        config=effective_config,
        device=resolved_device,
    )
    final_thresholds = final_dev["thresholds"]
    dev_predictions_raw = final_dev["predictions"]
    dev_enriched, dev_error_cases, dev_metrics = segment_metrics(
        dev_eval_records,
        dev_predictions_raw,
        "dev",
        effective_config["grouping"],
        source_count=len(dev_records),
        quarantine_count=len(dev_encoding["quarantine"]),
        alignment_issue_count=len(dev_encoding["issues"]),
    )

    dev_selection = {
        "schema_version": SELECTION_SCHEMA_VERSION,
        "split": "dev",
        "seed": int(seed),
        "primary_metric": selection_cfg["primary_metric"],
        "tie_break": list(selection_cfg["tie_break"]),
        "epoch_objective": selection_cfg["epoch_objective"],
        "threshold_grid": list(selection_cfg["threshold_grid"]),
        "threshold_objective": selection_cfg["threshold_objective"],
        "threshold_tie_break": list(selection_cfg["threshold_tie_break"]),
        "masked_policy": selection_cfg["masked_policy"],
        "freeze_order": selection_cfg["freeze_order"],
        "test_usage": selection_cfg["test_usage"],
        "dev_unmasked_sample_count": sum(
            1 for record in dev_eval_records if not bool(record["intent_loss_mask"])
        ),
        "dev_masked_excluded_count": sum(
            1 for record in dev_eval_records if bool(record["intent_loss_mask"])
        ),
        "dev_source_sample_count": len(dev_records),
        "dev_evaluated_sample_count": len(dev_eval_records),
        "dev_quarantined_overlong_count": len(dev_encoding["quarantine"]),
        "thresholds_frozen_from": "best checkpoint dev probabilities",
        "test_accessed_before_freeze": False,
        "trials": train_result["trials"],
        "selected_epoch": train_result["best_epoch"],
        "selected_trial_index": train_result["best_index"],
        "selected_thresholds": final_thresholds,
        "final_threshold_selection": final_dev["threshold_selection"],
        "final_dev_metrics_tuned": final_dev["final_dev_metrics_tuned"],
    }

    model_dir_display = relative_display(model_dir, project_root)
    selected = {
        "best_epoch": train_result["best_epoch"],
        "epochs_configured": int(training_cfg["epochs"]),
        "thresholds": copy.deepcopy(final_thresholds),
        "final_dev_metrics_tuned": copy.deepcopy(final_dev["final_dev_metrics_tuned"]),
        "model_version": MODEL_VERSION,
        "base_model": effective_config["base_model"]["name"],
        "model_dir": model_dir_display,
        "freeze_order": selection_cfg["freeze_order"],
    }
    effective_config["selected"] = selected

    # Save frozen best model artifact before the test split is loaded.
    model_metadata = {
        "schema_version": MODEL_ARTIFACT_SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "experiment_id": EXPERIMENT_ID,
        "experiment_group": EXPERIMENT_GROUP,
        "seed": int(seed),
        "base_model": copy.deepcopy(effective_config["base_model"]),
        "labels": labels_payload(),
        "best_epoch": train_result["best_epoch"],
        "epochs_configured": int(training_cfg["epochs"]),
        "max_length": max_length,
        "training": copy.deepcopy(training_cfg),
        "selected_thresholds": copy.deepcopy(final_thresholds),
        "dev_metrics_tuned": copy.deepcopy(final_dev["final_dev_metrics_tuned"]),
        "created_at": timestamp,
        "architecture": (
            "shared MacBERT encoder (add_pooling_layer=False) + linear multi-label "
            "intent head on [CLS] position 0 + linear BIO head on token states"
        ),
        "output_decoding": (
            "token BIO argmax -> tokenizer offsets -> original char BIO and half-open "
            "entity spans read from original utterance"
        ),
    }
    save_model_artifact(
        model_dir,
        model,
        tokenizer,
        thresholds=final_thresholds,
        metadata=model_metadata,
    )

    # Test split is loaded only after model and thresholds are frozen and saved.
    test_records = load_split(processed_dir, "test")
    test_encoding = prepare_split_encoding(
        test_records, tokenizer, max_length, split="test"
    )
    test_eval_records = filter_evaluated_records(
        test_records, test_encoding["quarantine"]
    )
    if len(test_eval_records) != len(test_encoding["samples"]):
        raise RuntimeError("test encoding/quarantine count mismatch")
    test_utterances = [model_input_utterance(record) for record in test_eval_records]
    test_predictions_raw = predict_utterances(
        test_utterances,
        model=model,
        tokenizer=tokenizer,
        thresholds=final_thresholds,
        max_length=max_length,
        device=resolved_device,
        batch_size=int(training_cfg.get("eval_batch_size", 32)),
    )
    test_enriched, test_error_cases, test_metrics = segment_metrics(
        test_eval_records,
        test_predictions_raw,
        "test",
        effective_config["grouping"],
        source_count=len(test_records),
        quarantine_count=len(test_encoding["quarantine"]),
        alignment_issue_count=len(test_encoding["issues"]),
    )
    warmup_texts = [model_input_utterance(record) for record in train_eval_records]
    test_metrics["latency"] = measure_latency(
        test_eval_records,
        warmup_texts,
        model=model,
        tokenizer=tokenizer,
        thresholds=final_thresholds,
        max_length=max_length,
        device=resolved_device,
        warmup_calls=int(effective_config["latency"]["warmup_calls"]),
        boundary=str(effective_config["latency"]["boundary"]),
        timer_name=str(effective_config["latency"]["timer"]),
    )

    all_quarantine = (
        list(train_encoding["quarantine"])
        + list(dev_encoding["quarantine"])
        + list(test_encoding["quarantine"])
    )
    issues_by_split = {
        "train": train_encoding["issues"],
        "dev": dev_encoding["issues"],
        "test": test_encoding["issues"],
    }
    all_issues = issues_by_split["train"] + issues_by_split["dev"] + issues_by_split["test"]
    alignment_payload = {
        "schema_version": ALIGNMENT_ISSUES_SCHEMA_VERSION,
        "total_count": len(all_issues),
        "by_split": {split: len(items) for split, items in issues_by_split.items()},
        "by_reason": dict(
            sorted(Counter(str(issue["reason"]) for issue in all_issues).items())
        ),
        "issues": all_issues,
    }
    effective_config["data_filtering"] = {
        "max_length": max_length,
        "quarantine_policy": (
            "token_length > max_length 不截断，标记 overlong 隔离，不送入训练/评测"
        ),
        "overlong_counts": {
            "train": len(train_encoding["quarantine"]),
            "dev": len(dev_encoding["quarantine"]),
            "test": len(test_encoding["quarantine"]),
        },
        "alignment_issue_counts": {
            split: len(items) for split, items in issues_by_split.items()
        },
        "alignment_issue_counts_by_reason": {
            split: dict(sorted(Counter(str(issue["reason"]) for issue in items).items()))
            for split, items in issues_by_split.items()
        },
        "alignment_masking_policy": (
            "跨 O/实体边界、跨不同实体或无法对齐的子词目标标 -100 并记录原因，不静默当 O"
        ),
    }

    training_history = {
        "schema_version": TRAINING_HISTORY_SCHEMA_VERSION,
        "seed": int(seed),
        "epochs_configured": int(training_cfg["epochs"]),
        "device": str(resolved_device),
        "amp_used": bool(train_result["amp_used"]),
        "base_model": effective_config["base_model"]["name"],
        "max_length": max_length,
        "micro_batch_size": int(training_cfg["micro_batch_size"]),
        "gradient_accumulation_steps": int(
            training_cfg["gradient_accumulation_steps"]
        ),
        "effective_batch_size": int(training_cfg["effective_batch_size"]),
        "optimizer": copy.deepcopy(training_cfg["optimizer"]),
        "entries": train_result["history"],
        "best_epoch": train_result["best_epoch"],
        "total_train_seconds": train_result["total_train_seconds"],
        "peak_gpu_memory_mb_max": max(
            (
                float(entry["peak_gpu_memory_mb"])
                for entry in train_result["history"]
                if entry["peak_gpu_memory_mb"] is not None
            ),
            default=None,
        ),
    }

    effective_config["execution"]["total_train_seconds"] = train_result[
        "total_train_seconds"
    ]
    effective_config["execution"]["total_experiment_seconds"] = round(
        time.perf_counter() - experiment_start, 6
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / "config.json", effective_config)
    write_json(output_dir / "dev_selection.json", dev_selection)
    write_json(output_dir / "training_history.json", training_history)
    write_jsonl(output_dir / "predictions_dev.jsonl", dev_enriched)
    write_jsonl(output_dir / "predictions_test.jsonl", test_enriched)
    write_jsonl(output_dir / "error_cases.jsonl", test_error_cases)
    write_jsonl(output_dir / "error_cases_dev.jsonl", dev_error_cases)
    write_json(output_dir / "metrics.json", test_metrics)
    write_json(output_dir / "dev_metrics.json", dev_metrics)
    write_jsonl(output_dir / "quarantine.jsonl", all_quarantine)
    write_json(output_dir / "alignment_issues.json", alignment_payload)

    try:
        artifact_path = output_dir.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(
            f"output_dir must be inside project_root ({project_root}): {output_dir}"
        ) from exc
    run_record = build_experiment_run(
        experiment_id=EXPERIMENT_ID,
        experiment_group=EXPERIMENT_GROUP,
        name="E1",
        config=effective_config,
        metrics=test_metrics,
        artifact_path=artifact_path,
        created_at=timestamp,
        artifact_files=list(ARTIFACT_FILES),
        description="E1 MacBERT 当前句共享编码器联合意图多标签与 BIO 槽位填充",
    )
    write_experiment_run(output_dir, run_record)

    result = {
        "config": effective_config,
        "dev_selection": dev_selection,
        "training_history": training_history,
        "dev_metrics": dev_metrics,
        "metrics": test_metrics,
        "error_cases": test_error_cases,
        "dev_error_cases": dev_error_cases,
        "experiment_run": run_record,
        "artifact_dir": output_dir.as_posix(),
        "artifact_path": artifact_path,
        "model_dir": model_dir.as_posix(),
        "model_dir_display": model_dir_display,
        "quarantine": all_quarantine,
        "alignment_issues": alignment_payload,
        "model_metadata": model_metadata,
    }
    if report_path is not None:
        from e1.report import write_e1_report

        write_e1_report(output_dir, report_path)
    return result
