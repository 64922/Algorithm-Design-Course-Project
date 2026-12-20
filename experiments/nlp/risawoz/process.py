"""Per-split sample processing: alignment checks, quarantine and sample records."""

from __future__ import annotations

import copy
from typing import Any

from .align import align_split, history_matches_user_role
from .labels import (
    ATTR_TO_ENTITY,
    BIO_LABEL_VERSION,
    INTENT_LABEL_VERSION,
    SCHEMA_VERSION,
    TRAIN_DOMAIN,
    SupervisionError,
    canonical_actions,
    decode_nlu_tokens,
    encode_entities,
    map_intent_actions,
    normalize_text,
)


def is_train_target_turn(turn: dict[str, Any]) -> bool:
    """Official criterion: at least one user action belongs to the train domain."""
    for action in turn.get("user_actions", []) or []:
        if isinstance(action, list | tuple) and len(action) > 1 and str(action[1]) == TRAIN_DOMAIN:
            return True
    return False


def dialogue_has_train_domain(dialogue: dict[str, Any]) -> bool:
    return any(TRAIN_DOMAIN in str(domain) for domain in dialogue.get("domains", []) or [])


def _history_records(
    dialogue: dict[str, Any], before_turn_index: int
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for turn_index in range(before_turn_index):
        turn = dialogue["dialogue"][turn_index]
        turn_id = turn.get("turn_id", turn_index)
        records.append(
            {
                "turn_id": turn_id,
                "role": "user",
                "text": str(turn.get("user_utterance", "")),
            }
        )
        records.append(
            {
                "turn_id": turn_id,
                "role": "system",
                "text": str(turn.get("system_utterance", "")),
            }
        )
    return records


def _quarantine(
    split: str,
    dialogue: dict[str, Any],
    turn_index: int,
    turn: dict[str, Any],
    reasons: list[str],
    nlu_entry_index: int | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "split": split,
        "dialogue_id": dialogue.get("dialogue_id", ""),
        "turn_id": turn.get("turn_id", turn_index),
        "utterance": str(turn.get("user_utterance", "")),
        "reasons": reasons,
        "nlu_entry_index": nlu_entry_index,
        "detail": detail,
    }


def _tagged_attrs(tags: list[Any]) -> set[str]:
    attrs: set[str] = set()
    for raw_tag in tags:
        tag = str(raw_tag)
        if tag == "O":
            continue
        parts = tag.split("+")
        if (
            len(parts) == 4
            and parts[0] in ("B", "I")
            and parts[1] == "Inform"
            and parts[2] == TRAIN_DOMAIN
            and parts[3] in ATTR_TO_ENTITY
        ):
            attrs.add(parts[3])
    return attrs


def process_split(
    split: str,
    source_dialogues: list[dict[str, Any]],
    nlu_entries: list[Any],
    alignment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build processed samples, quarantines and alignment audit for one split."""
    if alignment is None:
        alignment = align_split(source_dialogues, nlu_entries)
    aligned_by_dialogue = alignment["aligned"]

    samples: list[dict[str, Any]] = []
    quarantine: list[dict[str, Any]] = []
    target_count = 0
    dialog_domain_filtered_target_count = 0
    audit: dict[str, Any] = {
        "target_turns_with_nlu": 0,
        "strict_action_equal": 0,
        "canonical_action_equal": 0,
        "action_whitespace_only_diff": 0,
        "canonical_action_mismatch": 0,
        "role_history_mismatch_count": 0,
        "wordpiece_raw_join_mismatch_count": 0,
        "wordpiece_raw_join_mismatches": [],
        "source_action_attrs_without_bio_tag_turns": 0,
        "bio_tag_attrs_without_source_action_turns": 0,
    }

    for dialogue_index, dialogue in enumerate(source_dialogues):
        dialogue_id = dialogue.get("dialogue_id", "")
        aligned_entries = aligned_by_dialogue[dialogue_index]
        has_train_dialog_domain = dialogue_has_train_domain(dialogue)
        for turn_index, turn in enumerate(dialogue.get("dialogue", [])):
            if not is_train_target_turn(turn):
                continue
            target_count += 1
            if has_train_dialog_domain:
                dialog_domain_filtered_target_count += 1
            nlu_index = aligned_entries[2 * turn_index]
            if nlu_index is None:
                quarantine.append(
                    _quarantine(split, dialogue, turn_index, turn, ["nlu_missing"])
                )
                continue
            entry = nlu_entries[nlu_index]
            audit["target_turns_with_nlu"] += 1
            original_text = str(turn.get("user_utterance", ""))
            tokens = entry[0] if isinstance(entry, list | tuple) and entry else []
            tags = entry[1] if isinstance(entry, list | tuple) and len(entry) > 1 else []
            token_strings = [str(token) for token in tokens]
            decoded = decode_nlu_tokens(token_strings)
            raw_join = "".join(token_strings)
            if normalize_text(raw_join) != normalize_text(original_text) and normalize_text(
                decoded
            ) == normalize_text(original_text):
                audit["wordpiece_raw_join_mismatch_count"] += 1
                if len(audit["wordpiece_raw_join_mismatches"]) < 20:
                    audit["wordpiece_raw_join_mismatches"].append(
                        {
                            "dialogue_id": dialogue_id,
                            "turn_id": turn.get("turn_id", turn_index),
                            "utterance": original_text,
                            "raw_join": raw_join,
                            "decoded": decoded,
                        }
                    )

            source_actions = turn.get("user_actions", []) or []
            nlu_actions = entry[3] if isinstance(entry, list | tuple) and len(entry) > 3 else []
            strict_equal = list(source_actions) == list(nlu_actions)
            canonical_equal = canonical_actions(source_actions) == canonical_actions(nlu_actions)
            if strict_equal:
                audit["strict_action_equal"] += 1
            if canonical_equal:
                audit["canonical_action_equal"] += 1
                if not strict_equal:
                    audit["action_whitespace_only_diff"] += 1
            else:
                audit["canonical_action_mismatch"] += 1

            source_inform_attrs = {
                str(action[2])
                for action in source_actions
                if isinstance(action, list | tuple)
                and len(action) > 2
                and str(action[0]) == "Inform"
                and str(action[1]) == TRAIN_DOMAIN
                and str(action[2]) in ATTR_TO_ENTITY
            }
            tagged_attrs = _tagged_attrs(tags)
            if source_inform_attrs - tagged_attrs:
                audit["source_action_attrs_without_bio_tag_turns"] += 1
            if tagged_attrs - source_inform_attrs:
                audit["bio_tag_attrs_without_source_action_turns"] += 1

            if not history_matches_user_role(entry, dialogue, turn_index):
                audit["role_history_mismatch_count"] += 1
                quarantine.append(
                    _quarantine(
                        split,
                        dialogue,
                        turn_index,
                        turn,
                        ["role_mismatch"],
                        nlu_entry_index=nlu_index,
                    )
                )
                continue
            if normalize_text(decoded) != normalize_text(original_text):
                quarantine.append(
                    _quarantine(
                        split,
                        dialogue,
                        turn_index,
                        turn,
                        ["text_mismatch"],
                        nlu_entry_index=nlu_index,
                        detail=f"source={original_text!r} nlu={decoded!r}",
                    )
                )
                continue
            if not canonical_equal:
                quarantine.append(
                    _quarantine(
                        split,
                        dialogue,
                        turn_index,
                        turn,
                        ["action_mismatch"],
                        nlu_entry_index=nlu_index,
                    )
                )
                continue
            try:
                slot_result = encode_entities(
                    token_strings,
                    [str(tag) for tag in tags],
                    original_text,
                )
            except SupervisionError as error:
                quarantine.append(
                    _quarantine(
                        split,
                        dialogue,
                        turn_index,
                        turn,
                        [error.reason],
                        nlu_entry_index=nlu_index,
                        detail=error.detail,
                    )
                )
                continue

            intent_result = map_intent_actions(source_actions)
            turn_id = turn.get("turn_id", turn_index)
            history = _history_records(dialogue, turn_index)
            samples.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "sample_id": f"{split}:{dialogue_id}:{turn_id}",
                    "split": split,
                    "dialogue_id": dialogue_id,
                    "turn_id": turn_id,
                    "role": "user",
                    "utterance": original_text,
                    "user_actions": copy.deepcopy(source_actions),
                    "nlu_actions": copy.deepcopy(nlu_actions),
                    "history": history,
                    "history_ref": {
                        "split": split,
                        "dialogue_id": dialogue_id,
                        "before_turn_id": turn_id,
                        "message_count": len(history),
                    },
                    "intent_label_version": INTENT_LABEL_VERSION,
                    "bio_label_version": BIO_LABEL_VERSION,
                    "intent_labels": intent_result["labels"],
                    "intent_multi_hot": intent_result["multi_hot"],
                    "intent_loss_mask": intent_result["intent_loss_mask"],
                    "unknown_actions": intent_result["unknown_actions"],
                    "non_train_actions": intent_result["non_train_actions"],
                    "entities": slot_result["entities"],
                    "char_labels": slot_result["char_labels"],
                    "slot_all_o": slot_result["slot_all_o"],
                    "nlu_entry_index": nlu_index,
                }
            )

    return {
        "samples": samples,
        "quarantine": quarantine,
        "alignment": alignment["diagnostics"],
        "audit": audit,
        "target_count": target_count,
        "dialog_domain_filtered_target_count": dialog_domain_filtered_target_count,
    }
