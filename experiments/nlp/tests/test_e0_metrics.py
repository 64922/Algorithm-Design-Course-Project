import pytest
from e0.metrics import (
    classify_sample_errors,
    compute_entity_metrics,
    compute_intent_metrics,
    group_memberships,
    latency_stats,
)


def test_intent_metrics_match_hand_computed_values():
    labels = (
        "INFORM_CONSTRAINT",
        "REQUEST_TRAIN",
        "REQUEST_PRICE",
        "REQUEST_DEPARTURE_TIME",
        "REQUEST_ARRIVAL_TIME",
        "REQUEST_DURATION",
        "GREETING",
        "GENERAL",
    )
    gold = [
        [1, 0, 1, 0, 0, 0, 0, 0],
        [0, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1],
        [0, 0, 0, 0, 0, 0, 1, 0],
    ]
    pred = [
        [1, 0, 0, 0, 0, 0, 0, 0],
        [0, 1, 0, 0, 0, 0, 0, 1],
        [0, 0, 1, 0, 0, 0, 0, 1],
        [0, 0, 0, 0, 0, 0, 1, 0],
    ]
    metrics = compute_intent_metrics(gold, pred, label_names=labels)
    assert metrics["sample_count"] == 4
    assert metrics["macro_f1"] == pytest.approx(11 / 24)
    assert metrics["micro_f1"] == pytest.approx(8 / 11)
    assert metrics["exact_match_rate"] == pytest.approx(0.25)
    assert metrics["exact_match_count"] == 1
    per_label = metrics["labels"]
    assert per_label["INFORM_CONSTRAINT"]["f1"] == pytest.approx(1.0)
    assert per_label["REQUEST_PRICE"]["f1"] == pytest.approx(0.0)
    assert per_label["REQUEST_PRICE"]["support"] == 1
    assert per_label["GENERAL"]["f1"] == pytest.approx(2 / 3)
    assert per_label["GENERAL"]["precision"] == pytest.approx(0.5)
    assert per_label["GENERAL"]["recall"] == pytest.approx(1.0)
    assert per_label["GREETING"]["f1"] == pytest.approx(1.0)
    assert per_label["REQUEST_DURATION"]["support"] == 0
    assert per_label["REQUEST_DURATION"]["f1"] == pytest.approx(0.0)


def test_intent_metrics_empty_input_is_defined():
    metrics = compute_intent_metrics([], [])
    assert metrics["sample_count"] == 0
    assert metrics["macro_f1"] == 0.0
    assert metrics["exact_match_rate"] == 0.0


def _entity(entity_type, start, end, text):
    return {"type": entity_type, "start": start, "end": end, "text": text}


def test_entity_strict_metrics_hand_computed_with_boundary_and_type_mismatches():
    gold = [
        [_entity("DEPARTURE", 0, 2, "杭州"), _entity("DESTINATION", 3, 5, "厦门")],
        [_entity("DATE", 0, 3, "下周六"), _entity("SEAT_TYPE", 4, 7, "二等座")],
        [],
        [_entity("DEPARTURE", 0, 2, "北京"), _entity("DESTINATION", 3, 5, "上海")],
        [],
    ]
    pred = [
        [_entity("DEPARTURE", 0, 2, "杭州"), _entity("DESTINATION", 3, 5, "厦门")],
        [_entity("DATE", 0, 2, "下周"), _entity("DESTINATION", 4, 7, "二等座")],
        [],
        [],
        [_entity("TRAIN_TYPE", 0, 2, "高铁")],
    ]
    metrics = compute_entity_metrics(gold, pred)
    assert metrics["sample_count"] == 5
    assert metrics["gold_entity_count"] == 6
    assert metrics["pred_entity_count"] == 5
    assert metrics["tp"] == 2
    assert metrics["fp"] == 3
    assert metrics["fn"] == 4
    assert metrics["micro_precision"] == pytest.approx(0.4)
    assert metrics["micro_recall"] == pytest.approx(1 / 3)
    assert metrics["micro_f1"] == pytest.approx(4 / 11)
    assert metrics["macro_f1"] == pytest.approx(7 / 30)
    by_type = metrics["by_type"]
    assert by_type["DEPARTURE"]["f1"] == pytest.approx(2 / 3)
    assert by_type["DEPARTURE"]["support"] == 2
    assert by_type["DESTINATION"]["f1"] == pytest.approx(0.5)
    assert by_type["DESTINATION"]["fp"] == 1
    assert by_type["DATE"]["f1"] == pytest.approx(0.0)
    assert by_type["DATE"]["fp"] == 1
    assert by_type["DATE"]["fn"] == 1
    assert by_type["TRAIN_TYPE"]["fp"] == 1
    assert by_type["SEAT_TYPE"]["fn"] == 1
    assert metrics["all_o_gold_count"] == 2
    assert metrics["all_o_pred_count"] == 2
    assert metrics["all_o_both_count"] == 1


def test_entity_strict_metrics_all_o_and_empty_samples_are_valid():
    metrics = compute_entity_metrics([[], []], [[], []])
    assert metrics["micro_f1"] == pytest.approx(0.0)
    assert metrics["macro_f1"] == pytest.approx(0.0)
    assert metrics["tp"] == 0
    assert metrics["fp"] == 0
    assert metrics["fn"] == 0
    assert metrics["all_o_both_count"] == 2


def test_error_classification_distinguishes_type_boundary_missing_and_spurious():
    gold = [
        _entity("DEPARTURE", 0, 2, "杭州"),
        _entity("SEAT_TYPE", 4, 7, "二等座"),
    ]
    pred = [
        _entity("DESTINATION", 0, 2, "杭州"),
        _entity("SEAT_TYPE", 4, 6, "二等"),
    ]
    result = classify_sample_errors(
        gold_labels=["INFORM_CONSTRAINT", "REQUEST_PRICE"],
        pred_labels=["INFORM_CONSTRAINT"],
        gold_entities=gold,
        pred_entities=pred,
    )
    assert result["intent_set_error"] is True
    assert result["intent_missing_labels"] == ["REQUEST_PRICE"]
    assert result["intent_extra_labels"] == []
    assert "slot_type_error" in result["categories"]
    assert "slot_boundary_error" in result["categories"]
    assert "slot_missing_entity" not in result["categories"]
    assert "slot_spurious_entity" not in result["categories"]
    kinds = {item["kind"] for item in result["details"]}
    assert {"slot_type_error", "slot_boundary_error"} <= kinds

    only_gold = classify_sample_errors(
        gold_labels=[],
        pred_labels=[],
        gold_entities=[_entity("DATE", 0, 3, "下周六")],
        pred_entities=[],
    )
    assert only_gold["categories"] == ["slot_missing_entity"]

    only_pred = classify_sample_errors(
        gold_labels=[],
        pred_labels=[],
        gold_entities=[],
        pred_entities=[_entity("DATE", 0, 2, "下周")],
    )
    assert only_pred["categories"] == ["slot_spurious_entity"]

    perfect = classify_sample_errors(
        gold_labels=["GENERAL"],
        pred_labels=["GENERAL"],
        gold_entities=[_entity("DATE", 0, 3, "下周六")],
        pred_entities=[_entity("DATE", 0, 3, "下周六")],
    )
    assert perfect["categories"] == []
    assert perfect["details"] == []


def test_group_memberships_are_deterministic_and_documented():
    short_multi_ref = {
        "utterance": "那这趟呢？",
        "user_actions": [
            ["Request", "火车", "票价", ""],
            ["Request", "火车", "车次信息", ""],
            ["Inform", "火车", "出发地", "杭州"],
        ],
    }
    groups = group_memberships(short_multi_ref)
    assert groups == ["short_answer", "multi_attribute", "reference"]

    long_plain = {
        "utterance": "你好，帮我查一下下周六从杭州到厦门的火车票。",
        "user_actions": [["Inform", "火车", "出发地", "杭州"]],
    }
    assert group_memberships(long_plain) == []

    # Non-train actions or duplicate request attrs do not trigger multi_attribute.
    not_multi = {
        "utterance": "请问高铁什么时候开？",
        "user_actions": [
            ["Request", "火车", "票价", ""],
            ["Request", "火车", "票价", ""],
            ["Request", "飞机", "票价", ""],
            ["Inform", "火车", "车型", "高铁"],
        ],
    }
    assert group_memberships(not_multi) == []


def test_latency_stats_hand_computed():
    stats = latency_stats([1.0, 2.0, 3.0, 4.0], warmup_calls=5)
    assert stats["sample_count"] == 4
    assert stats["warmup_calls"] == 5
    assert stats["total_ms"] == pytest.approx(10.0)
    assert stats["mean_ms"] == pytest.approx(2.5)
    assert stats["p50_ms"] == pytest.approx(2.5)
    assert stats["p95_ms"] == pytest.approx(3.85)
    assert stats["min_ms"] == pytest.approx(1.0)
    assert stats["max_ms"] == pytest.approx(4.0)
    empty = latency_stats([], warmup_calls=0)
    assert empty["sample_count"] == 0
    assert empty["mean_ms"] is None
