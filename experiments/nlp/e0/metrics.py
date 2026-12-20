"""Deterministic intent, strict entity, grouping, latency, and error metrics for E0."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np
from risawoz.labels import ENTITY_TYPES, INTENT_LABELS

from .config import GROUP_ORDER, GROUPING_CONFIG

_ENTITY_TYPE_ORDER = ENTITY_TYPES


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) else 0.0
    return precision, recall, f1


def compute_intent_metrics(
    gold_multi_hot: Sequence[Sequence[int]],
    pred_multi_hot: Sequence[Sequence[int]],
    label_names: Sequence[str] = INTENT_LABELS,
) -> dict[str, Any]:
    """Compute per-label P/R/F1, macro/micro F1 and exact-set match over all labels."""
    if len(gold_multi_hot) != len(pred_multi_hot):
        raise ValueError("gold and predicted intent rows must have equal length")
    sample_count = len(gold_multi_hot)
    label_count = len(label_names)
    for row in list(gold_multi_hot) + list(pred_multi_hot):
        if len(row) != label_count:
            raise ValueError("intent row length does not match frozen label count")

    per_label: dict[str, dict[str, Any]] = {}
    total_tp = total_fp = total_fn = 0
    for index, label in enumerate(label_names):
        tp = fp = fn = support = predicted = 0
        for gold_row, pred_row in zip(gold_multi_hot, pred_multi_hot, strict=True):
            gold_value = int(gold_row[index])
            pred_value = int(pred_row[index])
            support += gold_value
            predicted += pred_value
            if gold_value and pred_value:
                tp += 1
            elif pred_value and not gold_value:
                fp += 1
            elif gold_value and not pred_value:
                fn += 1
        precision, recall, f1 = _prf(tp, fp, fn)
        per_label[label] = {
            "support": support,
            "predicted": predicted,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
        total_tp += tp
        total_fp += fp
        total_fn += fn

    macro_f1 = (
        sum(per_label[label]["f1"] for label in label_names) / label_count
        if label_count
        else 0.0
    )
    micro_precision, micro_recall, micro_f1 = _prf(total_tp, total_fp, total_fn)
    exact_match_count = sum(
        1
        for gold_row, pred_row in zip(gold_multi_hot, pred_multi_hot, strict=True)
        if [int(v) for v in gold_row] == [int(v) for v in pred_row]
    )
    return {
        "sample_count": sample_count,
        "macro_f1": macro_f1,
        "micro_precision": micro_precision,
        "micro_recall": micro_recall,
        "micro_f1": micro_f1,
        "exact_match_count": exact_match_count,
        "exact_match_rate": (exact_match_count / sample_count) if sample_count else 0.0,
        "labels": per_label,
    }


def _entity_key(entity: dict[str, Any]) -> tuple[str, int, int]:
    return (str(entity["type"]), int(entity["start"]), int(entity["end"]))


def _safe_ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def compute_entity_metrics(
    gold_entities_by_sample: Sequence[Sequence[dict[str, Any]]],
    pred_entities_by_sample: Sequence[Sequence[dict[str, Any]]],
    entity_types: Sequence[str] = _ENTITY_TYPE_ORDER,
) -> dict[str, Any]:
    """Strict entity F1: predicted and gold spans match only on exact (type, start, end)."""
    if len(gold_entities_by_sample) != len(pred_entities_by_sample):
        raise ValueError("gold and predicted entity samples must have equal length")
    per_type_counts: dict[str, Counter[str]] = {
        entity_type: Counter({"tp": 0, "fp": 0, "fn": 0, "gold": 0, "pred": 0})
        for entity_type in entity_types
    }
    total_tp = total_fp = total_fn = 0
    gold_total = pred_total = 0
    all_o_gold = all_o_pred = all_o_both = 0
    for gold_entities, pred_entities in zip(
        gold_entities_by_sample, pred_entities_by_sample, strict=True
    ):
        gold_counter = Counter(_entity_key(entity) for entity in gold_entities)
        pred_counter = Counter(_entity_key(entity) for entity in pred_entities)
        if not gold_counter:
            all_o_gold += 1
        if not pred_counter:
            all_o_pred += 1
        if not gold_counter and not pred_counter:
            all_o_both += 1
        common = gold_counter & pred_counter
        matched = sum(common.values())
        gold_count = sum(gold_counter.values())
        pred_count = sum(pred_counter.values())
        fp = pred_count - matched
        fn = gold_count - matched
        total_tp += matched
        total_fp += fp
        total_fn += fn
        gold_total += gold_count
        pred_total += pred_count
        for entity_type in entity_types:
            per_type_counts[entity_type]["gold"] += sum(
                count for (t, _s, _e), count in gold_counter.items() if t == entity_type
            )
            per_type_counts[entity_type]["pred"] += sum(
                count for (t, _s, _e), count in pred_counter.items() if t == entity_type
            )
            type_tp = sum(
                count for (t, _s, _e), count in common.items() if t == entity_type
            )
            type_gold = sum(
                count for (t, _s, _e), count in gold_counter.items() if t == entity_type
            )
            type_pred = sum(
                count for (t, _s, _e), count in pred_counter.items() if t == entity_type
            )
            per_type_counts[entity_type]["tp"] += type_tp
            per_type_counts[entity_type]["fn"] += type_gold - type_tp
            per_type_counts[entity_type]["fp"] += type_pred - type_tp

    by_type: dict[str, dict[str, Any]] = {}
    for entity_type in entity_types:
        counts = per_type_counts[entity_type]
        precision, recall, f1 = _prf(counts["tp"], counts["fp"], counts["fn"])
        by_type[entity_type] = {
            "support": counts["gold"],
            "predicted": counts["pred"],
            "tp": counts["tp"],
            "fp": counts["fp"],
            "fn": counts["fn"],
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    micro_precision, micro_recall, micro_f1 = _prf(total_tp, total_fp, total_fn)
    macro_f1 = (
        sum(by_type[entity_type]["f1"] for entity_type in entity_types) / len(entity_types)
        if entity_types
        else 0.0
    )
    return {
        "sample_count": len(gold_entities_by_sample),
        "gold_entity_count": gold_total,
        "pred_entity_count": pred_total,
        "tp": total_tp,
        "fp": total_fp,
        "fn": total_fn,
        "micro_precision": micro_precision,
        "micro_recall": micro_recall,
        "micro_f1": micro_f1,
        "macro_f1": macro_f1,
        "by_type": by_type,
        "all_o_gold_count": all_o_gold,
        "all_o_pred_count": all_o_pred,
        "all_o_both_count": all_o_both,
    }


def _sort_entity(entity: dict[str, Any]) -> tuple[int, int, str]:
    return (int(entity["start"]), int(entity["end"]), str(entity["type"]))


def _full_entity(entity: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": str(entity["type"]),
        "start": int(entity["start"]),
        "end": int(entity["end"]),
        "text": str(entity.get("text", "")),
    }


def classify_sample_errors(
    *,
    gold_labels: Sequence[str],
    pred_labels: Sequence[str],
    gold_entities: Sequence[dict[str, Any]],
    pred_entities: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Classify one sample's intent/slot errors with deterministic greedy pairing."""
    gold_label_set = set(gold_labels)
    pred_label_set = set(pred_labels)
    intent_set_error = gold_label_set != pred_label_set
    missing_labels = [label for label in INTENT_LABELS if label in gold_label_set - pred_label_set]
    extra_labels = [label for label in INTENT_LABELS if label in pred_label_set - gold_label_set]

    gold_by_key = {_entity_key(entity): _full_entity(entity) for entity in gold_entities}
    pred_by_key = {_entity_key(entity): _full_entity(entity) for entity in pred_entities}
    gold_counter = Counter(_entity_key(entity) for entity in gold_entities)
    pred_counter = Counter(_entity_key(entity) for entity in pred_entities)
    common = gold_counter & pred_counter
    remaining_gold = sorted(
        [gold_by_key[key] for key in (gold_counter - common).elements()],
        key=_sort_entity,
    )
    remaining_pred = sorted(
        [pred_by_key[key] for key in (pred_counter - common).elements()],
        key=_sort_entity,
    )

    details: list[dict[str, Any]] = []
    categories: list[str] = []
    if intent_set_error:
        categories.append("intent_set_error")
    if missing_labels:
        categories.append("intent_missing_label")
    if extra_labels:
        categories.append("intent_extra_label")

    # 1) Same span, different entity type: category error.
    next_remaining_gold: list[dict[str, Any]] = []
    for gold_entity in remaining_gold:
        match_index = None
        for index, pred_entity in enumerate(remaining_pred):
            if (
                int(gold_entity["start"]) == int(pred_entity["start"])
                and int(gold_entity["end"]) == int(pred_entity["end"])
                and gold_entity["type"] != pred_entity["type"]
            ):
                match_index = index
                break
        if match_index is None:
            next_remaining_gold.append(gold_entity)
        else:
            pred_entity = remaining_pred.pop(match_index)
            details.append(
                {"kind": "slot_type_error", "gold": gold_entity, "pred": pred_entity}
            )
    remaining_gold = next_remaining_gold

    # 2) Overlapping spans: same type means boundary error; different type means type error.
    next_remaining_gold = []
    for gold_entity in remaining_gold:
        overlapping: list[tuple[int, dict[str, Any]]] = []
        for index, pred_entity in enumerate(remaining_pred):
            if max(int(gold_entity["start"]), int(pred_entity["start"])) < min(
                int(gold_entity["end"]), int(pred_entity["end"])
            ):
                same_type_penalty = 0 if gold_entity["type"] == pred_entity["type"] else 1
                overlapping.append((same_type_penalty, index))
        if not overlapping:
            next_remaining_gold.append(gold_entity)
            continue
        overlapping.sort(key=lambda item: (item[0], item[1]))
        _penalty, index = overlapping[0]
        pred_entity = remaining_pred.pop(index)
        kind = (
            "slot_boundary_error"
            if gold_entity["type"] == pred_entity["type"]
            else "slot_type_error"
        )
        details.append({"kind": kind, "gold": gold_entity, "pred": pred_entity})
    remaining_gold = next_remaining_gold

    # 3) Unmatched gold are missed entities; unmatched predictions are spurious.
    for gold_entity in remaining_gold:
        details.append({"kind": "slot_missing_entity", "gold": gold_entity, "pred": None})
    for pred_entity in remaining_pred:
        details.append({"kind": "slot_spurious_entity", "gold": None, "pred": pred_entity})

    for kind in (
        "slot_type_error",
        "slot_boundary_error",
        "slot_missing_entity",
        "slot_spurious_entity",
    ):
        if any(detail["kind"] == kind for detail in details):
            categories.append(kind)

    return {
        "intent_set_error": intent_set_error,
        "intent_missing_labels": missing_labels,
        "intent_extra_labels": extra_labels,
        "categories": categories,
        "details": details,
    }


def group_memberships(
    record: dict[str, Any], grouping_config: dict[str, Any] | None = None
) -> list[str]:
    """Return fixed-order deterministic evaluation group labels for one sample.

    This is evaluation-only metadata computed after frozen prediction; it must
    never enter features, training, selection, thresholds, or sample filtering.
    """
    config = grouping_config or GROUPING_CONFIG
    utterance = str(record["utterance"])
    groups: list[str] = []

    short_config = config["short_answer"]
    compact_length = len(re.sub(r"\s+", "", utterance))
    if compact_length <= int(short_config["max_chars"]):
        groups.append("short_answer")

    multi_config = config["multi_attribute"]
    request_attrs = set()
    for action in record.get("user_actions", []):
        values = list(action) + [""] * 4
        act, domain, attr = str(values[0]), str(values[1]), str(values[2])
        if act == "Request" and domain == "火车" and attr:
            request_attrs.add(attr)
    if len(request_attrs) >= int(multi_config["min_distinct_request_attrs"]):
        groups.append("multi_attribute")

    reference_config = config["reference"]
    pattern = str(reference_config["pattern"])
    if re.search(pattern, utterance):
        groups.append("reference")

    return [group for group in GROUP_ORDER if group in groups]


def latency_stats(
    measurements_ms: Sequence[float], *, warmup_calls: int = 0
) -> dict[str, Any]:
    """Summarize per-sample latency measurements in milliseconds."""
    values = [float(value) for value in measurements_ms]
    if not values:
        return {
            "sample_count": 0,
            "warmup_calls": warmup_calls,
            "unit": "ms",
            "total_ms": 0.0,
            "mean_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "min_ms": None,
            "max_ms": None,
        }
    return {
        "sample_count": len(values),
        "warmup_calls": warmup_calls,
        "unit": "ms",
        "total_ms": float(sum(values)),
        "mean_ms": float(sum(values) / len(values)),
        "p50_ms": float(np.percentile(values, 50)),
        "p95_ms": float(np.percentile(values, 95)),
        "min_ms": float(min(values)),
        "max_ms": float(max(values)),
    }


def rounded(value: float, digits: int = 6) -> float:
    if math.isnan(value):
        return 0.0
    return round(float(value), digits)
