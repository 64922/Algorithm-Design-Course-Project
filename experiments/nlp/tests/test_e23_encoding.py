"""E2/E3 pair tokenization, slot masking, decoding and context cropping tests."""

from pathlib import Path

from e1.encoding import (
    align_token_labels,
    decode_slot_predictions,
    encode_record,
    tokenize_pair_text,
    tokenize_text,
)
from e1.losses import IGNORE_INDEX
from e1_helpers import build_tiny_tokenizer
from e2e3.encoding import (
    encode_context_record,
    prepare_context_pair,
    prepare_context_split,
)
from risawoz.labels import BIO_LABELS, INTENT_LABELS

TEXTS = [
    "为您推荐G1。",
    "那这趟呢？",
    "从杭州到厦门",
    "下周六出发",
    "你好",
    "上海到北京票价多少？",
]


def _tok(tmp_path: Path):
    return build_tiny_tokenizer(tmp_path / "tok", texts=TEXTS)


def _char_labels(utterance: str, spans: list[tuple[str, str]]) -> list[str]:
    labels = ["O"] * len(utterance)
    for substring, entity_type in spans:
        start = utterance.index(substring)
        end = start + len(substring)
        labels[start] = f"B-{entity_type}"
        for position in range(start + 1, end):
            labels[position] = f"I-{entity_type}"
    return labels


def _record(utterance: str, char_labels: list[str], **overrides):
    intent = [0] * len(INTENT_LABELS)
    intent[INTENT_LABELS.index("INFORM_CONSTRAINT")] = 1
    record = {
        "sample_id": "dev:dlg:1",
        "split": "dev",
        "dialogue_id": "dlg",
        "turn_id": 1,
        "utterance": utterance,
        "history": [],
        "char_labels": list(char_labels),
        "intent_multi_hot": intent,
        "intent_loss_mask": False,
        "entities": [],
    }
    record.update(overrides)
    return record


def test_pair_tokenization_marks_context_and_special_tokens_as_slot_ignored(tmp_path):
    tokenizer = _tok(tmp_path)
    tokenized = tokenize_pair_text("为您推荐G1。", "那这趟呢？", tokenizer, max_length=64)
    standalone = tokenize_text("那这趟呢？", tokenizer, max_length=64)
    assert tokenized.token_type_ids[0] == 0
    assert max(tokenized.token_type_ids) == 1
    try:
        sep_index = tokenized.input_ids.index(tokenizer.sep_token_id)
    except ValueError as exc:  # pragma: no cover
        raise AssertionError("first [SEP] not found") from exc
    utterance_mask = tokenized.utterance_token_mask
    assert sum(utterance_mask) == standalone.token_length - 2
    assert all(mask == 0 for mask in utterance_mask[: sep_index + 1])
    context_positions = [
        index
        for index, (mask, special) in enumerate(
            zip(utterance_mask, tokenized.special_tokens_mask, strict=True)
        )
        if mask == 0 and special == 1
    ]
    assert context_positions  # context and special tokens are masked for slot training
    # Utterance offsets stay relative to the current utterance, not the concatenated pair.
    utterance_positions = [index for index, mask in enumerate(utterance_mask) if mask]
    utterance_offsets = [tokenized.offsets[index] for index in utterance_positions]
    standalone_offsets = [
        pair
        for pair, special in zip(
            standalone.offsets, standalone.special_tokens_mask, strict=True
        )
        if not special
    ]
    assert utterance_offsets == standalone_offsets
    assert len(tokenized.context_offsets) == sep_index - 1
    assert tokenized.token_length == standalone.token_length + sep_index


def test_context_slot_labels_are_all_ignored_and_entities_decode_relative_to_utterance(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "从杭州到厦门"
    char_labels = _char_labels(utterance, [("杭州", "DEPARTURE"), ("厦门", "DESTINATION")])
    record = _record(utterance, char_labels)
    encoded, quarantine, issues, info = encode_context_record(
        record,
        tokenizer,
        max_length=64,
        context_text="杭州到厦门的车次为您推荐G1。",
        context_source="previous_system_reply",
        split="dev",
    )
    assert quarantine is None and issues == []
    assert encoded is not None
    assert info["context_trimmed"] is False
    assert info["context_used"] == "杭州到厦门的车次为您推荐G1。"
    assert info["context_source"] == "previous_system_reply"
    assert info["used_pair"] is True
    assert len(encoded.slot_labels) == len(encoded.input_ids)
    kept = [
        label
        for label in encoded.slot_labels
        if label != IGNORE_INDEX
    ]
    assert len(kept) == len(utterance)
    assert kept == [
        BIO_LABELS.index(label) for label in char_labels
    ]
    # Context contains same city words but must never be supervised or decoded.
    context_positions = [
        index for index, mask in enumerate(encoded.special_tokens_mask) if mask == 1
    ]
    assert all(encoded.slot_labels[index] == IGNORE_INDEX for index in context_positions)
    # Build token labels that include predicted entities on current utterance tokens only.
    predicted_ids = list(encoded.slot_labels)
    for index, label in enumerate(encoded.slot_labels):
        if label == IGNORE_INDEX:
            predicted_ids[index] = BIO_LABELS.index("B-DATE")  # must be ignored while decoding
    entities, decoded_char_labels = decode_slot_predictions(
        utterance,
        encoded.offsets,
        encoded.special_tokens_mask,
        predicted_ids,
    )
    assert [(e["type"], e["start"], e["end"], e["text"]) for e in entities] == [
        ("DEPARTURE", 1, 3, "杭州"),
        ("DESTINATION", 4, 6, "厦门"),
    ]
    assert decoded_char_labels == char_labels


def test_first_turn_single_input_matches_e1_encoding(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "上海到北京票价多少？"
    char_labels = _char_labels(utterance, [("上海", "DEPARTURE"), ("北京", "DESTINATION")])
    record = _record(utterance, char_labels, sample_id="dev:dlg:0", turn_id=0)
    e1_sample, e1_quarantine, e1_issues = encode_record(record, tokenizer, 64, split="dev")
    sample, quarantine, issues, info = encode_context_record(
        record,
        tokenizer,
        max_length=64,
        context_text=None,
        context_source="none_no_prior_system_reply",
        split="dev",
    )
    assert e1_quarantine is None and quarantine is None and e1_issues == issues == []
    assert info["used_pair"] is False
    assert info["context_trimmed"] is False
    assert info["context_used"] is None
    assert sample.input_ids == e1_sample.input_ids
    assert sample.token_type_ids == e1_sample.token_type_ids
    assert sample.attention_mask == e1_sample.attention_mask
    assert sample.slot_labels == e1_sample.slot_labels
    assert sample.offsets == e1_sample.offsets


def test_prepare_context_pair_trims_context_prefix_and_keeps_utterance_intact(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "那这趟呢？"
    context = "为您推荐G1。"
    full_pair = tokenize_pair_text(context, utterance, tokenizer, max_length=64)
    standalone = tokenize_text(utterance, tokenizer, max_length=64)
    # Allow room for exactly 3 context tokens plus pair overhead.
    max_length = (standalone.token_length) + 1 + 3
    assert full_pair.token_length > max_length
    prepared = prepare_context_pair(context, utterance, tokenizer, max_length)
    assert prepared.used_pair is True
    assert prepared.context_trimmed is True
    assert prepared.context_used is not None
    assert context.startswith(prepared.context_used)
    assert len(prepared.context_used) < len(context)
    assert prepared.tokenized.token_length <= max_length
    kept_mask = prepared.tokenized.utterance_token_mask
    assert sum(kept_mask) == standalone.token_length - 2
    # Context kept token count equals the fixed budget (3) unless retokenization shrank it.
    assert len(prepared.tokenized.context_offsets) <= 3
    assert prepared.context_info["original_context_token_count"] == len(
        full_pair.context_offsets
    )
    assert prepared.context_info["kept_context_token_count"] == len(
        prepared.tokenized.context_offsets
    )
    assert prepared.context_info["max_context_tokens"] == 3
    assert prepared.context_info["original_context_chars"] == len(context)
    assert prepared.context_info["kept_context_chars"] == len(prepared.context_used)


def test_prepare_context_pair_falls_back_to_single_when_no_room_for_context(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "那这趟呢？"
    standalone = tokenize_text(utterance, tokenizer, max_length=64)
    # Exactly utterance-only max_length: no room for even one context token + pair overhead.
    max_length = standalone.token_length
    prepared = prepare_context_pair("为您推荐G1。", utterance, tokenizer, max_length)
    assert prepared.used_pair is False
    assert prepared.context_trimmed is True
    assert prepared.context_used is None
    assert prepared.tokenized.token_length == max_length
    assert prepared.tokenized.input_ids == standalone.input_ids
    assert prepared.context_info["kept_context_token_count"] == 0


def test_utterance_alone_overlong_is_quarantined_not_silently_truncated(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "上海到北京票价多少？"
    char_labels = ["O"] * len(utterance)
    record = _record(utterance, char_labels, sample_id="dev:dlg_long:1")
    standalone = tokenize_text(utterance, tokenizer, max_length=64)
    max_length = standalone.token_length - 1
    prepared = prepare_context_pair("为您推荐G1。", utterance, tokenizer, max_length)
    assert prepared.overlong is True
    encoded, quarantine, issues, info = encode_context_record(
        record,
        tokenizer,
        max_length=max_length,
        context_text="为您推荐G1。",
        context_source="previous_system_reply",
        split="dev",
    )
    assert encoded is None and issues == []
    assert info["quarantined"] is True
    assert quarantine == {
        "split": "dev",
        "sample_id": "dev:dlg_long:1",
        "token_length": standalone.token_length,
        "max_length": max_length,
        "reason": "overlong",
    }


def test_prepare_context_split_records_traces_and_uses_context_resolver(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "那这趟呢？"
    record = _record(utterance, ["O"] * len(utterance), sample_id="dev:dlg:1")
    resolved = []

    def resolver(item):
        resolved.append(item["sample_id"])
        return {
            "context_text": "为您推荐G1。",
            "context_source": "previous_system_reply",
        }

    prepared = prepare_context_split(
        [record], tokenizer, max_length=64, split="dev", context_resolver=resolver
    )
    assert resolved == ["dev:dlg:1"]
    assert prepared["source_count"] == 1
    assert len(prepared["samples"]) == 1
    assert prepared["quarantine"] == []
    assert prepared["issues"] == []
    trace = prepared["context_traces"][0]
    assert trace["sample_id"] == "dev:dlg:1"
    assert trace["context_source"] == "previous_system_reply"
    assert trace["context_used"] == "为您推荐G1。"
    assert trace["context_trimmed"] is False
    assert trace["used_pair"] is True


def test_align_token_labels_ignores_context_tokens_marked_special(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "从杭州到厦门"
    char_labels = _char_labels(utterance, [("杭州", "DEPARTURE")])
    tokenized = tokenize_pair_text("杭州", utterance, tokenizer, max_length=64)
    labels, issues = align_token_labels(
        char_labels,
        tokenized.offsets,
        tokenized.special_tokens_mask,
        sample_id="dev:x:1",
        split="dev",
    )
    assert issues == []
    assert all(
        labels[index] == IGNORE_INDEX
        for index, special in enumerate(tokenized.special_tokens_mask)
        if special
    )
    supervised = [label for label in labels if label != IGNORE_INDEX]
    assert supervised == [
        BIO_LABELS.index(label)
        for label in ["O", "B-DEPARTURE", "I-DEPARTURE", "O", "O", "O"]
    ]
