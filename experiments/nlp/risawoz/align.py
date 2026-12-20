"""Evidence-based alignment between source-data dialogues and task1 NLU entries."""

from __future__ import annotations

from collections.abc import Callable
from difflib import SequenceMatcher
from typing import Any

from .labels import canonical_actions, decode_nlu_tokens, normalize_text


def _entry_history(entry: Any) -> list[Any]:
    if isinstance(entry, list | tuple) and len(entry) > 4 and isinstance(entry[4], list):
        return entry[4]
    return []


def _entry_actions(entry: Any) -> list[Any]:
    if isinstance(entry, list | tuple) and len(entry) > 3 and isinstance(entry[3], list):
        return entry[3]
    return []


def group_nlu_dialogues(nlu_entries: list[Any]) -> list[list[int]]:
    """Segment the flat NLU stream into dialogues using history reset markers.

    In the official task1 NLU files the first user entry of each dialogue has an
    empty history window; later entries keep at most the last three visible messages.
    """
    groups: list[list[int]] = []
    current: list[int] = []
    for index, entry in enumerate(nlu_entries):
        if current and not _entry_history(entry):
            groups.append(current)
            current = [index]
        else:
            current.append(index)
    if current:
        groups.append(current)
    return groups


def _needleman_wunsch(
    rows: int,
    columns: int,
    score: Callable[[int, int], float],
    gap: float,
) -> list[tuple[int | None, int | None]]:
    """Order-preserving sequence alignment maximizing total score."""
    table = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    back: list[list[str | None]] = [[None] * (columns + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        table[i][0] = table[i - 1][0] + gap
        back[i][0] = "up"
    for j in range(1, columns + 1):
        table[0][j] = table[0][j - 1] + gap
        back[0][j] = "left"
    for i in range(1, rows + 1):
        for j in range(1, columns + 1):
            diagonal = table[i - 1][j - 1] + score(i - 1, j - 1)
            up = table[i - 1][j] + gap
            left = table[i][j - 1] + gap
            best = diagonal
            choice = "diag"
            if up > best:
                best = up
                choice = "up"
            if left > best:
                best = left
                choice = "left"
            table[i][j] = best
            back[i][j] = choice

    pairs: list[tuple[int | None, int | None]] = []
    i, j = rows, columns
    while i > 0 or j > 0:
        choice = back[i][j]
        if i > 0 and j > 0 and choice == "diag":
            pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif i > 0 and (j == 0 or choice == "up"):
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    pairs.reverse()
    return pairs


def _dialogue_anchor(dialogue: dict[str, Any]) -> str:
    turns = dialogue.get("dialogue", [])
    if not turns:
        return ""
    return normalize_text(str(turns[0].get("user_utterance", "")))


def _group_anchor(group: list[int], nlu_entries: list[Any]) -> str:
    if not group:
        return ""
    entry = nlu_entries[group[0]]
    tokens = entry[0] if isinstance(entry, list | tuple) and entry else []
    return normalize_text(decode_nlu_tokens([str(token) for token in tokens]))


def _match_dialogues(
    source_dialogues: list[dict[str, Any]],
    nlu_entries: list[Any],
    groups: list[list[int]],
) -> tuple[list[list[int] | None], dict[str, int]]:
    """Pair NLU dialogue groups with source dialogues by order and anchor evidence."""
    diagnostics = {
        "nlu_dialogue_groups": len(groups),
        "matched_dialogue_groups": 0,
        "unmatched_dialogue_groups": 0,
        "dialogue_anchor_mismatches": 0,
    }
    pairings: list[list[int] | None] = [None] * len(source_dialogues)

    if len(groups) == len(source_dialogues):
        for index, (dialogue, group) in enumerate(zip(source_dialogues, groups, strict=True)):
            pairings[index] = group
            if _dialogue_anchor(dialogue) != _group_anchor(group, nlu_entries):
                diagnostics["dialogue_anchor_mismatches"] += 1
        diagnostics["matched_dialogue_groups"] = sum(
            1 for p in pairings if p is not None
        )
        diagnostics["unmatched_dialogue_groups"] = (
            len(groups) - diagnostics["matched_dialogue_groups"]
        )
        return pairings, diagnostics

    # Counts differ: use an order-preserving alignment over dialogue anchors and sizes.
    def group_dialogue_score(group_index: int, dialogue_index: int) -> float:
        group = groups[group_index]
        dialogue = source_dialogues[dialogue_index]
        a = _group_anchor(group, nlu_entries)
        b = _dialogue_anchor(dialogue)
        if a == b:
            text_score = 1.0
        else:
            ratio = SequenceMatcher(None, a, b).ratio()
            text_score = ratio if ratio >= 0.5 else ratio - 1.5
        size_bonus = 0.2 if len(group) == 2 * len(dialogue.get("dialogue", [])) else -0.1
        return text_score + size_bonus

    if len(groups) * len(source_dialogues) <= 2_000_000:
        pairs = _needleman_wunsch(
            len(groups), len(source_dialogues), group_dialogue_score, gap=-0.6
        )
        used_groups: set[int] = set()
        for group_index, dialogue_index in pairs:
            if group_index is not None and dialogue_index is not None:
                pairings[dialogue_index] = groups[group_index]
                used_groups.add(group_index)
    else:  # pragma: no cover - safety valve for unexpectedly huge malformed inputs
        used_groups: set[int] = set()
        by_anchor: dict[str, list[int]] = {}
        for group_index, group in enumerate(groups):
            by_anchor.setdefault(_group_anchor(group, nlu_entries), []).append(group_index)
        for dialogue_index, dialogue in enumerate(source_dialogues):
            candidates = by_anchor.get(_dialogue_anchor(dialogue), [])
            while candidates and candidates[0] in used_groups:
                candidates.pop(0)
            if candidates:
                chosen = candidates.pop(0)
                pairings[dialogue_index] = groups[chosen]
                used_groups.add(chosen)

    diagnostics["matched_dialogue_groups"] = sum(1 for p in pairings if p is not None)
    diagnostics["unmatched_dialogue_groups"] = len(groups) - len(used_groups)
    return pairings, diagnostics


def _align_dialogue(
    dialogue: dict[str, Any],
    group: list[int],
    nlu_entries: list[Any],
) -> tuple[list[int | None], int, int]:
    """Align one dialogue's NLU entries to its ordered user/system utterances."""
    turns = dialogue.get("dialogue", [])
    source_utts: list[dict[str, Any]] = []
    for turn_index, turn in enumerate(turns):
        source_utts.append(
            {
                "turn_index": turn_index,
                "turn_id": turn.get("turn_id", turn_index),
                "role": "user",
                "text": str(turn.get("user_utterance", "")),
                "actions": turn.get("user_actions", []) or [],
            }
        )
        source_utts.append(
            {
                "turn_index": turn_index,
                "turn_id": turn.get("turn_id", turn_index),
                "role": "system",
                "text": str(turn.get("system_utterance", "")),
                "actions": turn.get("system_actions", []) or [],
            }
        )

    nlu_texts = []
    for global_index in group:
        entry = nlu_entries[global_index]
        tokens = entry[0] if isinstance(entry, list | tuple) and entry else []
        nlu_texts.append(normalize_text(decode_nlu_tokens([str(t) for t in tokens])))
    source_texts = [normalize_text(utt["text"]) for utt in source_utts]

    if len(group) == len(source_utts) and nlu_texts == source_texts:
        aligned: list[int | None] = list(group)
        return aligned, len(group), 0

    def pair_score(nlu_local: int, source_local: int) -> float:
        nlu_text = nlu_texts[nlu_local]
        source_text = source_texts[source_local]
        if nlu_text == source_text:
            text_score = 1.0
        else:
            ratio = SequenceMatcher(None, nlu_text, source_text).ratio()
            text_score = ratio if ratio >= 0.5 else ratio - 1.5

        nlu_entry = nlu_entries[group[nlu_local]]
        source_utt = source_utts[source_local]
        history = _entry_history(nlu_entry)
        history_last = normalize_text(str(history[-1])) if history else ""
        turn_index = source_utt["turn_index"]
        role_score = -0.1
        if source_utt["role"] == "user":
            if turn_index == 0:
                if not history:
                    role_score = 0.15
            else:
                previous_system = normalize_text(
                    str(turns[turn_index - 1].get("system_utterance", ""))
                )
                if history and history_last == previous_system:
                    role_score = 0.15
        else:
            current_user = normalize_text(
                str(turns[turn_index].get("user_utterance", ""))
            )
            if history and history_last == current_user:
                role_score = 0.15

        action_score = 0.0
        source_actions = source_utt["actions"]
        nlu_actions = _entry_actions(nlu_entry)
        if source_actions and nlu_actions:
            if canonical_actions(source_actions) == canonical_actions(nlu_actions):
                action_score = 0.1
            else:
                action_score = -0.05
        return text_score + role_score + action_score - 0.001 * abs(nlu_local - source_local)

    pairs = _needleman_wunsch(len(group), len(source_utts), pair_score, gap=-0.6)
    aligned: list[int | None] = [None] * len(source_utts)
    assigned_local: set[int] = set()
    for nlu_local, source_local in pairs:
        if nlu_local is not None and source_local is not None:
            aligned[source_local] = group[nlu_local]
            assigned_local.add(nlu_local)

    # Recover exact-text entries that were reordered relative to source order.
    # Only exact normalized text plus role/history evidence and action agreement qualify.
    def role_evidence(nlu_local: int, source_local: int) -> bool:
        nlu_entry = nlu_entries[group[nlu_local]]
        history = _entry_history(nlu_entry)
        history_last = normalize_text(str(history[-1])) if history else ""
        source_utt = source_utts[source_local]
        turn_index = source_utt["turn_index"]
        if source_utt["role"] == "user":
            if turn_index == 0:
                return not history
            previous_system = normalize_text(
                str(turns[turn_index - 1].get("system_utterance", ""))
            )
            return bool(history) and history_last == previous_system
        current_user = normalize_text(str(turns[turn_index].get("user_utterance", "")))
        return bool(history) and history_last == current_user

    while True:
        unmatched_sources = [k for k, value in enumerate(aligned) if value is None]
        unmatched_nlu = [j for j in range(len(group)) if j not in assigned_local]
        candidates = []
        for j in unmatched_nlu:
            for k in unmatched_sources:
                if nlu_texts[j] != source_texts[k]:
                    continue
                if not role_evidence(j, k):
                    continue
                source_actions = source_utts[k]["actions"]
                nlu_actions = _entry_actions(nlu_entries[group[j]])
                if source_actions and nlu_actions and (
                    canonical_actions(source_actions) != canonical_actions(nlu_actions)
                ):
                    continue
                candidates.append((pair_score(j, k), j, k))
        if not candidates:
            break
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        _, chosen_j, chosen_k = candidates[0]
        aligned[chosen_k] = group[chosen_j]
        assigned_local.add(chosen_j)

    matched = sum(1 for value in aligned if value is not None)
    return aligned, matched, len(group) - matched


def align_split(
    source_dialogues: list[dict[str, Any]],
    nlu_entries: list[Any],
) -> dict[str, Any]:
    """Align an entire split without trusting raw array indices alone."""
    groups = group_nlu_dialogues(nlu_entries)
    pairings, diagnostics = _match_dialogues(source_dialogues, nlu_entries, groups)
    aligned_by_dialogue: list[list[int | None]] = []
    nlu_unmatched = 0
    source_unmatched = 0
    source_utterances = 0
    for dialogue, group in zip(source_dialogues, pairings, strict=True):
        utterance_count = 2 * len(dialogue.get("dialogue", []))
        source_utterances += utterance_count
        if group is None:
            aligned_by_dialogue.append([None] * utterance_count)
            source_unmatched += utterance_count
            continue
        aligned, _matched, group_unmatched = _align_dialogue(
            dialogue, group, nlu_entries
        )
        aligned_by_dialogue.append(aligned)
        nlu_unmatched += group_unmatched
        source_unmatched += sum(1 for item in aligned if item is None)
    if diagnostics["unmatched_dialogue_groups"]:
        matched_groups = {
            tuple(p) for p in pairings if p is not None
        }
        for group in groups:
            if tuple(group) not in matched_groups:
                nlu_unmatched += len(group)

    diagnostics.update(
        {
            "source_dialogues": len(source_dialogues),
            "source_utterances": source_utterances,
            "nlu_entries": len(nlu_entries),
            "nlu_unmatched_entries": nlu_unmatched,
            "source_unmatched_utterances": source_unmatched,
        }
    )
    return {"aligned": aligned_by_dialogue, "diagnostics": diagnostics}


def history_matches_user_role(
    nlu_entry: Any,
    dialogue: dict[str, Any],
    turn_index: int,
) -> bool:
    """Verify that an aligned NLU entry's history window matches a user turn."""
    history = _entry_history(nlu_entry)
    prior: list[str] = []
    for index in range(turn_index):
        turn = dialogue["dialogue"][index]
        prior.append(str(turn.get("user_utterance", "")))
        prior.append(str(turn.get("system_utterance", "")))
    if turn_index == 0:
        return len(history) == 0
    if not history or len(history) > len(prior):
        return False
    expected = [normalize_text(text) for text in prior[-len(history) :]]
    actual = [normalize_text(str(text)) for text in history]
    return actual == expected
