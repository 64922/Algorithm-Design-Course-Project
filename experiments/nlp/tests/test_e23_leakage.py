"""Explicit E2/E3 leakage and evaluation-grouping regression tests (offline stub)."""

import copy
from pathlib import Path

from e0.metrics import group_memberships
from e1_helpers import build_tiny_tokenizer
from e2e3.context import build_e2_context
from e2e3.inference import predict_e2_records, predict_e3_records
from e23_helpers import StubIntentSlotModel
from risawoz.labels import INTENT_LABELS

TEXTS = ["从杭州到厦门", "那这趟呢？", "为您推荐G1。", "那票价呢？"]
THRESHOLDS = {label: 0.5 for label in INTENT_LABELS}


def _record(
    *,
    sample_id,
    dialogue_id="dlg_a",
    turn_id,
    utterance,
    history=None,
    user_actions=None,
):
    actions = user_actions or [["Request", "火车", "票价", ""]]
    return {
        "sample_id": sample_id,
        "split": "test",
        "dialogue_id": dialogue_id,
        "turn_id": turn_id,
        "utterance": utterance,
        "history": history or [],
        "user_actions": actions,
        "nlu_actions": [list(item) for item in actions],
        "intent_labels": ["REQUEST_PRICE"],
        "intent_multi_hot": [0, 0, 1, 0, 0, 0, 0, 0],
        "intent_loss_mask": False,
        "entities": [],
        "char_labels": ["O"] * len(utterance),
        "slot_all_o": True,
    }


def _tok(tmp_path: Path):
    return build_tiny_tokenizer(tmp_path / "tok", texts=TEXTS)


def test_grouping_metadata_is_evaluation_only_and_does_not_change_e2_e3_inputs(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(
            sample_id="test:ctx:0",
            turn_id=0,
            utterance="从杭州到厦门",
        ),
        _record(
            sample_id="test:ctx:1",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    e2_base = predict_e2_records(
        records,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    e3_base = predict_e3_records(
        records,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    mutated = copy.deepcopy(records)
    # Change only evaluation grouping metadata (user_actions) and labels; not utterance/history.
    mutated[0]["user_actions"] = [
        ["Request", "火车", "票价", ""],
        ["Request", "火车", "车次信息", ""],
    ]
    mutated[0]["intent_labels"] = ["GENERAL"]
    mutated[0]["intent_multi_hot"] = [0, 0, 0, 0, 0, 0, 0, 1]
    mutated[0]["entities"] = [{"type": "DATE", "start": 0, "end": 1, "text": "从"}]
    mutated[0]["char_labels"] = ["B-DATE"] + ["O"] * (len(mutated[0]["utterance"]) - 1)
    mutated[1]["user_actions"] = [
        ["Request", "火车", "票价", ""],
        ["Request", "火车", "车次信息", ""],
    ]
    e2_mut = predict_e2_records(
        mutated,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    e3_mut = predict_e3_records(
        mutated,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    for base_rows, mut_rows in ((e2_base, e2_mut), (e3_base, e3_mut)):
        for row_a, row_b in zip(base_rows, mut_rows, strict=True):
            for key in (
                "context_source",
                "context_text",
                "context_used",
                "context_trimmed",
                "state_before",
                "state_after",
                "predicted_intent_labels",
                "predicted_entities",
                "predicted_char_labels",
            ):
                assert row_b.get(key) == row_a.get(key), key
    # Grouping is evaluation-only metadata and reflects the fixed rules.
    assert group_memberships(records[0]) == ["short_answer"]
    assert group_memberships(mutated[0]) == ["short_answer", "multi_attribute"]
    assert group_memberships(records[1]) == ["short_answer", "reference"]
    assert group_memberships(mutated[1]) == [
        "short_answer",
        "multi_attribute",
        "reference",
    ]


def test_first_target_turn_without_prior_system_reply_is_current_only_for_e2_and_e3(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    # Non-first dialogue turn, but no previous-turn system reply exists in visible history.
    record = _record(
        sample_id="test:ctx:2",
        turn_id=2,
        utterance="那这趟呢？",
        history=[
            {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
            {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            {"turn_id": 1, "role": "user", "text": "那票价呢？"},
        ],
    )
    context = build_e2_context(record)
    assert context["context_available"] is False
    assert context["context_text"] is None
    e2 = predict_e2_records(
        [record],
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )[0]
    e3 = predict_e3_records(
        [record],
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )[0]
    assert e2["context_source"] == "none_no_prior_system_reply"
    assert e2["used_pair"] is False and e2["context_text"] is None
    assert e3["context_source"] == "none_no_prior_predicted_turn"
    assert e3["used_pair"] is False and e3["context_text"] is None
    assert e3["state_before"]["turn_count"] == 0


def test_e3_replay_ignores_raw_history_while_e2_uses_only_prior_system_reply(tmp_path):
    tokenizer = _tok(tmp_path)
    model = StubIntentSlotModel(tokenizer)
    records = [
        _record(sample_id="test:ctx:0", turn_id=0, utterance="从杭州到厦门"),
        _record(
            sample_id="test:ctx:1",
            turn_id=1,
            utterance="那这趟呢？",
            history=[
                {"turn_id": 0, "role": "user", "text": "从杭州到厦门"},
                {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
            ],
        ),
    ]
    e3_base = predict_e3_records(
        records,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    e2_base = predict_e2_records(
        records,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    mutated = copy.deepcopy(records)
    mutated[1]["history"][-1]["text"] = "PRIOR_REPLY_CHANGED"
    mutated[1]["history"].append(
        {"turn_id": 1, "role": "system", "text": "FUTURE_REPLY_MUST_NOT_LEAK"}
    )
    e3_mut = predict_e3_records(
        mutated,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    e2_mut = predict_e2_records(
        mutated,
        model=model,
        tokenizer=tokenizer,
        thresholds=THRESHOLDS,
        max_length=128,
        device="cpu",
    )
    # E3 summaries come from prior predictions, never raw record history.
    assert [row["context_text"] for row in e3_mut] == [
        row["context_text"] for row in e3_base
    ]
    # E2 uses the prior-turn system reply (visible history), but never the future one.
    assert e2_mut[1]["context_text"] == "PRIOR_REPLY_CHANGED"
    assert e2_base[1]["context_text"] == "为您推荐G1。"
    assert "FUTURE_REPLY_MUST_NOT_LEAK" not in str(e2_mut[1]["context_text"])
