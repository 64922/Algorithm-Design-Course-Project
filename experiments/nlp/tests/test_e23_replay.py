"""Reproducible E2/E3 replay tests: reference, short answer, cropping, cross-dialogue isolation."""

import copy
import json
from pathlib import Path

import pytest
from e1.encoding import OverlongUtteranceError
from e1_helpers import build_tiny_tokenizer
from e2e3.inference import predict_e2_records, predict_e3_records
from e23_helpers import StubIntentSlotModel
from risawoz.labels import INTENT_LABELS

BASE_TEXTS = [
    "从杭州到厦门",
    "那这趟呢？",
    "从上海到北京",
    "那票价呢？",
    "为您推荐G1。",
    "为您推荐G2。",
    "你好，我下周六从杭州去厦门",
    "下周六出发",
    "上海到北京的票价",
]
THRESHOLDS = {label: 0.5 for label in INTENT_LABELS}


def _tok(tmp_path: Path):
    return build_tiny_tokenizer(tmp_path / "tok", texts=BASE_TEXTS)


def _record(
    *,
    sample_id,
    dialogue_id,
    turn_id,
    utterance,
    history=None,
    entities=None,
    intent_labels=None,
    split="dev",
):
    labels = list(intent_labels or ["REQUEST_PRICE"])
    multi_hot = [1 if label in labels else 0 for label in INTENT_LABELS]
    return {
        "sample_id": sample_id,
        "split": split,
        "dialogue_id": dialogue_id,
        "turn_id": turn_id,
        "utterance": utterance,
        "history": history or [],
        "history_ref": {
            "split": split,
            "dialogue_id": dialogue_id,
            "before_turn_id": turn_id,
            "message_count": len(history or []),
        },
        "user_actions": [["Request", "火车", "票价", ""]],
        "nlu_actions": [["Request", "火车", "票价", ""]],
        "intent_labels": labels,
        "intent_multi_hot": multi_hot,
        "intent_loss_mask": not labels,
        "entities": entities or [],
        "char_labels": ["O"] * len(utterance),
        "slot_all_o": not entities,
    }


def _predict(model, records, **kwargs):
    return predict_e3_records(
        records,
        model=model,
        tokenizer=model.tokenizer,
        thresholds=THRESHOLDS,
        max_length=kwargs.pop("max_length", 128),
        device="cpu",
        **kwargs,
    )


def test_e3_replay_reference_and_short_answer_use_predicted_entities_not_gold(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="dev:dlg_a:0",
            dialogue_id="dlg_a",
            turn_id=0,
            utterance="从杭州到厦门",
            entities=[{"type": "DATE", "start": 0, "end": 2, "text": "从杭"}],
        ),
        _record(
            sample_id="dev:dlg_a:1",
            dialogue_id="dlg_a",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    predictions = _predict(model, records)
    assert [row["utterance"] for row in predictions] == ["从杭州到厦门", "那这趟呢？"]
    first, second = predictions
    assert first["context_source"] == "none_no_prior_predicted_turn"
    assert first["context_text"] is None
    assert first["context_used"] is None
    assert first["context_trimmed"] is False
    assert first["used_pair"] is False
    assert first["state_before"]["turn_count"] == 0
    assert [(e["type"], e["text"]) for e in first["predicted_entities"]] == [
        ("DEPARTURE", "杭州"),
        ("DESTINATION", "厦门"),
    ]
    assert first["state_after"]["known_conditions"]["DEPARTURE"] == "杭州"
    assert first["state_after"]["known_conditions"]["DESTINATION"] == "厦门"

    assert second["context_source"] == "predicted_history_summary"
    assert second["used_pair"] is True
    assert second["context_trimmed"] is False
    summary = second["context_text"]
    assert summary is not None
    assert "已知条件：出发地=杭州；目的地=厦门；日期=未提及；" in summary
    assert "最近预测实体：出发地=杭州、目的地=厦门。" in summary
    assert "待补充：日期、车型、坐席。" in summary
    assert "已回放轮数：1。" in summary
    # Gold labels from turn0 must not enter the predicted-history summary.
    assert "从杭" not in summary
    assert "DATE" not in summary
    assert second["state_before"]["known_conditions"]["DATE"] is None
    assert second["state_before"]["turn_count"] == 1
    assert second["state_after"]["turn_count"] == 2
    # Short-answer current utterance stays intact and offsets remain relative to it.
    assert second["utterance"] == "那这趟呢？"
    assert len(second["predicted_char_labels"]) == len(second["utterance"])
    assert second["input_token_count"] <= 128


def test_e3_replay_context_cropping_is_deterministic_and_keeps_utterance_intact(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="dev:dlg_a:0",
            dialogue_id="dlg_a",
            turn_id=0,
            utterance="从杭州到厦门",
        ),
        _record(
            sample_id="dev:dlg_a:1",
            dialogue_id="dlg_a",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    predictions = _predict(model, records, max_length=40)
    second = predictions[1]
    assert second["context_trimmed"] is True
    assert second["used_pair"] is True
    summary = second["context_text"]
    assert summary is not None and summary.startswith("已知条件：出发地=杭州")
    assert second["context_used"] is not None
    assert summary.startswith(second["context_used"])
    assert len(second["context_used"]) < len(summary)
    info = second["context_info"]
    assert info["kept_context_token_count"] <= info["max_context_tokens"]
    assert info["original_context_token_count"] > info["kept_context_token_count"]
    assert info["max_context_tokens"] == 40 - (5 + 2) - 1
    assert second["input_token_count"] <= 40
    # The utterance is never truncated: its chars still decode exactly.
    assert second["utterance"] == "那这趟呢？"
    assert len(second["predicted_char_labels"]) == len(second["utterance"])
    # Deterministic: re-running yields identical context trace.
    again = _predict(model, records, max_length=40)
    for key in (
        "context_text",
        "context_used",
        "context_trimmed",
        "context_info",
        "state_before",
        "state_after",
        "predicted_intent_labels",
        "predicted_entities",
    ):
        assert again[1][key] == second[key], key


def test_e3_replay_resets_state_per_dialogue_and_orders_turns_by_turn_id(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="dev:dlg_b:1",
            dialogue_id="dlg_b",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从上海到北京"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G2。"},
            ],
        ),
        _record(
            sample_id="dev:dlg_a:1",
            dialogue_id="dlg_a",
            turn_id=1,
            utterance="那票价呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
        _record(
            sample_id="dev:dlg_b:0",
            dialogue_id="dlg_b",
            turn_id=0,
            utterance="从上海到北京",
        ),
        _record(
            sample_id="dev:dlg_a:0",
            dialogue_id="dlg_a",
            turn_id=0,
            utterance="从杭州到厦门",
        ),
    ]
    predictions = _predict(model, records)
    # Results stay aligned with input record order.
    assert [row["utterance"] for row in predictions] == [
        "那这趟呢？",
        "那票价呢？",
        "从上海到北京",
        "从杭州到厦门",
    ]
    aligned = dict(zip([r["sample_id"] for r in records], predictions, strict=True))
    assert "出发地=上海" in aligned["dev:dlg_b:1"]["context_text"]
    assert "目的地=北京" in aligned["dev:dlg_b:1"]["context_text"]
    assert "杭州" not in aligned["dev:dlg_b:1"]["context_text"]
    assert "厦门" not in aligned["dev:dlg_b:1"]["context_text"]
    assert "上海" not in aligned["dev:dlg_a:1"]["context_text"]
    assert "杭州" in aligned["dev:dlg_a:1"]["context_text"]
    assert "厦门" in aligned["dev:dlg_a:1"]["context_text"]
    assert aligned["dev:dlg_b:0"]["context_text"] is None
    assert aligned["dev:dlg_a:0"]["context_text"] is None
    assert aligned["dev:dlg_b:0"]["state_before"]["turn_count"] == 0
    assert aligned["dev:dlg_b:1"]["state_before"]["turn_count"] == 1
    assert aligned["dev:dlg_a:1"]["state_before"]["known_conditions"] == {
        "DEPARTURE": "杭州",
        "DESTINATION": "厦门",
        "DATE": None,
        "TRAIN_TYPE": None,
        "SEAT_TYPE": None,
    }
    assert aligned["dev:dlg_b:1"]["state_before"]["known_conditions"] == {
        "DEPARTURE": "上海",
        "DESTINATION": "北京",
        "DATE": None,
        "TRAIN_TYPE": None,
        "SEAT_TYPE": None,
    }


def test_e3_replay_is_invariant_to_gold_labels_future_messages_and_state(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="dev:dlg_a:0",
            dialogue_id="dlg_a",
            turn_id=0,
            utterance="从杭州到厦门",
        ),
        _record(
            sample_id="dev:dlg_a:1",
            dialogue_id="dlg_a",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    base = _predict(model, records)
    mutated = copy.deepcopy(records)
    for record in mutated:
        record["entities"] = [
            {"type": "DATE", "start": 0, "end": 1, "text": "GOLD_MUST_NOT_LEAK"}
        ]
        record["intent_labels"] = ["GENERAL"]
        record["intent_multi_hot"] = [0, 0, 0, 0, 0, 0, 0, 1]
        record["belief_state"] = {"secret": "CURRENT_STATE_MUST_NOT_LEAK"}
        record["goal"] = "GOAL_MUST_NOT_LEAK"
    mutated[1]["history"][-1]["text"] = "FUTURE_REPLY_MUST_NOT_LEAK"
    # Future turn added to visible history with turn_id >= current must also be ignored.
    mutated[1]["history"].append(
        {"turn_id": 1, "role": "system", "text": "CURRENT_OR_FUTURE_REPLY_MUST_NOT_LEAK"}
    )
    changed = _predict(model, mutated)
    for row_a, row_b in zip(base, changed, strict=True):
        for key in (
            "context_source",
            "context_text",
            "context_used",
            "context_trimmed",
            "context_info",
            "state_before",
            "state_after",
            "predicted_intent_labels",
            "predicted_entities",
            "predicted_char_labels",
        ):
            assert row_b[key] == row_a[key], key
    serialized = json.dumps(changed, ensure_ascii=False)
    for sentinel in (
        "GOLD_MUST_NOT_LEAK",
        "CURRENT_STATE_MUST_NOT_LEAK",
        "GOAL_MUST_NOT_LEAK",
        "FUTURE_REPLY_MUST_NOT_LEAK",
        "CURRENT_OR_FUTURE_REPLY_MUST_NOT_LEAK",
    ):
        assert sentinel not in serialize_contexts(changed), sentinel
    assert "GOLD_MUST_NOT_LEAK" not in serialized


def serialize_contexts(predictions):
    return json.dumps(
        [
            {
                "context_source": row["context_source"],
                "context_text": row["context_text"],
                "context_used": row["context_used"],
                "state_before": row["state_before"],
                "state_after": row["state_after"],
            }
            for row in predictions
        ],
        ensure_ascii=False,
    )


def test_e2_predictions_pair_previous_system_reply_and_first_turn_only_current(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="dev:dlg_a:0",
            dialogue_id="dlg_a",
            turn_id=0,
            utterance="从杭州到厦门",
        ),
        _record(
            sample_id="dev:dlg_a:1",
            dialogue_id="dlg_a",
            turn_id=1,
            utterance="那票价呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    predictions = predict_e2_records(
        records,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    first, second = predictions
    assert first["context_source"] == "none_no_prior_system_reply"
    assert first["context_text"] is None
    assert first["context_used"] is None
    assert first["used_pair"] is False
    assert first["context_trimmed"] is False
    assert second["context_source"] == "previous_system_reply"
    assert second["context_text"] == "为您推荐G1。"
    assert second["context_used"] == "为您推荐G1。"
    assert second["used_pair"] is True
    assert second["context_trimmed"] is False
    assert second["utterance"] == "那票价呢？"
    assert len(second["predicted_char_labels"]) == len(second["utterance"])
    assert len(second["utterance"]) < second["input_token_count"] <= 128


def test_e2_predictions_crop_context_without_truncating_utterance_and_reject_overlong(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    record = _record(
        sample_id="dev:dlg_a:1",
        dialogue_id="dlg_a",
        turn_id=1,
        utterance="那这趟呢？",
        history=[
            {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
            {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
        ],
    )
    prepared = predict_e2_records(
        [record],
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=11,
        device="cpu",
    )[0]
    assert prepared["context_trimmed"] is True
    assert prepared["used_pair"] is True
    assert prepared["context_text"] == "为您推荐G1。"
    assert prepared["context_text"].startswith(prepared["context_used"])
    assert len(prepared["context_used"]) < len(prepared["context_text"])
    assert prepared["input_token_count"] <= 11
    assert len(prepared["predicted_char_labels"]) == len("那这趟呢？")

    # Exactly utterance-only length: context is dropped, not current sentence.
    from e1.encoding import tokenize_text

    utt_length = tokenize_text("那这趟呢？", tokenizer, 64).token_length
    single = predict_e2_records(
        [record],
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=utt_length,
        device="cpu",
    )[0]
    assert single["context_trimmed"] is True
    assert single["used_pair"] is False
    assert single["context_used"] is None
    assert single["input_token_count"] == utt_length

    with pytest.raises(OverlongUtteranceError):
        predict_e2_records(
            [record],
            model=model,
            tokenizer=tokenizer,
            thresholds=THRESHOLDS,
            max_length=utt_length - 1,
            device="cpu",
        )
