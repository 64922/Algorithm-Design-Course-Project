"""E2/E3 context construction, E3 state summary, order and leakage tests."""

import copy
import json

from e2e3.context import (
    STATE_FIELDS,
    build_e2_context,
    build_e3_training_contexts,
    initial_e3_state,
    render_e3_summary,
    update_e3_state,
)
from risawoz.labels import ENTITY_TYPES


def _record(
    *,
    sample_id="dev:dlg_a:1",
    dialogue_id="dlg_a",
    turn_id=1,
    utterance="那票价呢？",
    history=None,
):
    return {
        "sample_id": sample_id,
        "split": "dev",
        "dialogue_id": dialogue_id,
        "turn_id": turn_id,
        "utterance": utterance,
        "history": history or [],
        "history_ref": {
            "split": "dev",
            "dialogue_id": dialogue_id,
            "before_turn_id": turn_id,
            "message_count": len(history or []),
        },
        "user_actions": [["Request", "火车", "票价", ""]],
        "nlu_actions": [["Request", "火车", "票价", ""]],
        "intent_labels": ["REQUEST_PRICE"],
        "intent_multi_hot": [0, 0, 1, 0, 0, 0, 0, 0],
        "intent_loss_mask": False,
        "entities": [],
        "char_labels": ["O"] * len(utterance),
        "slot_all_o": True,
        "belief_state": {"secret": "CURRENT_STATE_MUST_NOT_LEAK"},
        "goal": "GOAL_MUST_NOT_LEAK",
    }


def _history_turn0(user_text="你好，我下周六从杭州去厦门", sys_text="为您推荐G1。"):
    return [
        {"turn_id": 0, "role": "user", "text": user_text},
        {"turn_id": 0, "role": "system", "text": sys_text},
    ]


def test_state_fields_are_fixed_entity_order():
    assert STATE_FIELDS == ENTITY_TYPES
    assert STATE_FIELDS == ("DEPARTURE", "DESTINATION", "DATE", "TRAIN_TYPE", "SEAT_TYPE")


def test_e2_context_uses_only_previous_system_reply_from_prior_visible_history():
    history = [
        {"turn_id": 0, "role": "user", "text": "你好，我下周六从杭州去厦门"},
        {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
        {"turn_id": 1, "role": "user", "text": "那票价呢？"},
        {"turn_id": 1, "role": "system", "text": "上一轮系统回复?"},
        {"turn_id": 2, "role": "system", "text": "FUTURE_REPLY_MUST_NOT_LEAK"},
    ]
    record = _record(turn_id=2, history=history)
    context = build_e2_context(record)
    assert context["context_source"] == "previous_system_reply"
    assert context["context_available"] is True
    assert context["context_text"] == "上一轮系统回复?"
    assert context["previous_system_turn_id"] == 1
    assert "FUTURE_REPLY_MUST_NOT_LEAK" not in json.dumps(context, ensure_ascii=False)


def test_e2_first_turn_has_no_context_and_only_current_utterance():
    record = _record(turn_id=0, history=[])
    context = build_e2_context(record)
    assert context["context_available"] is False
    assert context["context_text"] is None
    assert context["context_source"] == "none_no_prior_system_reply"
    assert context["previous_system_turn_id"] is None


def test_e2_context_ignores_current_state_goal_labels_actions_and_current_system_reply():
    base = _record(turn_id=1, history=_history_turn0())
    base_context = build_e2_context(base)
    mutated = copy.deepcopy(base)
    mutated["intent_labels"] = ["GENERAL"]
    mutated["intent_multi_hot"] = [0, 0, 0, 0, 0, 0, 0, 1]
    mutated["entities"] = [{"type": "DATE", "start": 0, "end": 2, "text": "那票"}]
    mutated["char_labels"] = ["B-DATE", "I-DATE"] + ["O"] * (len(mutated["utterance"]) - 2)
    mutated["user_actions"] = [["Inform", "火车", "目的地", "CURRENT_LABEL_MUST_NOT_LEAK"]]
    mutated["belief_state"] = {"secret": "CURRENT_STATE_CHANGED"}
    mutated["goal"] = "CHANGED_GOAL"
    mutated["system_reply"] = "CURRENT_SYSTEM_REPLY_MUST_NOT_LEAK"
    assert build_e2_context(mutated) == base_context


def test_e2_mutating_future_messages_does_not_change_earlier_turn_context():
    record_turn0 = _record(
        sample_id="dev:dlg_a:0",
        turn_id=0,
        utterance="你好，我下周六从杭州去厦门",
        history=[],
    )
    record_turn1 = _record(
        sample_id="dev:dlg_a:1",
        turn_id=1,
        history=_history_turn0(sys_text="为您推荐G1。"),
    )
    base_inputs = [
        (record_turn0["utterance"], build_e2_context(record_turn0)),
        (record_turn1["utterance"], build_e2_context(record_turn1)),
    ]
    future = copy.deepcopy(record_turn1)
    future["utterance"] = "FUTURE_UTTERANCE_MUST_NOT_LEAK"
    future["history"][-1]["text"] = "FUTURE_SYSTEM_MUST_NOT_LEAK"
    future["entities"] = [{"type": "DATE", "start": 0, "end": 1, "text": "未"}]
    mutated_inputs = [
        (record_turn0["utterance"], build_e2_context(record_turn0)),
        (record_turn1["utterance"], build_e2_context(record_turn1)),
    ]
    assert mutated_inputs == base_inputs
    serialized = json.dumps(mutated_inputs, ensure_ascii=False)
    assert "FUTURE_UTTERANCE_MUST_NOT_LEAK" not in serialized
    assert "FUTURE_SYSTEM_MUST_NOT_LEAK" not in serialized


def test_e3_initial_state_summary_has_fixed_fields_and_no_history():
    state = initial_e3_state()
    assert state["turn_count"] == 0
    assert state["known_conditions"] == {field: None for field in STATE_FIELDS}
    assert state["pending_fields"] == list(STATE_FIELDS)
    assert state["last_predicted_entities"] == []
    summary = render_e3_summary(state)
    assert summary == (
        "已知条件：出发地=未提及；目的地=未提及；日期=未提及；车型=未提及；坐席=未提及。"
        "最近预测实体：无。待补充：出发地、目的地、日期、车型、坐席。已回放轮数：0。"
    )


def test_e3_state_update_uses_predicted_entities_in_order_and_keeps_pending_fields():
    state0 = initial_e3_state()
    state1 = update_e3_state(
        state0,
        [
            {"type": "DESTINATION", "start": 5, "end": 7, "text": "厦门"},
            {"type": "DEPARTURE", "start": 2, "end": 4, "text": "杭州"},
        ],
    )
    assert state0["turn_count"] == 0  # update is pure
    assert state1["turn_count"] == 1
    assert state1["known_conditions"] == {
        "DEPARTURE": "杭州",
        "DESTINATION": "厦门",
        "DATE": None,
        "TRAIN_TYPE": None,
        "SEAT_TYPE": None,
    }
    assert state1["last_predicted_entities"] == [
        {"type": "DESTINATION", "text": "厦门"},
        {"type": "DEPARTURE", "text": "杭州"},
    ]
    assert state1["pending_fields"] == ["DATE", "TRAIN_TYPE", "SEAT_TYPE"]
    summary1 = render_e3_summary(state1)
    assert summary1.startswith("已知条件：出发地=杭州；目的地=厦门；日期=未提及；")
    assert "最近预测实体：目的地=厦门、出发地=杭州。" in summary1
    assert "待补充：日期、车型、坐席。" in summary1
    assert summary1.endswith("已回放轮数：1。")

    # Second prediction overwrites the same field and adds a new condition.
    state2 = update_e3_state(
        state1,
        [
            {"type": "DATE", "start": 0, "end": 3, "text": "下周六"},
            {"type": "DESTINATION", "start": 4, "end": 6, "text": "北京"},
        ],
    )
    assert state2["turn_count"] == 2
    assert state2["known_conditions"]["DEPARTURE"] == "杭州"
    assert state2["known_conditions"]["DESTINATION"] == "北京"
    assert state2["known_conditions"]["DATE"] == "下周六"
    assert state2["pending_fields"] == ["TRAIN_TYPE", "SEAT_TYPE"]
    assert "目的地=北京" in render_e3_summary(state2)
    assert "目的地=厦门" not in render_e3_summary(state2)


def test_e3_state_update_with_no_entities_keeps_conditions_and_advances_turn_count():
    state1 = update_e3_state(
        initial_e3_state(), [{"type": "DEPARTURE", "start": 0, "end": 2, "text": "上海"}]
    )
    state2 = update_e3_state(state1, [])
    assert state2["turn_count"] == 2
    assert state2["known_conditions"]["DEPARTURE"] == "上海"
    assert state2["last_predicted_entities"] == []
    summary = render_e3_summary(state2)
    assert "最近预测实体：无。" in summary
    assert summary.endswith("已回放轮数：2。")


def test_e3_summary_rejects_missing_state_fields():
    state = initial_e3_state()
    del state["known_conditions"]["DATE"]
    try:
        render_e3_summary(state)
    except ValueError as exc:
        assert "DATE" in str(exc)
    else:  # pragma: no cover - explicit failure message
        raise AssertionError("render_e3_summary must reject incomplete fixed fields")


def _dialogue_records():
    # Deliberately stored out of dialogue order to verify ordering by turn_id.
    return [
        {
            "sample_id": "train:dlg_a:2",
            "split": "train",
            "dialogue_id": "dlg_a",
            "turn_id": 2,
            "utterance": "那这趟呢？",
            "entities": [],
            "intent_labels": ["GENERAL"],
        },
        {
            "sample_id": "train:dlg_a:0",
            "split": "train",
            "dialogue_id": "dlg_a",
            "turn_id": 0,
            "utterance": "从杭州到厦门",
            "entities": [
                {"type": "DEPARTURE", "start": 1, "end": 3, "text": "杭州"},
                {"type": "DESTINATION", "start": 4, "end": 6, "text": "厦门"},
            ],
            "intent_labels": ["INFORM_CONSTRAINT"],
        },
        {
            "sample_id": "train:dlg_a:1",
            "split": "train",
            "dialogue_id": "dlg_a",
            "turn_id": 1,
            "utterance": "下周六出发",
            "entities": [{"type": "DATE", "start": 0, "end": 3, "text": "下周六"}],
            "intent_labels": ["INFORM_CONSTRAINT"],
        },
        {
            "sample_id": "train:dlg_b:0",
            "split": "train",
            "dialogue_id": "dlg_b",
            "turn_id": 0,
            "utterance": "上海到北京",
            "entities": [
                {"type": "DEPARTURE", "start": 0, "end": 2, "text": "上海"},
                {"type": "DESTINATION", "start": 3, "end": 5, "text": "北京"},
            ],
            "intent_labels": ["INFORM_CONSTRAINT"],
        },
    ]


def test_e3_training_summaries_are_ordered_per_dialogue_and_reset_across_dialogues():
    result = build_e3_training_contexts(_dialogue_records())
    summaries = result["summaries"]
    assert summaries["train:dlg_a:0"] is None  # first turn of dialogue: current only
    assert summaries["train:dlg_b:0"] is None  # new dialogue resets state
    summary_a1 = summaries["train:dlg_a:1"]
    assert summary_a1 is not None
    assert "出发地=杭州" in summary_a1 and "目的地=厦门" in summary_a1
    assert "已回放轮数：1。" in summary_a1
    summary_a2 = summaries["train:dlg_a:2"]
    assert summary_a2 is not None
    assert "日期=下周六" in summary_a2
    assert "已回放轮数：2。" in summary_a2
    assert "上海" not in summary_a2 and "北京" not in summary_a2

    provenance = {row["sample_id"]: row for row in result["provenance"]}
    assert provenance["train:dlg_a:0"]["source_turn_sample_ids"] == []
    assert provenance["train:dlg_a:1"]["source_turn_sample_ids"] == ["train:dlg_a:0"]
    assert provenance["train:dlg_a:2"]["source_turn_sample_ids"] == [
        "train:dlg_a:0",
        "train:dlg_a:1",
    ]
    assert provenance["train:dlg_b:0"]["source_turn_sample_ids"] == []
    assert provenance["train:dlg_a:1"]["context_source"] == (
        "training_teacher_forcing_gold_prior_target_turns"
    )
    assert provenance["train:dlg_a:1"]["summary_builder_version"] == "e3-state-summary-v1"
    assert provenance["train:dlg_a:1"]["summary"] == summary_a1
    assert provenance["train:dlg_a:1"]["state_before"]["known_conditions"]["DEPARTURE"] == "杭州"


def test_e3_training_summary_does_not_read_current_turn_labels_and_future_changes_do_not_alter_it():
    records = _dialogue_records()
    base = build_e3_training_contexts(records)
    mutated = copy.deepcopy(records)
    for record in mutated:
        if record["sample_id"] == "train:dlg_a:1":
            # Current gold answer changed: current summary must stay identical.
            record["entities"] = [
                {"type": "DESTINATION", "start": 0, "end": 2, "text": "广州"}
            ]
            record["intent_labels"] = ["REQUEST_PRICE"]
        if record["sample_id"] == "train:dlg_a:2":
            record["utterance"] = "FUTURE_UTTERANCE_MUST_NOT_LEAK"
            record["entities"] = [{"type": "DATE", "start": 0, "end": 1, "text": "未"}]
    changed = build_e3_training_contexts(mutated)
    assert changed["summaries"]["train:dlg_a:1"] == base["summaries"]["train:dlg_a:1"]
    assert changed["summaries"]["train:dlg_a:2"] != base["summaries"]["train:dlg_a:2"]
    # The later turn sees the changed prior gold (teacher forcing), never its own/future.
    assert "目的地=广州" in changed["summaries"]["train:dlg_a:2"]
    assert "FUTURE_UTTERANCE_MUST_NOT_LEAK" not in json.dumps(
        changed["summaries"], ensure_ascii=False
    )
    prov = {row["sample_id"]: row for row in base["provenance"]}
    for row in prov.values():
        assert all(
            int(source.split(":")[-1]) < int(row["turn_id"])
            for source in row["source_turn_sample_ids"]
        )
