"""Load saved E1 artifact offline and verify reproduced dev/test predictions/metrics."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import torch
from e0.data import load_split, model_input_utterance, verify_processed_dataset
from risawoz.labels import INTENT_LABELS

from e1.config import VERIFICATION_SCHEMA_VERSION
from e1.encoding import prepare_split_encoding
from e1.experiment import REPO_ROOT
from e1.inference import predict_utterances
from e1.model import load_artifact_model
from e1.runtime import (
    filter_evaluated_records,
    resolve_device,
    segment_metrics,
)

METRIC_TOLERANCE = 1e-9
PROBABILITY_TOLERANCE = 1e-5


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _compare_metrics(
    saved: Any,
    reproduced: Any,
    *,
    path: str = "",
    skip_top_keys: Sequence[str] = (),
) -> tuple[bool, float, list[str]]:
    mismatches: list[str] = []
    max_diff = 0.0

    def visit(left: Any, right: Any, current_path: str, is_top: bool) -> None:
        nonlocal max_diff
        if isinstance(left, dict) and isinstance(right, dict):
            left_keys = set(left)
            right_keys = set(right)
            if is_top:
                left_keys -= set(skip_top_keys)
            for key in sorted(left_keys - right_keys):
                mismatches.append(f"{current_path}.{key}: missing in reproduced".lstrip("."))
            for key in sorted(right_keys - left_keys):
                mismatches.append(f"{current_path}.{key}: missing in saved".lstrip("."))
            for key in sorted(left_keys & right_keys):
                child_path = f"{current_path}.{key}".lstrip(".")
                visit(left[key], right[key], child_path, False)
            return
        if isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                mismatches.append(
                    f"{current_path}: length {len(left)} != {len(right)}"
                )
                return
            for index, (left_item, right_item) in enumerate(
                zip(left, right, strict=True)
            ):
                visit(left_item, right_item, f"{current_path}[{index}]", False)
            return
        if isinstance(left, bool) or isinstance(right, bool):
            if left is not right:
                mismatches.append(f"{current_path}: {left!r} != {right!r}")
            return
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if math.isnan(float(left)) and math.isnan(float(right)):
                return
            diff = abs(float(left) - float(right))
            max_diff = max(max_diff, diff)
            if diff > METRIC_TOLERANCE:
                mismatches.append(f"{current_path}: {left!r} != {right!r} (diff={diff})")
            return
        if left != right:
            mismatches.append(f"{current_path}: {left!r} != {right!r}")

    visit(saved, reproduced, path, True)
    return not mismatches, max_diff, mismatches


def _compare_predictions(
    saved_rows: Sequence[dict[str, Any]],
    reproduced_rows: Sequence[dict[str, Any]],
) -> tuple[bool, float, list[str]]:
    mismatches: list[str] = []
    max_prob_diff = 0.0
    if len(saved_rows) != len(reproduced_rows):
        return (
            False,
            max_prob_diff,
            [f"prediction count {len(saved_rows)} != {len(reproduced_rows)}"],
        )
    exact_fields = (
        "sample_id",
        "predicted_intent_labels",
        "predicted_intent_multi_hot",
        "predicted_entities",
        "predicted_char_labels",
    )
    for index, (saved, reproduced) in enumerate(zip(saved_rows, reproduced_rows, strict=True)):
        for field in exact_fields:
            if saved.get(field) != reproduced.get(field):
                mismatches.append(f"[{index}].{field}")
        saved_thresholds = saved.get("intent_thresholds", {})
        repro_thresholds = reproduced.get("intent_thresholds", {})
        if not isinstance(saved_thresholds, dict) or not isinstance(repro_thresholds, dict):
            mismatches.append(f"[{index}].intent_thresholds")
        else:
            for label in INTENT_LABELS:
                if abs(
                    float(saved_thresholds.get(label, float("nan")))
                    - float(repro_thresholds.get(label, float("nan")))
                ) > METRIC_TOLERANCE:
                    mismatches.append(f"[{index}].intent_thresholds.{label}")
        saved_probs = saved.get("intent_probabilities", {})
        repro_probs = reproduced.get("intent_probabilities", {})
        if not isinstance(saved_probs, dict) or not isinstance(repro_probs, dict):
            mismatches.append(f"[{index}].intent_probabilities")
            continue
        for label in INTENT_LABELS:
            if label not in saved_probs or label not in repro_probs:
                mismatches.append(f"[{index}].intent_probabilities.{label}")
                continue
            diff = abs(float(saved_probs[label]) - float(repro_probs[label]))
            max_prob_diff = max(max_prob_diff, diff)
            if diff > PROBABILITY_TOLERANCE:
                mismatches.append(
                    f"[{index}].intent_probabilities.{label} diff={diff}"
                )
    return not mismatches, max_prob_diff, mismatches[:20]


def _quarantine_signature(rows: Sequence[dict[str, Any]], split: str) -> list[tuple[Any, ...]]:
    return sorted(
        (
            row.get("sample_id"),
            row.get("reason"),
            row.get("token_length"),
            row.get("max_length"),
        )
        for row in rows
        if row.get("split") == split
    )


def verify_saved_artifacts(
    processed_dir: str | Path,
    output_dir: str | Path,
    *,
    model_dir: str | Path | None = None,
    device: str | None = None,
    project_root: str | Path = REPO_ROOT,
    invocation: str | None = None,
    created_at: str | None = None,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    """Reload saved best artifact offline, reproduce dev/test inference, write verification.json."""
    processed_dir = Path(processed_dir)
    output_dir = Path(output_dir)
    project_root = Path(project_root)
    if model_dir is None:
        model_dir = project_root / "artifacts" / "models" / "nlp" / "e1"
    model_dir = Path(model_dir)
    config_path = output_dir / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"config.json not found in output dir: {output_dir}")
    config = _read_json(config_path)
    requested_device = device if device is not None else config["training"].get(
        "device", "auto"
    )
    resolved_device = resolve_device(str(requested_device))
    max_length = int(config["training"]["max_length"])
    grouping_config = config["grouping"]
    eval_batch_size = int(config["training"].get("eval_batch_size", 32))

    verify_processed_dataset(processed_dir, splits=("dev", "test"))
    artifact = load_artifact_model(model_dir, device=resolved_device)
    model = artifact["model"]
    tokenizer = artifact["tokenizer"]
    restored_thresholds = dict(artifact["thresholds"])
    configured_thresholds = config.get("selected", {}).get("thresholds", {})
    saved_thresholds_match_config = set(configured_thresholds) == set(INTENT_LABELS) and all(
        abs(float(restored_thresholds[label]) - float(configured_thresholds[label]))
        <= METRIC_TOLERANCE
        for label in INTENT_LABELS
    )

    saved_quarantine_rows = _read_jsonl(output_dir / "quarantine.jsonl")
    splits_info: dict[str, Any] = {}
    sample_counts: dict[str, Any] = {}
    all_predictions_match = True
    all_metrics_match = True
    all_quarantine_match = True
    global_max_prob_diff = 0.0
    global_max_metric_diff = 0.0
    for split in ("dev", "test"):
        records = load_split(processed_dir, split)
        encoding = prepare_split_encoding(records, tokenizer, max_length, split=split)
        eval_records = filter_evaluated_records(records, encoding["quarantine"])
        utterances = [model_input_utterance(record) for record in eval_records]
        raw_predictions = predict_utterances(
            utterances,
            model=model,
            tokenizer=tokenizer,
            thresholds=restored_thresholds,
            max_length=max_length,
            device=resolved_device,
            batch_size=eval_batch_size,
        )
        enriched, _, reproduced_metrics = segment_metrics(
            eval_records,
            raw_predictions,
            split,
            grouping_config,
            source_count=len(records),
            quarantine_count=len(encoding["quarantine"]),
            alignment_issue_count=len(encoding["issues"]),
        )
        metrics_filename = "metrics.json" if split == "test" else "dev_metrics.json"
        saved_metrics = _read_json(output_dir / metrics_filename)
        skip_keys = ("latency",) if split == "test" else ()
        metrics_match, metric_diff, mismatched_paths = _compare_metrics(
            saved_metrics, reproduced_metrics, skip_top_keys=skip_keys
        )
        saved_predictions = _read_jsonl(output_dir / f"predictions_{split}.jsonl")
        predictions_match, prob_diff, prediction_mismatches = _compare_predictions(
            saved_predictions, enriched
        )
        quarantine_match = _quarantine_signature(
            saved_quarantine_rows, split
        ) == _quarantine_signature(encoding["quarantine"], split)
        all_predictions_match = all_predictions_match and predictions_match
        all_metrics_match = all_metrics_match and metrics_match
        all_quarantine_match = all_quarantine_match and quarantine_match
        global_max_prob_diff = max(global_max_prob_diff, prob_diff)
        global_max_metric_diff = max(global_max_metric_diff, metric_diff)
        splits_info[split] = {
            "source_sample_count": len(records),
            "evaluated_sample_count": len(eval_records),
            "quarantined_sample_count": len(encoding["quarantine"]),
            "sample_count": len(eval_records),
            "saved_prediction_count": len(saved_predictions),
            "reproduced_prediction_count": len(enriched),
            "predictions_match": bool(predictions_match),
            "max_probability_abs_diff": float(prob_diff),
            "prediction_mismatches": prediction_mismatches,
            "metrics_match": bool(metrics_match),
            "max_metric_abs_diff": float(metric_diff),
            "mismatched_paths": mismatched_paths[:20],
            "quarantine_match": bool(quarantine_match),
        }
        sample_counts[split] = {
            "source_sample_count": len(records),
            "evaluated_sample_count": len(eval_records),
            "quarantined_sample_count": len(encoding["quarantine"]),
        }

    gpu_name = None
    if resolved_device.type == "cuda":
        gpu_name = torch.cuda.get_device_name(resolved_device)
    fully_reproduced = bool(
        saved_thresholds_match_config
        and all_predictions_match
        and all_metrics_match
        and all_quarantine_match
    )
    timestamp = (
        created_at
        if created_at is not None
        else datetime.now(UTC).isoformat(timespec="seconds")
    )
    verification = {
        "schema_version": VERIFICATION_SCHEMA_VERSION,
        "verified_at": timestamp,
        "command": invocation,
        "device": str(resolved_device),
        "gpu_name": gpu_name,
        "cuda_available": bool(torch.cuda.is_available()),
        "torch_version": torch.__version__,
        "model_dir": str(model_dir),
        "restored_thresholds": restored_thresholds,
        "labels_verified": True,
        "saved_thresholds_match_config": bool(saved_thresholds_match_config),
        "splits": splits_info,
        "sample_counts": sample_counts,
        "all_predictions_match": bool(all_predictions_match),
        "all_metrics_match": bool(all_metrics_match),
        "all_quarantine_match": bool(all_quarantine_match),
        "max_probability_abs_diff": float(global_max_prob_diff),
        "max_metric_abs_diff": float(global_max_metric_diff),
        "probability_bitexact_match": bool(global_max_prob_diff == 0.0),
        "probability_tolerance": PROBABILITY_TOLERANCE,
        "metric_tolerance": METRIC_TOLERANCE,
        "fully_reproduced": fully_reproduced,
        "notes": (
            "加载已保存最佳产物离线复现 dev/test 推理；预测标签/实体/阈值/指标与隔离记录须一致，"
            "概率按记录容差比较；test 指标对比排除本机延迟字段 latency。"
        ),
    }
    _write_json(output_dir / "verification.json", verification)
    if report_path is not None:
        from e1.report import write_e1_report

        write_e1_report(output_dir, report_path)
    return verification
