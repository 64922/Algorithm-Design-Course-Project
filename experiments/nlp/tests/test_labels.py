import pytest
from risawoz.labels import (
    BIO_LABELS,
    CORE_INTENT_LABELS,
    ENTITY_TYPES,
    INTENT_LABEL_VERSION,
    INTENT_LABELS,
    SupervisionError,
    decode_nlu_tokens,
    encode_entities,
    map_intent_actions,
    map_tokens_to_char_spans,
)


def test_intent_label_order_is_frozen():
    assert CORE_INTENT_LABELS == (
        "INFORM_CONSTRAINT",
        "REQUEST_TRAIN",
        "REQUEST_PRICE",
        "REQUEST_DEPARTURE_TIME",
        "REQUEST_ARRIVAL_TIME",
        "REQUEST_DURATION",
    )
    assert INTENT_LABELS == CORE_INTENT_LABELS + ("GREETING", "GENERAL")
    assert INTENT_LABEL_VERSION == "risawoz-train-intent-v1"


def test_bio_labels_have_five_entities_and_eleven_labels():
    assert ENTITY_TYPES == (
        "DEPARTURE",
        "DESTINATION",
        "DATE",
        "TRAIN_TYPE",
        "SEAT_TYPE",
    )
    assert BIO_LABELS == (
        "O",
        "B-DEPARTURE",
        "I-DEPARTURE",
        "B-DESTINATION",
        "I-DESTINATION",
        "B-DATE",
        "I-DATE",
        "B-TRAIN_TYPE",
        "I-TRAIN_TYPE",
        "B-SEAT_TYPE",
        "I-SEAT_TYPE",
    )
    assert len(BIO_LABELS) == 11


def test_maps_core_actions_to_multi_hot_in_fixed_order():
    actions = [
        ["Request", "火车", "票价", ""],
        ["Inform", "火车", "日期", "下 周六 下午"],
        ["Inform", "火车", "出发地", "杭州"],
        ["Request", "火车", "车次信息", ""],
        ["Request", "火车", "到达时间", ""],
        ["Request", "火车", "时长", ""],
        ["Inform", "火车", "目的地", "厦门"],
        ["Inform", "火车", "车型", "高铁"],
        ["Inform", "火车", "坐席", "一等 座"],
        ["Request", "火车", "票价", ""],
    ]
    result = map_intent_actions(actions)
    assert result["labels"] == [
        "INFORM_CONSTRAINT",
        "REQUEST_TRAIN",
        "REQUEST_PRICE",
        "REQUEST_ARRIVAL_TIME",
        "REQUEST_DURATION",
    ]
    assert result["multi_hot"] == [1, 1, 1, 0, 1, 1, 0, 0]
    assert result["intent_loss_mask"] is False
    assert result["unknown_actions"] == []


def test_greeting_and_general_are_kept_and_unknown_is_not_folded_into_general():
    actions = [
        ["Greeting", "火车", "", ""],
        ["General", "火车", "", ""],
        ["Request", "火车", "坐席", ""],
        ["Bye", "火车", "", ""],
        ["Inform", "火车", "出发时间", "下 周三"],
        ["Greeting", "通用", "", ""],
    ]
    result = map_intent_actions(actions)
    assert result["labels"] == ["GREETING", "GENERAL"]
    assert result["unknown_actions"] == [
        "Bye|火车|",
        "Inform|火车|出发时间",
        "Request|火车|坐席",
    ]
    assert result["non_train_actions"] == ["Greeting|通用|"]
    assert result["intent_loss_mask"] is False


def test_no_supported_labels_sets_intent_loss_mask_but_keeps_slot_flags():
    result = map_intent_actions([["Request", "火车", "准点率", ""]])
    assert result["labels"] == []
    assert result["multi_hot"] == [0, 0, 0, 0, 0, 0, 0, 0]
    assert result["intent_loss_mask"] is True
    assert result["unknown_actions"] == ["Request|火车|准点率"]


def test_decode_wordpiece_tokens_and_map_to_original_char_spans():
    original = "好的。这个车次是G1662，从厦门北到南京南的，对不？"
    lower_tokens = list(original.lower())
    g_index = original.lower().index("g1662")
    tokens = lower_tokens[:g_index] + ["g1", "##66", "##2"] + lower_tokens[g_index + 5 :]
    assert decode_nlu_tokens(tokens) == original.lower()
    spans = map_tokens_to_char_spans(tokens, original)
    assert spans is not None
    assert len(spans) == len(tokens)
    assert original[spans[g_index][0] : spans[g_index][1]].lower() == "g1"
    assert original[spans[g_index + 1][0] : spans[g_index + 1][1]] == "66"
    assert original[spans[g_index + 2][0] : spans[g_index + 2][1]] == "2"

    original_ws = "嗯嗯 那一等座的票价呢，我做一下对比。"
    tokens_ws = list("嗯嗯那一等座的票价呢，我做一下对比。")
    assert decode_nlu_tokens(tokens_ws) == original_ws.replace(" ", "")
    spans_ws = map_tokens_to_char_spans(tokens_ws, original_ws)
    assert spans_ws is not None
    start, end = spans_ws[2]
    assert original_ws[start:end] == "那"
    start, end = spans_ws[3]
    assert original_ws[start:end] == "一"


def test_tokens_that_cannot_be_traced_to_original_return_none():
    assert map_tokens_to_char_spans(["你", "好"], "再见") is None
    assert map_tokens_to_char_spans(["你", "[UNK]"], "你好") is None


def test_encode_entities_preserves_original_span_and_date_period():
    original = "你好，我下周六下午从杭州出发去厦门，坐高铁一等座。"
    tokens = list(original)
    tags = ["O"] * len(tokens)
    expected = []
    for sub, attr, entity_type in [
        ("下周六下午", "日期", "DATE"),
        ("杭州", "出发地", "DEPARTURE"),
        ("厦门", "目的地", "DESTINATION"),
        ("高铁", "车型", "TRAIN_TYPE"),
        ("一等座", "坐席", "SEAT_TYPE"),
    ]:
        start = original.index(sub)
        end = start + len(sub)
        expected.append((entity_type, start, end, sub))
        tags[start] = f"B+Inform+火车+{attr}"
        for i in range(start + 1, end):
            tags[i] = f"I+Inform+火车+{attr}"
    result = encode_entities(tokens, tags, original)
    assert result["slot_all_o"] is False
    assert [(e["type"], e["start"], e["end"], e["text"]) for e in result["entities"]] == expected
    assert len(result["char_labels"]) == len(original)
    for entity in result["entities"]:
        assert original[entity["start"] : entity["end"]] == entity["text"]
        assert result["char_labels"][entity["start"]] == "B-" + entity["type"]
        for pos in range(entity["start"] + 1, entity["end"]):
            assert result["char_labels"][pos] == "I-" + entity["type"]
    assert result["char_labels"][0] == "O"


def test_wordpiece_entity_span_maps_back_to_original_case():
    original = "坐G85去上海"
    tokens = ["坐", "g", "##85", "去", "上", "海"]
    tags = [
        "O",
        "B+Inform+火车+车型",
        "I+Inform+火车+车型",
        "O",
        "B+Inform+火车+目的地",
        "I+Inform+火车+目的地",
    ]
    result = encode_entities(tokens, tags, original)
    assert [(e["type"], e["start"], e["end"], e["text"]) for e in result["entities"]] == [
        ("TRAIN_TYPE", 1, 4, "G85"),
        ("DESTINATION", 5, 7, "上海"),
    ]


def test_all_o_slot_sequence_is_allowed_for_request_without_entities():
    original = "这班车票价是多少？"
    tokens = list(original)
    tags = ["O"] * len(tokens)
    result = encode_entities(tokens, tags, original)
    assert result["entities"] == []
    assert result["char_labels"] == ["O"] * len(original)
    assert result["slot_all_o"] is True


@pytest.mark.parametrize(
    "tokens,tags,reason",
    [
        (["你", "好", "吗"], ["O", "I+Inform+火车+日期", "O"], "invalid_bio"),
        (
            ["你", "好", "吗", "？"],
            ["O", "B+Inform+火车+日期", "I+Inform+火车+坐席", "O"],
            "invalid_bio",
        ),
        (
            ["你", "好", "吗"],
            ["O", "X+Inform+火车+日期", "O"],
            "invalid_bio",
        ),
        (["你", "好", "吗"], ["O", "B+Inform+火车+日期"], "invalid_bio"),
        (["你", "好", "吗"], ["O", "B+Inform+火车+出发时间", "O"], "unsupported_entity_tag"),
        (["你", "好", "吗"], ["O", "B+Request+火车+日期", "O"], "unsupported_entity_tag"),
        (["你", "好", "吗"], ["O", "B+Inform+飞机+日期", "O"], "unsupported_entity_tag"),
        (
            ["你", "好", "吗", ""],
            ["O", "O", "O", "B+Inform+火车+日期"],
            "unreadable_boundary",
        ),
    ],
)
def test_illegal_boundaries_raise_supervision_error_not_o(tokens, tags, reason):
    with pytest.raises(SupervisionError) as exc:
        encode_entities(tokens, tags, "你好吗")
    assert exc.value.reason == reason


def test_scripted_tokens_mismatch_is_supervision_error():
    with pytest.raises(SupervisionError) as exc:
        encode_entities(["你", "好"], ["O", "O"], "再见")
    assert exc.value.reason == "text_mismatch"
