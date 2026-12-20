"""Prediction, evaluation metrics, error cases, and latency for E0."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from typing import Any

from risawoz.labels import INTENT_LABELS

from .config import METRICS_SCHEMA_VERSION
from .data import model_input_utterance
from .intent import IntentModel, multi_hot_to_labels
from .lexicon import (
    SlotExtractor,
    char_labels_to_entities,
    entities_to_char_labels,
)
from .metrics import (
    classify_sample_errors,
    compute_entity_metrics,
    compute_intent_metrics,
    group_memberships,
    latency_stats,
)


def predict_utterances(
    utterances: Sequence[str],
    *,
    intent_model: IntentModel,
    slot_extractor: SlotExtractor,
) -> list[dict[str, Any]]:
    """Run frozen intent/slot inference on current utterances only.

    This prediction path never receives records, gold labels, user actions, or
    grouping metadata; only the current sentence text is read.
    """
    predicted_multi_hot, probabilities = intent_model.predict_multi_hot(utterances)
    thresholds = intent_model.threshold_map()
    predictions: list[dict[str, Any]] = []
    for index, utterance in enumerate(utterances):
        predicted_labels = multi_hot_to_labels(predicted_multi_hot[index])
        extracted = slot_extractor.extract(utterance)
        predicted_char_labels = entities_to_char_labels(utterance, extracted)
        predicted_entities = char_labels_to_entities(utterance, predicted_char_labels)
        predictions.append(
            {
                "utterance": utterance,
                "predicted_intent_labels": predicted_labels,
                "predicted_intent_multi_hot": [
                    int(v) for v in predicted_multi_hot[index]
                ],
                "intent_probabilities": {
                    label: float(probabilities[index, column])
                    for column, label in enumerate(INTENT_LABELS)
                },
                "intent_thresholds": dict(thresholds),
                "predicted_entities": predicted_entities,
                "predicted_char_labels": predicted_char_labels,
            }
        )
    return predictions


def attach_evaluation_metadata(
    records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    *,
    split: str,
    grouping_config: dict[str, Any],
) -> list[dict[str, Any]]:
    """Attach gold labels and evaluation-only group metadata after prediction.

    Gold labels, masks, and grouping truth (including multi_attribute
    user_actions) are only read here for evaluation/reporting; they never feed
    model features, training, selection, thresholds, or sample filtering.
    """
    if len(records) != len(predictions):
        raise ValueError("record and prediction counts must match")
    enriched: list[dict[str, Any]] = []
    for record, prediction in zip(records, predictions, strict=True):
        mask = bool(record["intent_loss_mask"])
        enriched.append(
            {
                "sample_id": record["sample_id"],
                "split": split,
                "dialogue_id": record["dialogue_id"],
                "turn_id": record["turn_id"],
                "utterance": prediction["utterance"],
                "intent_loss_mask": mask,
                "intent_metrics_included": not mask,
                "gold_intent_labels": list(record["intent_labels"]),
                "gold_intent_multi_hot": [int(v) for v in record["intent_multi_hot"]],
                "predicted_intent_labels": prediction["predicted_intent_labels"],
                "predicted_intent_multi_hot": prediction[
                    "predicted_intent_multi_hot"
                ],
                "intent_probabilities": prediction["intent_probabilities"],
                "intent_thresholds": prediction["intent_thresholds"],
                "gold_entities": [
                    {
                        "type": str(entity["type"]),
                        "start": int(entity["start"]),
                        "end": int(entity["end"]),
                        "text": str(entity["text"]),
                    }
                    for entity in record["entities"]
                ],
                "predicted_entities": prediction["predicted_entities"],
                "gold_char_labels": list(record["char_labels"]),
                "predicted_char_labels": prediction["predicted_char_labels"],
                "groups": group_memberships(record, grouping_config),
            }
        )
    return enriched


def _intent_metrics_for_indices(
    records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    indices: Sequence[int],
) -> dict[str, Any]:
    gold: list[list[int]] = []
    pred: list[list[int]] = []
    for index in indices:
        if bool(records[index]["intent_loss_mask"]):
            continue
        gold.append([int(v) for v in records[index]["intent_multi_hot"]])
        pred.append([int(v) for v in predictions[index]["predicted_intent_multi_hot"]])
    return compute_intent_metrics(gold, pred)


def _entity_metrics_for_indices(
    records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    indices: Sequence[int],
) -> dict[str, Any]:
    gold = [records[index]["entities"] for index in indices]
    pred = [predictions[index]["predicted_entities"] for index in indices]
    return compute_entity_metrics(gold, pred)


def evaluate_predictions(
    records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    grouping_config: dict[str, Any],
) -> dict[str, Any]:
    """Compute intent, strict entity, and group metrics for one split."""
    all_indices = list(range(len(records)))
    intent_metrics = _intent_metrics_for_indices(records, predictions, all_indices)
    entity_metrics = _entity_metrics_for_indices(records, predictions, all_indices)
    masked_count = sum(1 for record in records if bool(record["intent_loss_mask"]))

    groups: dict[str, Any] = {}
    for group_name in ("short_answer", "multi_attribute", "reference"):
        group_indices = [
            index
            for index, record in enumerate(records)
            if group_name in group_memberships(record, grouping_config)
        ]
        group_intent = _intent_metrics_for_indices(records, predictions, group_indices)
        group_entity = _entity_metrics_for_indices(records, predictions, group_indices)
        rule = grouping_config.get(group_name, {})
        groups[group_name] = {
            "description": rule.get("description"),
            "rule": rule,
            "sample_count": len(group_indices),
            "intent_eval_sample_count": group_intent["sample_count"],
            "intent_macro_f1": group_intent["macro_f1"],
            "intent_exact_match_rate": group_intent["exact_match_rate"],
            "entity_strict_micro_f1": group_entity["micro_f1"],
            "entity_strict_macro_f1": group_entity["macro_f1"],
            "intent": group_intent,
            "slot": group_entity,
        }

    return {
        "schema_version": METRICS_SCHEMA_VERSION,
        "split": predictions[0]["split"] if predictions else None,
        "sample_count": len(records),
        "intent_eval_sample_count": intent_metrics["sample_count"],
        "intent_excluded_masked_count": masked_count,
        "intent_macro_f1": intent_metrics["macro_f1"],
        "intent_micro_f1": intent_metrics["micro_f1"],
        "intent_exact_match_rate": intent_metrics["exact_match_rate"],
        "intent_exact_match_count": intent_metrics["exact_match_count"],
        "entity_strict_micro_f1": entity_metrics["micro_f1"],
        "entity_strict_micro_precision": entity_metrics["micro_precision"],
        "entity_strict_micro_recall": entity_metrics["micro_recall"],
        "entity_strict_macro_f1": entity_metrics["macro_f1"],
        "intent": intent_metrics,
        "slot": entity_metrics,
        "groups": groups,
    }


def build_error_cases(predictions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for prediction in predictions:
        if bool(prediction["intent_loss_mask"]):
            gold_labels = list(prediction["predicted_intent_labels"])
        else:
            gold_labels = list(prediction["gold_intent_labels"])
        result = classify_sample_errors(
            gold_labels=gold_labels,
            pred_labels=prediction["predicted_intent_labels"],
            gold_entities=prediction["gold_entities"],
            pred_entities=prediction["predicted_entities"],
        )
        if not result["categories"]:
            continue
        gold_label_set = set(gold_labels)
        pred_label_set = set(prediction["predicted_intent_labels"])
        cases.append(
            {
                "sample_id": prediction["sample_id"],
                "split": prediction["split"],
                "dialogue_id": prediction["dialogue_id"],
                "turn_id": prediction["turn_id"],
                "utterance": prediction["utterance"],
                "intent_loss_mask": prediction["intent_loss_mask"],
                "gold_intent_labels": gold_labels,
                "predicted_intent_labels": list(prediction["predicted_intent_labels"]),
                "intent_false_positives": [
                    label
                    for label in INTENT_LABELS
                    if label in pred_label_set - gold_label_set
                ],
                "intent_false_negatives": [
                    label
                    for label in INTENT_LABELS
                    if label in gold_label_set - pred_label_set
                ],
                "gold_entities": prediction["gold_entities"],
                "predicted_entities": prediction["predicted_entities"],
                "error_categories": result["categories"],
                "error_details": result["details"],
                "groups": prediction["groups"],
            }
        )
    return cases


def summarize_errors(
    error_cases: Sequence[dict[str, Any]], predictions: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    category_counts: Counter[str] = Counter()
    intent_confusions: Counter[tuple[tuple[str, ...], tuple[str, ...]]] = Counter()
    slot_mismatches: Counter[tuple[Any, ...]] = Counter()
    missing_labels: Counter[str] = Counter()
    extra_labels: Counter[str] = Counter()
    intent_error_samples = 0
    slot_error_samples = 0
    for case in error_cases:
        categories = list(case["error_categories"])
        category_counts.update(categories)
        has_intent = any(category.startswith("intent_") for category in categories)
        has_slot = any(category.startswith("slot_") for category in categories)
        if has_intent:
            intent_error_samples += 1
            gold_key = tuple(case["gold_intent_labels"])
            pred_key = tuple(case["predicted_intent_labels"])
            intent_confusions[(gold_key, pred_key)] += 1
            missing_labels.update(case["intent_false_negatives"])
            extra_labels.update(case["intent_false_positives"])
        if has_slot:
            slot_error_samples += 1
        for detail in case["error_details"]:
            gold_entity = detail.get("gold")
            pred_entity = detail.get("pred")
            slot_mismatches[
                (
                    detail["kind"],
                    gold_entity["type"] if gold_entity else None,
                    gold_entity["text"] if gold_entity else None,
                    pred_entity["type"] if pred_entity else None,
                    pred_entity["text"] if pred_entity else None,
                )
            ] += 1
    top_confusions = [
        {"gold": list(key[0]), "predicted": list(key[1]), "count": count}
        for key, count in sorted(
            intent_confusions.items(), key=lambda item: (-item[1], item[0])
        )[:10]
    ]
    top_mismatches = [
        {
            "kind": key[0],
            "gold_type": key[1],
            "gold_text": key[2],
            "pred_type": key[3],
            "pred_text": key[4],
            "count": count,
        }
        for key, count in sorted(
            slot_mismatches.items(), key=lambda item: (-item[1], str(item[0]))
        )[:10]
    ]
    return {
        "total_samples": len(predictions),
        "error_case_count": len(error_cases),
        "intent_error_sample_count": intent_error_samples,
        "slot_error_sample_count": slot_error_samples,
        "category_counts": dict(sorted(category_counts.items())),
        "top_intent_confusions": top_confusions,
        "top_slot_mismatches": top_mismatches,
        "intent_missing_label_counts": dict(sorted(missing_labels.items())),
        "intent_extra_label_counts": dict(sorted(extra_labels.items())),
    }


def _predict_single_for_timing(
    utterance: str, intent_model: IntentModel, slot_extractor: SlotExtractor
) -> None:
    probabilities = intent_model.predict_proba_texts([utterance])
    _predicted = [
        1 if float(probabilities[0, col]) >= intent_model.thresholds[col] else 0
        for col in range(len(INTENT_LABELS))
    ]
    entities = slot_extractor.extract(utterance)
    entities_to_char_labels(utterance, entities)


def measure_latency(
    test_records: Sequence[dict[str, Any]],
    warmup_texts: Sequence[str],
    *,
    intent_model: IntentModel,
    slot_extractor: SlotExtractor,
    warmup_calls: int,
    boundary: str,
    timer_name: str = "time.perf_counter",
) -> dict[str, Any]:
    """Measure per-sample inference latency after warm-up on training utterances."""
    warmup_used = 0
    for text in list(warmup_texts)[:warmup_calls]:
        _predict_single_for_timing(text, intent_model, slot_extractor)
        warmup_used += 1
    measurements: list[float] = []
    for record in test_records:
        utterance = model_input_utterance(record)
        start = time.perf_counter()
        _predict_single_for_timing(utterance, intent_model, slot_extractor)
        measurements.append((time.perf_counter() - start) * 1000.0)
    stats = latency_stats(measurements, warmup_calls=warmup_used)
    stats["timer"] = timer_name
    stats["boundary"] = boundary
    stats["warmup_source"] = "train 前若干条当前句（不含测试标签）"
    return stats
