"""Frozen label schema, action mapping, and BIO span encoding for RiSAWOZ train domain."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

INTENT_LABEL_VERSION = "risawoz-train-intent-v1"
BIO_LABEL_VERSION = "risawoz-train-bio-v1"
SCHEMA_VERSION = "risawoz-train-sample-v1"

TRAIN_DOMAIN = "火车"
SPLIT_ORDER = ("train", "dev", "test")

CORE_INTENT_LABELS = (
    "INFORM_CONSTRAINT",
    "REQUEST_TRAIN",
    "REQUEST_PRICE",
    "REQUEST_DEPARTURE_TIME",
    "REQUEST_ARRIVAL_TIME",
    "REQUEST_DURATION",
)
# GREETING and GENERAL were audited on the frozen training split (see docs/risawoz-data-audit.md).
INTENT_LABELS = CORE_INTENT_LABELS + ("GREETING", "GENERAL")

INFORM_CONSTRAINT_ATTRS = ("出发地", "目的地", "日期", "车型", "坐席")
REQUEST_ATTR_TO_LABEL = {
    "车次信息": "REQUEST_TRAIN",
    "票价": "REQUEST_PRICE",
    "出发时间": "REQUEST_DEPARTURE_TIME",
    "到达时间": "REQUEST_ARRIVAL_TIME",
    "时长": "REQUEST_DURATION",
}
ACTION_TO_LABEL = {
    "Greeting": "GREETING",
    "General": "GENERAL",
}

ATTR_TO_ENTITY = {
    "出发地": "DEPARTURE",
    "目的地": "DESTINATION",
    "日期": "DATE",
    "车型": "TRAIN_TYPE",
    "坐席": "SEAT_TYPE",
}
ENTITY_TYPES = ("DEPARTURE", "DESTINATION", "DATE", "TRAIN_TYPE", "SEAT_TYPE")
BIO_LABELS = ("O",) + tuple(
    f"{prefix}-{entity_type}"
    for entity_type in ENTITY_TYPES
    for prefix in ("B", "I")
)


class SupervisionError(ValueError):
    """Raised when aligned supervision cannot be trusted or encoded."""

    def __init__(self, reason: str, detail: str | None = None):
        super().__init__(reason if detail is None else f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def normalize_text(text: str) -> str:
    """Whitespace-insensitive, case-insensitive comparison form (not stored as data)."""
    return re.sub(r"\s+", "", text).lower()


def canonical_actions(actions: Iterable[Sequence[Any]]) -> list[tuple[str, str, str, str]]:
    """Semantic comparison form for action arrays: strip whitespace in values, ignore order."""
    result = []
    for action in actions:
        values = [str(item) for item in action]
        while len(values) < 4:
            values.append("")
        result.append((values[0], values[1], values[2], normalize_text(values[3])))
    return sorted(result)


def map_intent_actions(actions: Iterable[Sequence[Any]]) -> dict[str, Any]:
    """Map one turn's raw user_actions to frozen multi-hot intents and audit side lists."""
    supported: set[str] = set()
    unknown: set[str] = set()
    non_train: set[str] = set()

    for action in actions:
        values = [str(item) for item in action]
        while len(values) < 4:
            values.append("")
        act, domain, attr, _value = values[:4]
        if domain != TRAIN_DOMAIN:
            non_train.add(f"{act}|{domain}|{attr}")
            continue
        label: str | None = None
        if act == "Inform" and attr in INFORM_CONSTRAINT_ATTRS:
            label = "INFORM_CONSTRAINT"
        elif act == "Request" and attr in REQUEST_ATTR_TO_LABEL:
            label = REQUEST_ATTR_TO_LABEL[attr]
        elif act in ACTION_TO_LABEL:
            label = ACTION_TO_LABEL[act]
        if label is None:
            unknown.add(f"{act}|{domain}|{attr}")
        else:
            supported.add(label)

    labels = [label for label in INTENT_LABELS if label in supported]
    multi_hot = [1 if label in supported else 0 for label in INTENT_LABELS]
    return {
        "labels": labels,
        "multi_hot": multi_hot,
        "intent_loss_mask": not labels,
        "unknown_actions": sorted(unknown),
        "non_train_actions": sorted(non_train),
    }


def decode_nlu_tokens(tokens: Sequence[str]) -> str:
    """Decode BERT WordPiece-style tokens (continuation tokens carry a '##' prefix)."""
    return "".join(token.removeprefix("##") for token in tokens)


def map_tokens_to_char_spans(
    tokens: Sequence[str], original_text: str
) -> list[tuple[int, int]] | None:
    """Map NLU tokens to half-open character spans in the original utterance.

    NLU tokens are lower-cased and whitespace-free. Returns None when the token
    stream cannot be traced to the original characters.
    """
    pieces = [token.removeprefix("##") for token in tokens]
    decoded = "".join(pieces)

    norm_chars: list[str] = []
    orig_indices: list[int] = []
    for index, char in enumerate(original_text):
        if char.isspace():
            continue
        lowered = char.lower()
        if len(lowered) != 1:
            return None
        norm_chars.append(lowered)
        orig_indices.append(index)
    normalized_original = "".join(norm_chars)
    decoded_lower = decoded.lower()
    if decoded_lower != normalized_original:
        return None

    spans: list[tuple[int, int]] = []
    pointer = 0
    for piece in pieces:
        piece_lower = piece.lower()
        if len(piece_lower) != len(piece):
            return None
        if not piece:
            position = orig_indices[pointer] if pointer < len(orig_indices) else len(original_text)
            spans.append((position, position))
            continue
        next_pointer = pointer + len(piece_lower)
        if normalized_original[pointer:next_pointer] != piece_lower:
            return None
        spans.append((orig_indices[pointer], orig_indices[next_pointer - 1] + 1))
        pointer = next_pointer
    if pointer != len(normalized_original):
        return None
    return spans


def encode_entities(
    tokens: Sequence[str], tags: Sequence[str], original_text: str
) -> dict[str, Any]:
    """Convert NLU BIO tags to validated char spans and 11-class char BIO labels."""
    if len(tokens) != len(tags):
        raise SupervisionError("invalid_bio", "token/tag length mismatch")

    token_spans: list[tuple[int, int, str]] = []
    current: list[Any] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            token_spans.append((current[0], current[1], current[2]))
            current = None

    for index, raw_tag in enumerate(tags):
        tag = str(raw_tag)
        if tag == "O":
            flush()
            continue
        parts = tag.split("+")
        if len(parts) != 4:
            raise SupervisionError("invalid_bio", f"malformed tag {tag!r}")
        bio, act, domain, attr = parts
        if bio not in ("B", "I"):
            raise SupervisionError("invalid_bio", f"bad BIO prefix in {tag!r}")
        if act != "Inform" or domain != TRAIN_DOMAIN or attr not in ATTR_TO_ENTITY:
            raise SupervisionError("unsupported_entity_tag", tag)
        entity_type = ATTR_TO_ENTITY[attr]
        if bio == "B":
            flush()
            current = [index, index + 1, entity_type]
        else:
            if current is None or current[2] != entity_type:
                raise SupervisionError("invalid_bio", f"I without matching B at token {index}")
            current[1] = index + 1
    flush()

    char_spans = map_tokens_to_char_spans(tokens, original_text)
    if char_spans is None:
        raise SupervisionError("text_mismatch", "NLU tokens are not traceable to original text")

    entities: list[dict[str, Any]] = []
    last_end = -1
    for start_token, end_token, entity_type in token_spans:
        start = char_spans[start_token][0]
        end = char_spans[end_token - 1][1]
        if start >= end or start < 0 or end > len(original_text):
            raise SupervisionError(
                "unreadable_boundary", f"empty or out-of-range span {start}:{end}"
            )
        if start < last_end:
            raise SupervisionError("overlapping_entities", f"overlap at {start}")
        decoded_fragment = decode_nlu_tokens(tokens[start_token:end_token])
        span_text = original_text[start:end]
        if normalize_text(span_text) != normalize_text(decoded_fragment):
            raise SupervisionError(
                "unreadable_boundary",
                f"span text {span_text!r} does not match token fragment {decoded_fragment!r}",
            )
        entities.append(
            {"type": entity_type, "start": start, "end": end, "text": span_text}
        )
        last_end = end

    char_labels = ["O"] * len(original_text)
    for entity in entities:
        start, end, entity_type = entity["start"], entity["end"], entity["type"]
        char_labels[start] = f"B-{entity_type}"
        for position in range(start + 1, end):
            char_labels[position] = f"I-{entity_type}"

    if any(label not in BIO_LABELS for label in char_labels):
        raise SupervisionError("invalid_bio", "encoded label outside frozen BIO schema")
    return {
        "entities": entities,
        "char_labels": char_labels,
        "slot_all_o": not entities,
    }


def build_model_input(record: dict[str, Any]) -> dict[str, Any]:
    """The only fields visible to the model: current utterance plus prior visible history.

    Labels, actions, belief state, current system reply and future messages are excluded.
    """
    return {
        "utterance": record["utterance"],
        "history": [
            {"turn_id": item["turn_id"], "role": item["role"], "text": item["text"]}
            for item in record["history"]
        ],
    }
