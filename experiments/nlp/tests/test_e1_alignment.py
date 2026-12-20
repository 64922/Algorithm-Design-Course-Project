from pathlib import Path

from e1.encoding import (
    align_token_labels,
    decode_slot_predictions,
    encode_record,
    prepare_split_encoding,
    tokenize_text,
)
from e1_helpers import build_tiny_tokenizer
from risawoz.labels import BIO_LABELS, INTENT_LABELS

IGNORE = -100
SHANGHAI_EXTRA = ("shang", "##hai")
TEXTS = ["Shanghai北京", "从上海到北京", "  Shanghai  北京 "]


def _tok(tmp_path: Path):
    return build_tiny_tokenizer(tmp_path / "tok", texts=TEXTS, extra_tokens=SHANGHAI_EXTRA)


def _label_id(label: str) -> int:
    return BIO_LABELS.index(label)


def _encode(utterance, char_labels, **overrides):
    intent = [0] * len(INTENT_LABELS)
    intent[INTENT_LABELS.index("INFORM_CONSTRAINT")] = 1
    record = {
        "sample_id": "train:syn:0",
        "utterance": utterance,
        "history": [],
        "char_labels": list(char_labels),
        "intent_multi_hot": intent,
        "intent_loss_mask": False,
    }
    record.update(overrides)
    return record


def test_token_offsets_map_entity_to_b_i_and_mask_special_tokens(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "Shanghai北京"
    encoded = tokenizer(
        utterance,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets = encoded["offset_mapping"]
    # "Shanghai" is split into two subtokens; each Chinese character is one token.
    assert offsets[1] == (0, 5) and offsets[2] == (5, 8)
    char_labels = ["O"] * len(utterance)
    char_labels[0] = "B-DESTINATION"
    for index in range(1, 8):
        char_labels[index] = "I-DESTINATION"
    # Make 北京 a separate DATE entity after Shanghai ends.
    for index in range(8, 10):
        char_labels[index] = "B-DATE" if index == 8 else "I-DATE"
    labels, issues = align_token_labels(
        char_labels,
        offsets,
        encoded["special_tokens_mask"],
        sample_id="s1",
        split="train",
    )
    assert issues == []
    assert labels[0] == IGNORE and labels[-1] == IGNORE
    assert labels[1] == _label_id("B-DESTINATION")
    assert labels[2] == _label_id("I-DESTINATION")
    assert labels[3] == _label_id("B-DATE")
    assert labels[4] == _label_id("I-DATE")


def test_token_crossing_o_entity_boundary_is_masked_and_recorded(tmp_path):
    tokenizer = _tok(tmp_path)
    encoded = tokenizer(
        "Shanghai",
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets = encoded["offset_mapping"]
    # Entity covers characters [0, 3) only; first subtoken covers [0, 5).
    char_labels = ["B-DATE", "I-DATE", "I-DATE", "O", "O", "O", "O", "O"]
    labels, issues = align_token_labels(
        char_labels,
        offsets,
        encoded["special_tokens_mask"],
        sample_id="train:x:1",
        split="train",
    )
    assert labels[1] == IGNORE
    assert labels[2] == _label_id("O")
    assert len(issues) == 1
    issue = issues[0]
    assert issue["sample_id"] == "train:x:1"
    assert issue["split"] == "train"
    assert issue["token_index"] == 1
    assert issue["token_offsets"] == [0, 5]
    assert issue["reason"] == "cross_o_entity_boundary"


def test_token_crossing_different_entities_is_masked_and_following_token_continues_i(tmp_path):
    tokenizer = _tok(tmp_path)
    encoded = tokenizer(
        "Shanghai",
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets = encoded["offset_mapping"]
    # First subtoken [0,5) crosses DATE -> DESTINATION; second [5,8) stays in DESTINATION.
    char_labels = [
        "B-DATE",
        "I-DATE",
        "I-DATE",
        "B-DESTINATION",
        "I-DESTINATION",
        "I-DESTINATION",
        "I-DESTINATION",
        "I-DESTINATION",
    ]
    labels, issues = align_token_labels(char_labels, offsets, encoded["special_tokens_mask"])
    assert labels[1] == IGNORE
    assert labels[2] == _label_id("I-DESTINATION")
    assert len(issues) == 1
    assert issues[0]["reason"] == "cross_different_entities"
    assert issues[0]["token_offsets"] == [0, 5]


def test_invalid_or_empty_token_offsets_are_masked_with_issue():
    char_labels = ["O", "O", "O"]
    offsets = [(0, 0), (2, 9), (0, 1)]
    special = [0, 0, 0]
    labels, issues = align_token_labels(
        char_labels, offsets, special, sample_id="s", split="dev"
    )
    assert labels == [IGNORE, IGNORE, _label_id("O")]
    reasons = [issue["reason"] for issue in issues]
    assert reasons == ["empty_offset", "offset_out_of_range"]
    assert issues[0]["token_index"] == 0
    assert issues[1]["token_offsets"] == [2, 9]
    assert all(issue["sample_id"] == "s" for issue in issues)


def test_encode_record_keeps_half_open_spans_and_quarantines_overlong_without_truncation(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "从上海到北京"
    char_labels = ["O", "B-DEPARTURE", "I-DEPARTURE", "O", "B-DESTINATION", "I-DESTINATION"]
    record = _encode(utterance, char_labels)
    sample, quarantine, issues = encode_record(
        record, tokenizer, max_length=32, split="train"
    )
    assert quarantine is None and issues == []
    assert sample is not None
    assert len(sample.slot_labels) == len(sample.input_ids)
    assert sample.slot_labels[0] == IGNORE and sample.slot_labels[-1] == IGNORE
    assert sample.offsets[sample.slot_labels.index(_label_id("B-DEPARTURE"))] == (1, 2)
    # Offsets allow reading entity text back from the original utterance.
    offsets = [
        pair
        for pair, label in zip(sample.offsets, sample.slot_labels, strict=True)
        if label == _label_id("B-DEPARTURE")
    ]
    assert utterance[offsets[0][0] : offsets[0][1]] == "上"

    tokenized = tokenize_text(utterance, tokenizer, max_length=32)
    overlong_limit = tokenized.token_length - 1
    sample_over, quarantine_over, issues_over = encode_record(
        record, tokenizer, max_length=overlong_limit, split="train"
    )
    assert sample_over is None and issues_over == []
    assert quarantine_over is not None
    assert quarantine_over["sample_id"] == "train:syn:0"
    assert quarantine_over["split"] == "train"
    assert quarantine_over["token_length"] == tokenized.token_length
    assert quarantine_over["max_length"] == overlong_limit
    assert quarantine_over["reason"] == "overlong"

    prepared = prepare_split_encoding(
        [record, {**record, "sample_id": "train:syn:1"}],
        tokenizer,
        max_length=overlong_limit,
        split="train",
    )
    assert prepared["source_count"] == 2
    assert prepared["samples"] == []
    assert len(prepared["quarantine"]) == 2
    assert all(entry["reason"] == "overlong" for entry in prepared["quarantine"])


def test_decode_slot_predictions_maps_chinese_english_subwords_and_spaces(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "从上海到北京"
    encoded = tokenizer(
        utterance,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets = encoded["offset_mapping"]
    special = encoded["special_tokens_mask"]
    labels = [0] * len(offsets)
    # tokens: [CLS], 从, 上, 海, 到, 北, 京, [SEP]
    labels[1] = _label_id("O")
    labels[2] = _label_id("B-DEPARTURE")
    labels[3] = _label_id("I-DEPARTURE")
    labels[4] = _label_id("O")
    labels[5] = _label_id("B-DESTINATION")
    labels[6] = _label_id("I-DESTINATION")
    entities, char_labels = decode_slot_predictions(utterance, offsets, special, labels)
    assert entities == [
        {"type": "DEPARTURE", "start": 1, "end": 3, "text": "上海"},
        {"type": "DESTINATION", "start": 4, "end": 6, "text": "北京"},
    ]
    assert char_labels == ["O", "B-DEPARTURE", "I-DEPARTURE", "O", "B-DESTINATION", "I-DESTINATION"]

    english = "Shanghai"
    enc_en = tokenizer(
        english,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets_en = enc_en["offset_mapping"]
    special_en = enc_en["special_tokens_mask"]
    token_labels_en = [0] * len(offsets_en)
    token_labels_en[1] = _label_id("B-DESTINATION")
    token_labels_en[2] = _label_id("I-DESTINATION")
    entities_en, char_labels_en = decode_slot_predictions(
        english, offsets_en, special_en, token_labels_en
    )
    assert entities_en == [
        {"type": "DESTINATION", "start": 0, "end": 8, "text": "Shanghai"}
    ]
    assert char_labels_en == ["B-DESTINATION"] + ["I-DESTINATION"] * 7

    spaced = "  Shanghai  北京 "
    enc_sp = tokenizer(
        spaced,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets_sp = enc_sp["offset_mapping"]
    special_sp = enc_sp["special_tokens_mask"]
    token_labels_sp = [0] * len(offsets_sp)
    token_labels_sp[1] = _label_id("B-DESTINATION")
    token_labels_sp[2] = _label_id("I-DESTINATION")
    token_labels_sp[3] = _label_id("B-DESTINATION")
    token_labels_sp[4] = _label_id("I-DESTINATION")
    entities_sp, char_labels_sp = decode_slot_predictions(
        spaced, offsets_sp, special_sp, token_labels_sp
    )
    assert [(e["type"], e["start"], e["end"], e["text"]) for e in entities_sp] == [
        ("DESTINATION", 2, 10, "Shanghai"),
        ("DESTINATION", 12, 14, "北京"),
    ]
    assert len(char_labels_sp) == len(spaced)
    assert spaced[entities_sp[0]["start"] : entities_sp[0]["end"]] == "Shanghai"
    assert spaced[entities_sp[1]["start"] : entities_sp[1]["end"]] == "北京"
    assert char_labels_sp[0] == "O" and char_labels_sp[10] == "O"
    assert char_labels_sp[12] == "B-DESTINATION" and char_labels_sp[13] == "I-DESTINATION"


def test_decode_slot_predictions_handles_orphan_i_type_switch_and_o_break(tmp_path):
    tokenizer = _tok(tmp_path)
    utterance = "从上海到北京"
    encoded = tokenizer(
        utterance,
        add_special_tokens=True,
        truncation=False,
        return_offsets_mapping=True,
        return_special_tokens_mask=True,
    )
    offsets = encoded["offset_mapping"]
    special = encoded["special_tokens_mask"]
    labels = [0] * len(offsets)
    # Orphan I-DATE on 上海 still decodes deterministically as an entity.
    labels[2] = _label_id("I-DATE")
    labels[3] = _label_id("I-DATE")
    # Type switch with B starts a new entity.
    labels[4] = _label_id("B-DESTINATION")
    labels[5] = _label_id("B-TRAIN_TYPE")
    labels[6] = _label_id("O")
    entities, char_labels = decode_slot_predictions(utterance, offsets, special, labels)
    assert [(e["type"], e["text"]) for e in entities] == [
        ("DATE", "上海"),
        ("DESTINATION", "到"),
        ("TRAIN_TYPE", "北"),
    ]
    assert char_labels[1] == "B-DATE" and char_labels[2] == "I-DATE"
    assert len(char_labels) == len(utterance)
    assert all(label in BIO_LABELS for label in char_labels)
