"""Audit statistics for RiSAWOZ train-domain preparation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from .labels import (
    BIO_LABELS,
    CORE_INTENT_LABELS,
    INTENT_LABELS,
    TRAIN_DOMAIN,
    map_intent_actions,
    normalize_text,
)

SPLIT_ORDER = ("train", "dev", "test")


def _action_parts(action: Sequence[Any]) -> tuple[str, str, str]:
    values = [str(item) for item in action]
    while len(values) < 3:
        values.append("")
    return values[0], values[1], values[2]


def _counter_summary(counter: Counter[str]) -> dict[str, Any]:
    total = sum(counter.values())
    duplicated = [(key, value) for key, value in counter.items() if value > 1]
    examples = [
        {"text": key, "count": value}
        for key, value in sorted(duplicated, key=lambda item: (-item[1], item[0]))[:5]
    ]
    return {
        "total": total,
        "unique": len(counter),
        "duplicate_extra": total - len(counter),
        "distinct_duplicated": len(duplicated),
        "examples": examples,
    }


def duplicate_metrics(texts: Sequence[str]) -> dict[str, Any]:
    return {
        "exact": _counter_summary(Counter(texts)),
        "normalized": _counter_summary(Counter(normalize_text(text) for text in texts)),
    }


def cross_split_overlap(texts_by_split: dict[str, Sequence[str]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for mode in ("exact", "normalized"):
        mode_result: dict[str, Any] = {}
        for left_index, left in enumerate(SPLIT_ORDER):
            for right in SPLIT_ORDER[left_index + 1 :]:
                if left not in texts_by_split or right not in texts_by_split:
                    continue
                if mode == "exact":
                    left_counter = Counter(texts_by_split[left])
                    right_counter = Counter(texts_by_split[right])
                else:
                    left_counter = Counter(normalize_text(t) for t in texts_by_split[left])
                    right_counter = Counter(normalize_text(t) for t in texts_by_split[right])
                shared = set(left_counter) & set(right_counter)
                mode_result[f"{left}__{right}"] = {
                    "shared_distinct": len(shared),
                    "left_distinct_total": len(left_counter),
                    "right_distinct_total": len(right_counter),
                    "shared_occurrence_pairs": sum(
                        left_counter[text] * right_counter[text] for text in shared
                    ),
                    "examples": sorted(shared)[:5],
                }
        result[mode] = mode_result
    return result


def summarize_intent_sources(actions_list: Sequence[list[list[str]]]) -> dict[str, Any]:
    label_counts = {label: 0 for label in INTENT_LABELS}
    unknown_occurrences: Counter[str] = Counter()
    unknown_turns: Counter[str] = Counter()
    non_train_occurrences: Counter[str] = Counter()
    non_train_turns: Counter[str] = Counter()
    masked = 0
    for actions in actions_list:
        mapped = map_intent_actions(actions)
        for label in mapped["labels"]:
            label_counts[label] += 1
        if mapped["intent_loss_mask"]:
            masked += 1
        for action in actions:
            act, domain, attr = _action_parts(action)
            if domain == TRAIN_DOMAIN:
                key = f"{act}|{domain}|{attr}"
                if key in mapped["unknown_actions"]:
                    unknown_occurrences[key] += 1
            else:
                non_train_occurrences[f"{act}|{domain}|{attr}"] += 1
        for key in mapped["unknown_actions"]:
            unknown_turns[key] += 1
        for key in mapped["non_train_actions"]:
            non_train_turns[key] += 1
    return {
        "intent_support": label_counts,
        "masked_intent_loss": masked,
        "unknown_action_occurrences": dict(sorted(unknown_occurrences.items())),
        "unknown_action_turns": dict(sorted(unknown_turns.items())),
        "non_train_action_occurrences": dict(sorted(non_train_occurrences.items())),
        "non_train_action_turns": dict(sorted(non_train_turns.items())),
    }


def summarize_samples(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    label_counts = {label: 0 for label in INTENT_LABELS}
    unknown_turns: Counter[str] = Counter()
    non_train_turns: Counter[str] = Counter()
    entity_counts = {entity_type: 0 for entity_type in (
        "DEPARTURE",
        "DESTINATION",
        "DATE",
        "TRAIN_TYPE",
        "SEAT_TYPE",
    )}
    char_label_counts = {label: 0 for label in BIO_LABELS}
    masked = 0
    all_o = 0
    all_o_with_request = 0
    for sample in samples:
        labels = sample["intent_labels"]
        for label in labels:
            label_counts[label] += 1
        if sample["intent_loss_mask"]:
            masked += 1
        for key in sample["unknown_actions"]:
            unknown_turns[key] += 1
        for key in sample["non_train_actions"]:
            non_train_turns[key] += 1
        for entity in sample["entities"]:
            entity_counts[entity["type"]] += 1
        for label in sample["char_labels"]:
            char_label_counts[label] += 1
        if sample["slot_all_o"]:
            all_o += 1
            if any(label.startswith("REQUEST_") for label in labels):
                all_o_with_request += 1
    return {
        "intent_support": label_counts,
        "masked_intent_loss": masked,
        "unknown_action_turns": dict(sorted(unknown_turns.items())),
        "non_train_action_turns": dict(sorted(non_train_turns.items())),
        "entity_type_counts": entity_counts,
        "char_label_counts": char_label_counts,
        "slot_all_o": all_o,
        "slot_all_o_with_request": all_o_with_request,
    }


def greeting_general_audit(
    turns_by_split: dict[str, Sequence[tuple[str, list[list[str]]]]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for split in SPLIT_ORDER:
        turns = turns_by_split.get(split, [])
        cooccurrence: Counter[str] = Counter()
        greeting_turns = 0
        general_turns = 0
        non_train_greeting = 0
        non_train_general = 0
        examples_general_only: list[dict[str, Any]] = []
        for utterance, actions in turns:
            mapped = map_intent_actions(actions)
            labels = set(mapped["labels"])
            has_greeting = "GREETING" in labels
            has_general = "GENERAL" in labels
            has_core = bool(labels & set(CORE_INTENT_LABELS))
            greeting_turns += int(has_greeting)
            general_turns += int(has_general)
            non_train_greeting += sum(
                1 for key in mapped["non_train_actions"] if key.startswith("Greeting|")
            )
            non_train_general += sum(
                1 for key in mapped["non_train_actions"] if key.startswith("General|")
            )
            if has_core and has_greeting and has_general:
                cooccurrence["core_greeting_general"] += 1
            elif has_core and has_greeting:
                cooccurrence["core_greeting"] += 1
            elif has_core and has_general:
                cooccurrence["core_general"] += 1
            elif has_core:
                cooccurrence["core_only"] += 1
            elif has_greeting and has_general:
                cooccurrence["greeting_general_only"] += 1
            elif has_greeting:
                cooccurrence["greeting_only"] += 1
            elif has_general:
                cooccurrence["general_only"] += 1
                if len(examples_general_only) < 5:
                    examples_general_only.append(
                        {"utterance": utterance, "actions": actions}
                    )
            else:
                cooccurrence["no_supported_label"] += 1
        result[split] = {
            "target_turns": len(turns),
            "greeting_turns": greeting_turns,
            "general_turns": general_turns,
            "cooccurrence": dict(sorted(cooccurrence.items())),
            "non_train_greeting_domain_occurrences": non_train_greeting,
            "non_train_general_domain_occurrences": non_train_general,
            "general_only_examples": examples_general_only,
        }
    return result


def quarantine_counts(quarantine: Sequence[dict[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for item in quarantine:
        for reason in item["reasons"]:
            counts[reason] += 1
    return dict(sorted(counts.items()))
