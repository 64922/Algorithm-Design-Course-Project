"""Small synthetic RiSAWOZ-shaped fixtures for unit tests (no real data)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path


def nlu_tokens(text: str) -> list[str]:
    return [char.lower() for char in text if not char.isspace()]


def build_tags(text: str, spans: list[tuple[str, str]]) -> list[str]:
    tokens = nlu_tokens(text)
    index_map: dict[int, int] = {}
    token_index = 0
    for char_index, char in enumerate(text):
        if char.isspace():
            continue
        index_map[char_index] = token_index
        token_index += 1
    tags = ["O"] * len(tokens)
    for substring, attr in spans:
        start = text.index(substring)
        end = start + len(substring)
        token_start = index_map[start]
        token_end = index_map[end - 1]
        tags[token_start] = f"B+Inform+火车+{attr}"
        for position in range(token_start + 1, token_end + 1):
            tags[position] = f"I+Inform+火车+{attr}"
    return tags


def nlu_entry(
    text: str,
    actions: list[list[str]],
    history: list[str],
    spans: list[tuple[str, str]] | None = None,
    tokens: list[str] | None = None,
    tags: list[str] | None = None,
) -> list:
    if tokens is None:
        tokens = nlu_tokens(text)
    if tags is None:
        tags = build_tags(text, spans or [])
    return [tokens, tags, [], actions, history]


def make_dialogue(
    dialogue_id: str,
    turns: list[dict],
    domains: list[str] | None = None,
) -> dict:
    for index, turn in enumerate(turns):
        turn["turn_id"] = index
    return {
        "dialogue_id": dialogue_id,
        "goal": "",
        "domains": domains or ["火车"],
        "dialogue": turns,
    }


def make_turn(
    user_utterance: str,
    system_utterance: str,
    user_actions: list[list[str]],
    system_actions: list[list[str]] | None = None,
) -> dict:
    return {
        "turn_id": 0,
        "turn_domain": ["火车"],
        "user_utterance": user_utterance,
        "system_utterance": system_utterance,
        "user_actions": user_actions,
        "system_actions": system_actions or [],
        "belief_state": {"inform slot-values": {"secret_state": "must_not_leak"}},
    }


def build_nlu_for_dialogue(
    dialogue: dict,
    span_map: dict[tuple[int, str], list[tuple[str, str]]] | None = None,
    action_override: dict[tuple[int, str], list[list[str]]] | None = None,
    history_override: dict[tuple[int, str], list[str]] | None = None,
) -> list[list]:
    span_map = span_map or {}
    action_override = action_override or {}
    history_override = history_override or {}
    entries: list[list] = []
    prior: list[str] = []
    for turn_index, turn in enumerate(dialogue["dialogue"]):
        user_text = turn["user_utterance"]
        system_text = turn["system_utterance"]
        user_actions = action_override.get(
            (turn_index, "user"), turn.get("user_actions", [])
        )
        system_actions = action_override.get(
            (turn_index, "system"), turn.get("system_actions", [])
        )
        user_history = history_override.get(
            (turn_index, "user"), prior[-3:]
        )
        entries.append(
            nlu_entry(
                user_text,
                user_actions,
                user_history,
                spans=span_map.get((turn_index, "user"), []),
            )
        )
        system_history = history_override.get(
            (turn_index, "system"), (prior + [user_text])[-3:]
        )
        entries.append(
            nlu_entry(
                system_text,
                system_actions,
                system_history,
                spans=span_map.get((turn_index, "system"), []),
            )
        )
        prior.extend([user_text, system_text])
    return entries


def two_turn_dialogue() -> tuple[dict, list[list]]:
    """A two-turn train dialogue with target user turns and tagged entities."""
    dialogue = make_dialogue(
        "train_syn_1###1",
        [
            make_turn(
                "你好，我下周六从杭州去厦门",
                "为您推荐G1。",
                [
                    ["Inform", "火车", "日期", "下 周六"],
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                    ["Request", "火车", "车次信息", ""],
                    ["Greeting", "火车", "", ""],
                ],
            ),
            make_turn(
                "杭州到厦门票价是多少？",
                "票价350元。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                    ["Request", "火车", "票价", ""],
                ],
            ),
        ],
    )
    spans = {
        (0, "user"): [
            ("下周六", "日期"),
            ("杭州", "出发地"),
            ("厦门", "目的地"),
        ],
        (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
    }
    nlu = build_nlu_for_dialogue(dialogue, span_map=spans)
    return dialogue, nlu


def write_synthetic_archives(
    directory: Path,
    splits: dict[str, tuple[list[dict], list[list]]],
) -> tuple[Path, Path]:
    """Write source-data.zip and task1-data-NLU.zip with official member names."""
    source_zip = directory / "source-data.zip"
    nlu_zip = directory / "task1-data-NLU.zip"
    source_members = {
        "train": "source-data/all_train10000.json",
        "dev": "source-data/all_dev600.json",
        "test": "source-data/all_test600_new.json",
    }
    nlu_members = {
        "train": "task1-data-NLU/train_data.json",
        "dev": "task1-data-NLU/val_data.json",
        "test": "task1-data-NLU/test_data.json_all",
    }
    with zipfile.ZipFile(source_zip, "w") as zf:
        for split in ("train", "dev", "test"):
            dialogs = splits.get(split, ([], []))[0]
            zf.writestr(
                source_members[split],
                json.dumps(dialogs, ensure_ascii=False).encode("utf-8"),
            )
    with zipfile.ZipFile(nlu_zip, "w") as zf:
        for split in ("train", "dev", "test"):
            entries = splits.get(split, ([], []))[1]
            zf.writestr(
                nlu_members[split],
                json.dumps(entries, ensure_ascii=False).encode("utf-8"),
            )
    return source_zip, nlu_zip
