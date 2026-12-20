import json

import pytest
from e0.config import LEXICON_VERSION
from e0.lexicon import (
    SlotExtractor,
    build_slot_lexicon,
    char_labels_to_entities,
    entities_to_char_labels,
)
from risawoz.labels import BIO_LABELS


def _record(entities):
    return {
        "utterance": "合成训练句",
        "entities": entities,
        "char_labels": ["O"] * 5,
    }


def _entity(entity_type, start, end, text):
    return {"type": entity_type, "start": start, "end": end, "text": text}


def test_build_slot_lexicon_is_deterministic_versioned_and_train_only():
    train_records = [
        _record(
            [
                _entity("DEPARTURE", 0, 2, "临安"),
                _entity("TRAIN_TYPE", 2, 4, "磁浮"),
                _entity("DATE", 0, 3, "下周六"),
            ]
        )
    ]
    lexicon_a = build_slot_lexicon(train_records)
    lexicon_b = build_slot_lexicon(train_records)
    assert lexicon_a["version"] == LEXICON_VERSION
    assert lexicon_a["hash"] == lexicon_b["hash"]
    assert json.dumps(lexicon_a, ensure_ascii=False, sort_keys=True) == json.dumps(
        lexicon_b, ensure_ascii=False, sort_keys=True
    )
    assert "临安" in lexicon_a["train_observed"]["city"]
    assert "磁浮" in lexicon_a["train_observed"]["train_type"]
    assert "下周六" in lexicon_a["train_observed"]["date"]
    assert "杭州" in lexicon_a["base"]["city"]
    assert "二等座" in lexicon_a["base"]["seat_type"]
    assert "高铁" in lexicon_a["base"]["train_type"]
    assert lexicon_a["date_regex"]

    extractor = SlotExtractor(lexicon_a)
    entities = extractor.extract("我从临安坐磁浮走")
    assert [(e["type"], e["text"]) for e in entities] == [
        ("DEPARTURE", "临安"),
        ("TRAIN_TYPE", "磁浮"),
    ]


def test_extract_entities_with_original_half_open_spans():
    lexicon = build_slot_lexicon([])
    extractor = SlotExtractor(lexicon)
    utterance = "你好，我下周六下午从杭州坐高铁去厦门，要二等座"
    entities = extractor.extract(utterance)
    expected = [
        ("DATE", "下周六下午"),
        ("DEPARTURE", "杭州"),
        ("TRAIN_TYPE", "高铁"),
        ("DESTINATION", "厦门"),
        ("SEAT_TYPE", "二等座"),
    ]
    assert [(e["type"], e["text"]) for e in entities] == expected
    for entity in entities:
        start, end = entity["start"], entity["end"]
        assert utterance[start:end] == entity["text"]
        assert 0 <= start < end <= len(utterance)
    assert entities == sorted(entities, key=lambda item: (item["start"], item["end"]))


def test_city_roles_follow_local_cues_and_longest_match():
    extractor = SlotExtractor(build_slot_lexicon([]))
    utterance = "我计划去广州旅游，请帮我查一下下周五上午从深圳出发的动车。"
    entities = extractor.extract(utterance)
    by_text = {(e["type"], e["text"]) for e in entities}
    assert ("DESTINATION", "广州") in by_text
    assert ("DEPARTURE", "深圳") in by_text
    assert ("DATE", "下周五上午") in by_text
    assert ("TRAIN_TYPE", "动车") in by_text

    nested = extractor.extract("从上海虹桥到南京南的高铁")
    assert [(e["type"], e["text"]) for e in nested] == [
        ("DEPARTURE", "上海虹桥"),
        ("DESTINATION", "南京南"),
        ("TRAIN_TYPE", "高铁"),
    ]

    route = extractor.extract("杭州到厦门票价是多少？")
    assert [(e["type"], e["text"]) for e in route] == [
        ("DEPARTURE", "杭州"),
        ("DESTINATION", "厦门"),
    ]
    assert [(e["type"], e["text"]) for e in extractor.extract("从北京出发")] == [
        ("DEPARTURE", "北京")
    ]
    assert [(e["type"], e["text"]) for e in extractor.extract("到上海")] == [
        ("DESTINATION", "上海")
    ]


def test_all_o_is_valid_for_no_entity_and_unknown_terms_are_not_fabricated():
    extractor = SlotExtractor(build_slot_lexicon([]))
    for utterance in (
        "票价是多少？",
        "帮我查一下",
        "我想去火星坐磁悬浮",
        "我下周有空",
    ):
        assert extractor.extract(utterance) == []
        labels = entities_to_char_labels(utterance, [])
        assert labels == ["O"] * len(utterance)
        assert char_labels_to_entities(utterance, labels) == []


def test_multiple_occurrences_of_same_entity_type_are_extracted():
    extractor = SlotExtractor(build_slot_lexicon([]))
    utterance = "下周一上午或者下周三下午，坐动车一等卧"
    entities = extractor.extract(utterance)
    assert [(e["type"], e["text"]) for e in entities] == [
        ("DATE", "下周一上午"),
        ("DATE", "下周三下午"),
        ("TRAIN_TYPE", "动车"),
        ("SEAT_TYPE", "一等卧"),
    ]


def test_bio_encode_decode_roundtrip_uses_frozen_labels_and_half_open_spans():
    utterance = "杭州到厦门"
    entities = [
        _entity("DEPARTURE", 0, 2, "杭州"),
        _entity("DESTINATION", 3, 5, "厦门"),
    ]
    labels = entities_to_char_labels(utterance, entities)
    assert labels == ["B-DEPARTURE", "I-DEPARTURE", "O", "B-DESTINATION", "I-DESTINATION"]
    assert all(label in BIO_LABELS for label in labels)
    assert char_labels_to_entities(utterance, labels) == entities

    adjacent = "杭州上海"
    adjacent_entities = [
        _entity("DEPARTURE", 0, 2, "杭州"),
        _entity("DESTINATION", 2, 4, "上海"),
    ]
    adjacent_labels = entities_to_char_labels(adjacent, adjacent_entities)
    assert adjacent_labels == [
        "B-DEPARTURE",
        "I-DEPARTURE",
        "B-DESTINATION",
        "I-DESTINATION",
    ]
    assert char_labels_to_entities(adjacent, adjacent_labels) == adjacent_entities


def test_bio_encode_decode_rejects_invalid_spans_or_bio_sequences():
    utterance = "杭州厦门"
    with pytest.raises(ValueError):
        entities_to_char_labels(utterance, [_entity("DEPARTURE", 0, 99, "越界")])
    with pytest.raises(ValueError):
        entities_to_char_labels(
            utterance,
            [
                _entity("DEPARTURE", 0, 3, "杭州厦"),
                _entity("DESTINATION", 2, 4, "厦门"),
            ],
        )
    with pytest.raises(ValueError):
        entities_to_char_labels(utterance, [_entity("UNKNOWN_TYPE", 0, 2, "杭州")])
    with pytest.raises(ValueError):
        entities_to_char_labels(utterance, [_entity("DEPARTURE", 0, 2, "错误")])
    with pytest.raises(ValueError):
        char_labels_to_entities(utterance, ["O", "I-DEPARTURE", "O", "O"])
    with pytest.raises(ValueError):
        char_labels_to_entities(
            utterance, ["B-DEPARTURE", "I-DESTINATION", "O", "O"]
        )
    with pytest.raises(ValueError):
        char_labels_to_entities(utterance, ["O", "O"])
