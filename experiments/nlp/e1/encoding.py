"""分词、基于偏移的 BIO 监督对齐与预测解码。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import torch
from risawoz.labels import BIO_LABELS, ENTITY_TYPES, build_model_input

from e1.losses import IGNORE_INDEX

BIO_TO_ID = {label: index for index, label in enumerate(BIO_LABELS)}


class OverlongUtteranceError(ValueError):
    """当句子超过 max_length 个 token 时抛出，不进行截断。"""

    def __init__(self, token_length: int, max_length: int):
        super().__init__(
            f"utterance token length {token_length} exceeds max_length {max_length}; "
            "truncation is disabled"
        )
        self.token_length = int(token_length)
        self.max_length = int(max_length)


@dataclass
class TokenizedText:
    input_ids: list[int]
    token_type_ids: list[int]
    attention_mask: list[int]
    offsets: list[tuple[int, int]]
    special_tokens_mask: list[int]
    token_length: int
    max_length: int
    utterance_token_mask: list[int] = field(default_factory=list)
    context_offsets: list[tuple[int, int]] = field(default_factory=list)

    @property
    def overlong(self) -> bool:
        return self.token_length > self.max_length


@dataclass
class EncodedSample:
    sample_id: str
    input_ids: list[int]
    token_type_ids: list[int]
    attention_mask: list[int]
    offsets: list[tuple[int, int]]
    special_tokens_mask: list[int]
    slot_labels: list[int]
    intent_multi_hot: list[int]
    intent_loss_mask: bool
    token_length: int


def _flatten_single(value: Any) -> list[Any]:
    if isinstance(value, list) and value and isinstance(value[0], list):
        return value[0]
    return value


def _parse_encoded(
    encoded: dict[str, Any], tokenizer: Any, input_ids: list[int]
) -> tuple[list[tuple[int, int]], list[int], list[int], list[int]]:
    """提取 offsets、原始特殊符号掩码、attention_mask 与 token_type_ids。"""
    offsets_raw = encoded.get("offset_mapping")
    if offsets_raw is None:
        offsets_raw = encoded.get("offsets_mapping")
    if offsets_raw is None:
        raise RuntimeError("tokenizer did not return offset mapping")
    offsets = [
        (int(pair[0]), int(pair[1]))
        for pair in _flatten_single(list(offsets_raw))
    ]
    special_raw = encoded.get("special_tokens_mask")
    if special_raw is None:
        special_raw = tokenizer.get_special_tokens_mask(
            input_ids, already_has_special_tokens=True
        )
    raw_special = [int(value) for value in _flatten_single(list(special_raw))]
    attention_raw = encoded.get("attention_mask")
    attention = (
        [1] * len(input_ids)
        if attention_raw is None
        else [int(value) for value in _flatten_single(list(attention_raw))]
    )
    token_type_raw = encoded.get("token_type_ids")
    token_type_ids = (
        [0] * len(input_ids)
        if token_type_raw is None
        else [int(value) for value in _flatten_single(list(token_type_raw))]
    )
    return offsets, raw_special, attention, token_type_ids


def tokenize_text(text: str, tokenizer: Any, max_length: int) -> TokenizedText:
    """对单条当前句进行分词，返回偏移且不截断、不补齐。"""
    encoded = tokenizer(
        text,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
        return_attention_mask=True,
    )
    input_ids = [int(value) for value in _flatten_single(encoded["input_ids"])]
    offsets, raw_special, attention, token_type_ids = _parse_encoded(
        encoded, tokenizer, input_ids
    )
    return TokenizedText(
        input_ids=input_ids,
        token_type_ids=token_type_ids,
        attention_mask=attention,
        offsets=offsets,
        special_tokens_mask=raw_special,
        token_length=len(input_ids),
        max_length=int(max_length),
        utterance_token_mask=[0 if value else 1 for value in raw_special],
        context_offsets=[],
    )


def tokenize_pair_text(
    context_text: str, utterance: str, tokenizer: Any, max_length: int
) -> TokenizedText:
    """对（上下文，当前句）句对分词；上下文与特殊符号标记为槽位忽略。

    当前句 token offsets 相对当前句原文，上下文 token offsets 相对上下文原文。
    `special_tokens_mask` 返回槽位/解码忽略掩码（特殊符号与上下文 token 为 1），
    使 align_token_labels 与 decode_slot_predictions 可直接复用而不监督历史。
    """
    encoded = tokenizer(
        context_text,
        utterance,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
        return_attention_mask=True,
    )
    input_ids = [int(value) for value in _flatten_single(encoded["input_ids"])]
    offsets, raw_special, attention, token_type_ids = _parse_encoded(
        encoded, tokenizer, input_ids
    )
    utterance_token_mask = [
        1 if token_type_ids[index] == 1 and raw_special[index] == 0 else 0
        for index in range(len(input_ids))
    ]
    slot_ignore_mask = [0 if mask else 1 for mask in utterance_token_mask]
    context_offsets = [
        offsets[index]
        for index in range(len(input_ids))
        if token_type_ids[index] == 0 and raw_special[index] == 0
    ]
    return TokenizedText(
        input_ids=input_ids,
        token_type_ids=token_type_ids,
        attention_mask=attention,
        offsets=offsets,
        special_tokens_mask=slot_ignore_mask,
        token_length=len(input_ids),
        max_length=int(max_length),
        utterance_token_mask=utterance_token_mask,
        context_offsets=context_offsets,
    )


def pad_batch_inputs(
    input_ids_list: Sequence[Sequence[int]],
    attention_list: Sequence[Sequence[int]],
    token_type_list: Sequence[Sequence[int]],
    *,
    pad_token_id: int,
    device: torch.device | None = None,
) -> dict[str, torch.Tensor]:
    """将变长序列补齐到批次内最大长度。"""
    if not input_ids_list:
        raise ValueError("cannot build a batch from an empty sequence list")
    max_len = max(len(ids) for ids in input_ids_list)
    padded_ids: list[list[int]] = []
    padded_attention: list[list[int]] = []
    padded_token_type: list[list[int]] = []
    for ids, attention, token_types in zip(
        input_ids_list, attention_list, token_type_list, strict=True
    ):
        pad_len = max_len - len(ids)
        padded_ids.append(list(ids) + [int(pad_token_id)] * pad_len)
        padded_attention.append(list(attention) + [0] * pad_len)
        padded_token_type.append(list(token_types) + [0] * pad_len)
    kwargs = {"dtype": torch.long}
    if device is not None:
        kwargs["device"] = device
    return {
        "input_ids": torch.tensor(padded_ids, **kwargs),
        "attention_mask": torch.tensor(padded_attention, **kwargs),
        "token_type_ids": torch.tensor(padded_token_type, **kwargs),
    }


def _derive_entities(char_labels: Sequence[str]) -> tuple[list[dict[str, Any]], list[int | None]]:
    entities: list[list[Any]] = []
    char_entity_ids: list[int | None] = [None] * len(char_labels)
    current: list[Any] | None = None
    for index, label in enumerate(char_labels):
        if label == "O":
            current = None
        elif label.startswith("B-"):
            entity_type = label[2:]
            if entity_type not in ENTITY_TYPES:
                raise ValueError(f"unsupported char BIO label: {label!r}")
            current = [entity_type, index, index + 1, len(entities)]
            entities.append(current)
        elif label.startswith("I-"):
            entity_type = label[2:]
            if current is None or current[0] != entity_type:
                raise ValueError(f"malformed char BIO label {label!r} at {index}")
            current[2] = index + 1
        else:
            raise ValueError(f"unsupported char BIO label: {label!r}")
        if current is not None:
            char_entity_ids[index] = int(current[3])
    entity_dicts = [
        {"type": entity[0], "start": entity[1], "end": entity[2]}
        for entity in entities
    ]
    return entity_dicts, char_entity_ids


def _make_issue(
    *,
    split: str | None,
    sample_id: str | None,
    token_index: int,
    offsets: tuple[int, int],
    reason: str,
    detail: str,
) -> dict[str, Any]:
    return {
        "split": split,
        "sample_id": sample_id,
        "token_index": int(token_index),
        "token_offsets": [int(offsets[0]), int(offsets[1])],
        "reason": reason,
        "detail": detail,
    }


def align_token_labels(
    char_labels: Sequence[str],
    offsets: Sequence[Sequence[int]],
    special_tokens_mask: Sequence[int],
    *,
    sample_id: str | None = None,
    split: str | None = None,
) -> tuple[list[int], list[dict[str, Any]]]:
    """将字级 BIO 映射为子词级 BIO；无效的子词监督会屏蔽并记录。"""
    if len(offsets) != len(special_tokens_mask):
        raise ValueError("offsets and special_tokens_mask length mismatch")
    entities, char_entity_ids = _derive_entities(char_labels)
    utterance_length = len(char_labels)

    first_covering: dict[int, int] = {}
    for token_index, (is_special, raw_offsets) in enumerate(
        zip(special_tokens_mask, offsets, strict=True)
    ):
        if int(is_special):
            continue
        start, end = int(raw_offsets[0]), int(raw_offsets[1])
        if not (0 <= start < end <= utterance_length):
            continue
        for entity_id, entity in enumerate(entities):
            if start < entity["end"] and end > entity["start"]:
                first_covering.setdefault(entity_id, token_index)

    labels: list[int] = []
    issues: list[dict[str, Any]] = []
    for token_index, (is_special, raw_offsets) in enumerate(
        zip(special_tokens_mask, offsets, strict=True)
    ):
        if int(is_special):
            labels.append(IGNORE_INDEX)
            continue
        start, end = int(raw_offsets[0]), int(raw_offsets[1])
        if start == end:
            issues.append(
                _make_issue(
                    split=split,
                    sample_id=sample_id,
                    token_index=token_index,
                    offsets=(start, end),
                    reason="empty_offset",
                    detail=f"token offset is empty in utterance of length {utterance_length}",
                )
            )
            labels.append(IGNORE_INDEX)
            continue
        if start < 0 or end > utterance_length or start > end:
            issues.append(
                _make_issue(
                    split=split,
                    sample_id=sample_id,
                    token_index=token_index,
                    offsets=(start, end),
                    reason="offset_out_of_range",
                    detail=f"offsets [{start}, {end}) outside utterance length {utterance_length}",
                )
            )
            labels.append(IGNORE_INDEX)
            continue
        slice_entity_ids = char_entity_ids[start:end]
        covered_ids = {entity_id for entity_id in slice_entity_ids if entity_id is not None}
        has_o = any(entity_id is None for entity_id in slice_entity_ids)
        if covered_ids and has_o:
            issues.append(
                _make_issue(
                    split=split,
                    sample_id=sample_id,
                    token_index=token_index,
                    offsets=(start, end),
                    reason="cross_o_entity_boundary",
                    detail=f"token spans O and entity labels: {list(char_labels[start:end])}",
                )
            )
            labels.append(IGNORE_INDEX)
            continue
        if len(covered_ids) > 1:
            issues.append(
                _make_issue(
                    split=split,
                    sample_id=sample_id,
                    token_index=token_index,
                    offsets=(start, end),
                    reason="cross_different_entities",
                    detail=(
                        f"token spans multiple entities "
                        f"{sorted(entities[entity_id]['type'] for entity_id in covered_ids)}"
                    ),
                )
            )
            labels.append(IGNORE_INDEX)
            continue
        if not covered_ids:
            labels.append(BIO_TO_ID["O"])
            continue
        entity_id = next(iter(covered_ids))
        entity_type = entities[entity_id]["type"]
        prefix = "B" if first_covering.get(entity_id) == token_index else "I"
        labels.append(BIO_TO_ID[f"{prefix}-{entity_type}"])
    return labels, issues


def encode_record(
    record: dict[str, Any],
    tokenizer: Any,
    max_length: int,
    *,
    split: str | None = None,
) -> tuple[EncodedSample | None, dict[str, Any] | None, list[dict[str, Any]]]:
    """编码一条带标签记录；超长记录会被隔离，绝不截断。"""
    resolved_split = split if split is not None else record.get("split")
    sample_id = record.get("sample_id")
    utterance = build_model_input(record)["utterance"]
    if not isinstance(utterance, str):
        raise ValueError("model input utterance must be a string")
    tokenized = tokenize_text(utterance, tokenizer, max_length)
    if tokenized.overlong:
        quarantine = {
            "split": resolved_split,
            "sample_id": sample_id,
            "token_length": tokenized.token_length,
            "max_length": int(max_length),
            "reason": "overlong",
        }
        return None, quarantine, []
    char_labels = list(record["char_labels"])
    if len(char_labels) != len(utterance):
        raise ValueError(
            f"char_labels length {len(char_labels)} does not match utterance {sample_id}"
        )
    slot_labels, issues = align_token_labels(
        char_labels,
        tokenized.offsets,
        tokenized.special_tokens_mask,
        sample_id=sample_id,
        split=resolved_split,
    )
    intent_multi_hot = [int(value) for value in record["intent_multi_hot"]]
    sample = EncodedSample(
        sample_id=str(sample_id),
        input_ids=tokenized.input_ids,
        token_type_ids=tokenized.token_type_ids,
        attention_mask=tokenized.attention_mask,
        offsets=tokenized.offsets,
        special_tokens_mask=tokenized.special_tokens_mask,
        slot_labels=slot_labels,
        intent_multi_hot=intent_multi_hot,
        intent_loss_mask=bool(record["intent_loss_mask"]),
        token_length=tokenized.token_length,
    )
    return sample, None, issues


def prepare_split_encoding(
    records: Sequence[dict[str, Any]],
    tokenizer: Any,
    max_length: int,
    *,
    split: str,
) -> dict[str, Any]:
    """将划分记录编码为样本、超长隔离项与对齐问题。"""
    samples: list[EncodedSample] = []
    quarantine: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for record in records:
        sample, quarantine_entry, record_issues = encode_record(
            record, tokenizer, max_length, split=split
        )
        if quarantine_entry is not None:
            quarantine.append(quarantine_entry)
        if sample is not None:
            samples.append(sample)
        issues.extend(record_issues)
    return {
        "split": split,
        "source_count": len(records),
        "samples": samples,
        "quarantine": quarantine,
        "issues": issues,
    }


def decode_slot_predictions(
    utterance: str,
    offsets: Sequence[Sequence[int]],
    special_tokens_mask: Sequence[int],
    token_label_ids: Sequence[int],
) -> tuple[list[dict[str, Any]], list[str]]:
    """将子词 BIO 预测解码为字级 BIO 与半开区间实体跨度。"""
    if len(offsets) != len(special_tokens_mask):
        raise ValueError("offsets and special_tokens_mask length mismatch")
    if len(token_label_ids) != len(offsets):
        raise ValueError("token label count does not match offsets")
    length = len(utterance)
    entities: list[dict[str, Any]] = []
    active: list[Any] | None = None

    def flush() -> None:
        nonlocal active
        if active is not None:
            entity_type, start, end = active
            if 0 <= start < end <= length:
                entities.append(
                    {
                        "type": entity_type,
                        "start": start,
                        "end": end,
                        "text": utterance[start:end],
                    }
                )
            active = None

    for token_index, (is_special, raw_offsets, raw_label_id) in enumerate(
        zip(special_tokens_mask, offsets, token_label_ids, strict=True)
    ):
        if int(is_special):
            continue
        start, end = int(raw_offsets[0]), int(raw_offsets[1])
        if not (0 <= start < end <= length):
            continue
        label_id = int(raw_label_id)
        if not 0 <= label_id < len(BIO_LABELS):
            raise ValueError(f"invalid BIO label id {label_id} at token {token_index}")
        label = BIO_LABELS[label_id]
        if label == "O":
            flush()
            continue
        prefix, entity_type = label.split("-", 1)
        if prefix == "B":
            flush()
            active = [entity_type, start, end]
            continue
        if active is not None and active[0] == entity_type and active[2] <= start:
            active[2] = max(active[2], end)
        else:
            flush()
            active = [entity_type, start, end]
    flush()

    char_labels = ["O"] * length
    for entity in entities:
        start, end, entity_type = entity["start"], entity["end"], entity["type"]
        char_labels[start] = f"B-{entity_type}"
        for position in range(start + 1, end):
            char_labels[position] = f"I-{entity_type}"
    return entities, char_labels
