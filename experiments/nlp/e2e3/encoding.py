"""E2/E3 句对编码：复用 E1 分词/对齐/解码，先裁剪上下文，当前句绝不截断。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from e1.encoding import (
    EncodedSample,
    TokenizedText,
    align_token_labels,
    tokenize_pair_text,
    tokenize_text,
)
from risawoz.labels import build_model_input


@dataclass
class PreparedContextPair:
    tokenized: TokenizedText
    context_used: str | None
    context_trimmed: bool
    used_pair: bool
    overlong: bool
    context_info: dict[str, Any]


def _single_context_info(max_length: int, utterance_token_length: int) -> dict[str, Any]:
    return {
        "trimmed": False,
        "original_context_token_count": 0,
        "kept_context_token_count": 0,
        "original_context_chars": 0,
        "kept_context_chars": 0,
        "max_context_tokens": max_length - utterance_token_length - 1,
    }


def prepare_context_pair(
    context_text: str | None,
    utterance: str,
    tokenizer: Any,
    max_length: int,
) -> PreparedContextPair:
    """构造句对输入；超长时仅从右端裁剪上下文并保留当前句，当前句自身超限则隔离。"""
    single = tokenize_text(utterance, tokenizer, max_length)
    if single.overlong:
        return PreparedContextPair(
            tokenized=single,
            context_used=None,
            context_trimmed=bool(context_text),
            used_pair=False,
            overlong=True,
            context_info={
                "trimmed": bool(context_text),
                "original_context_token_count": 0,
                "kept_context_token_count": 0,
                "original_context_chars": len(context_text) if context_text else 0,
                "kept_context_chars": 0,
                "max_context_tokens": 0,
            },
        )
    if not context_text:
        return PreparedContextPair(
            tokenized=single,
            context_used=None,
            context_trimmed=False,
            used_pair=False,
            overlong=False,
            context_info=_single_context_info(max_length, single.token_length),
        )
    full_pair = tokenize_pair_text(context_text, utterance, tokenizer, max_length)
    max_context_tokens = max_length - single.token_length - 1
    full_context_tokens = len(full_pair.context_offsets)
    base_info = {
        "original_context_token_count": full_context_tokens,
        "original_context_chars": len(context_text),
        "max_context_tokens": max_context_tokens,
    }
    if not full_pair.overlong:
        return PreparedContextPair(
            tokenized=full_pair,
            context_used=context_text,
            context_trimmed=False,
            used_pair=True,
            overlong=False,
            context_info={
                **base_info,
                "trimmed": False,
                "kept_context_token_count": full_context_tokens,
                "kept_context_chars": len(context_text),
            },
        )
    if max_context_tokens <= 0 or full_context_tokens == 0:
        return PreparedContextPair(
            tokenized=single,
            context_used=None,
            context_trimmed=True,
            used_pair=False,
            overlong=False,
            context_info={
                **base_info,
                "trimmed": True,
                "kept_context_token_count": 0,
                "kept_context_chars": 0,
            },
        )
    keep = min(full_context_tokens, max_context_tokens)
    char_end = full_pair.context_offsets[keep - 1][1]
    candidate = context_text[:char_end]
    while candidate:
        trimmed_pair = tokenize_pair_text(candidate, utterance, tokenizer, max_length)
        if not trimmed_pair.overlong:
            return PreparedContextPair(
                tokenized=trimmed_pair,
                context_used=candidate,
                context_trimmed=True,
                used_pair=True,
                overlong=False,
                context_info={
                    **base_info,
                    "trimmed": True,
                    "kept_context_token_count": len(trimmed_pair.context_offsets),
                    "kept_context_chars": len(candidate),
                },
            )
        candidate = candidate[:-1]
    return PreparedContextPair(
        tokenized=single,
        context_used=None,
        context_trimmed=True,
        used_pair=False,
        overlong=False,
        context_info={
            **base_info,
            "trimmed": True,
            "kept_context_token_count": 0,
            "kept_context_chars": 0,
        },
    )


def encode_context_record(
    record: dict[str, Any],
    tokenizer: Any,
    max_length: int,
    *,
    context_text: str | None,
    context_source: str,
    split: str | None = None,
) -> tuple[EncodedSample | None, dict[str, Any] | None, list[dict[str, Any]], dict[str, Any]]:
    """编码一条 E2/E3 记录；仅当前句 token 有槽位监督，上下文不提供实体监督。"""
    resolved_split = split if split is not None else record.get("split")
    sample_id = record.get("sample_id")
    utterance = build_model_input(record)["utterance"]
    if not isinstance(utterance, str):
        raise ValueError("model input utterance must be a string")
    prepared = prepare_context_pair(context_text, utterance, tokenizer, max_length)
    info: dict[str, Any] = {
        "context_source": context_source,
        "context_text_original": context_text,
        "context_used": prepared.context_used,
        "context_trimmed": prepared.context_trimmed,
        "used_pair": prepared.used_pair,
        "quarantined": prepared.overlong,
        **prepared.context_info,
        "input_token_count": prepared.tokenized.token_length,
    }
    if prepared.overlong:
        quarantine = {
            "split": resolved_split,
            "sample_id": sample_id,
            "token_length": prepared.tokenized.token_length,
            "max_length": int(max_length),
            "reason": "overlong",
        }
        return None, quarantine, [], info
    char_labels = list(record["char_labels"])
    if len(char_labels) != len(utterance):
        raise ValueError(
            f"char_labels length {len(char_labels)} does not match utterance {sample_id}"
        )
    slot_labels, issues = align_token_labels(
        char_labels,
        prepared.tokenized.offsets,
        prepared.tokenized.special_tokens_mask,
        sample_id=sample_id,
        split=resolved_split,
    )
    sample = EncodedSample(
        sample_id=str(sample_id),
        input_ids=prepared.tokenized.input_ids,
        token_type_ids=prepared.tokenized.token_type_ids,
        attention_mask=prepared.tokenized.attention_mask,
        offsets=prepared.tokenized.offsets,
        special_tokens_mask=prepared.tokenized.special_tokens_mask,
        slot_labels=slot_labels,
        intent_multi_hot=[int(value) for value in record["intent_multi_hot"]],
        intent_loss_mask=bool(record["intent_loss_mask"]),
        token_length=prepared.tokenized.token_length,
    )
    return sample, None, issues, info


def prepare_context_split(
    records: Sequence[dict[str, Any]],
    tokenizer: Any,
    max_length: int,
    *,
    split: str,
    context_resolver: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """按 context_resolver 逐条编码，并记录每个样本的上下文来源与裁剪轨迹。"""
    samples: list[EncodedSample] = []
    quarantine: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    traces: list[dict[str, Any]] = []
    for record in records:
        resolved = context_resolver(record)
        sample, quarantine_entry, record_issues, info = encode_context_record(
            record,
            tokenizer,
            max_length,
            context_text=resolved.get("context_text"),
            context_source=str(resolved.get("context_source", "unknown")),
            split=split,
        )
        if quarantine_entry is not None:
            quarantine.append(quarantine_entry)
        if sample is not None:
            samples.append(sample)
        issues.extend(record_issues)
        trace = {
            "sample_id": record.get("sample_id"),
            "split": split,
            "dialogue_id": record.get("dialogue_id"),
            "turn_id": record.get("turn_id"),
            **info,
        }
        trace.update(
            {
                key: value
                for key, value in resolved.items()
                if key not in ("context_text", "context_source")
            }
        )
        traces.append(trace)
    return {
        "split": split,
        "source_count": len(records),
        "samples": samples,
        "quarantine": quarantine,
        "issues": issues,
        "context_traces": traces,
    }
