import copy
import json

from fixtures import build_nlu_for_dialogue, two_turn_dialogue
from risawoz.labels import build_model_input
from risawoz.pipeline import process_split


def find_sample(result, turn_id):
    for sample in result["samples"]:
        if sample["turn_id"] == turn_id:
            return sample
    raise AssertionError(f"sample turn {turn_id} not found")


def test_model_input_is_invariant_to_future_replies_and_current_state_or_labels():
    dialogue, _ = two_turn_dialogue()
    spans = {
        (0, "user"): [("下周六", "日期"), ("杭州", "出发地"), ("厦门", "目的地")],
        (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
    }
    base_result = process_split(
        "train", [dialogue], build_nlu_for_dialogue(dialogue, span_map=spans)
    )
    base_sample0 = find_sample(base_result, 0)
    base_input0 = build_model_input(base_sample0)
    assert base_input0 == {"utterance": "你好，我下周六从杭州去厦门", "history": []}

    # 1) Mutating future replies/messages must not change turn 0's model input.
    mutated = copy.deepcopy(dialogue)
    mutated["dialogue"][1]["user_utterance"] = "FUTURE_USER_SENTINEL"
    mutated["dialogue"][1]["system_utterance"] = "FUTURE_SYSTEM_SENTINEL"
    mutated["dialogue"][1]["user_actions"] = [["Inform", "火车", "日期", "明天"]]
    mutated_nlu = build_nlu_for_dialogue(
        mutated,
        span_map={(0, "user"): [("下周六", "日期"), ("杭州", "出发地"), ("厦门", "目的地")]},
    )
    mutated_result = process_split("train", [mutated], mutated_nlu)
    mutated_sample0 = find_sample(mutated_result, 0)
    mutated_input0 = build_model_input(mutated_sample0)
    assert mutated_input0 == base_input0
    assert "FUTURE_SYSTEM_SENTINEL" not in json.dumps(mutated_input0, ensure_ascii=False)

    # 2) Mutating current standard state and current system reply/label must not change input.
    mutated2 = copy.deepcopy(dialogue)
    mutated2["dialogue"][0]["belief_state"] = {
        "inform slot-values": {"secret_state": "CURRENT_STATE_SENTINEL"}
    }
    mutated2["dialogue"][0]["system_utterance"] = "CURRENT_REPLY_SENTINEL"
    mutated2["goal"] = "GOAL_SENTINEL"
    mutated2["dialogue"][0]["user_actions"] = [
        ["Inform", "火车", "目的地", "厦门"],
        ["Request", "火车", "票价", ""],
    ]
    mutated2_nlu = build_nlu_for_dialogue(
        mutated2,
        span_map={(0, "user"): [("厦门", "目的地")]},
    )
    mutated2_result = process_split("train", [mutated2], mutated2_nlu)
    mutated2_sample0 = find_sample(mutated2_result, 0)
    mutated2_input0 = build_model_input(mutated2_sample0)
    assert mutated2_input0 == base_input0
    # Labels changed, proving supervision is not part of the input view.
    assert mutated2_sample0["intent_labels"] != base_sample0["intent_labels"]
    serialized = json.dumps(
        {"model_input": mutated2_input0, "record_keys": sorted(mutated2_sample0)},
        ensure_ascii=False,
    )
    assert "CURRENT_STATE_SENTINEL" not in serialized
    assert "CURRENT_REPLY_SENTINEL" not in serialized
    assert "GOAL_SENTINEL" not in serialized

    # 3) Directly mutating labels/state on a record cannot alter build_model_input.
    record_copy = copy.deepcopy(base_sample0)
    record_copy["intent_labels"] = ["GENERAL"]
    record_copy["char_labels"] = ["O"] * len(record_copy["utterance"])
    record_copy["entities"] = []
    record_copy["unknown_actions"] = ["Bye|火车|"]
    record_copy["history"] = []
    assert build_model_input(record_copy) == {
        "utterance": base_input0["utterance"],
        "history": [],
    }


def test_history_contains_only_prior_visible_messages():
    dialogue, _ = two_turn_dialogue()
    spans = {
        (0, "user"): [("下周六", "日期"), ("杭州", "出发地"), ("厦门", "目的地")],
        (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
    }
    result = process_split("train", [dialogue], build_nlu_for_dialogue(dialogue, span_map=spans))
    sample1 = find_sample(result, 1)
    model_input = build_model_input(sample1)
    assert model_input == {
        "utterance": "杭州到厦门票价是多少？",
        "history": [
            {"turn_id": 0, "role": "user", "text": "你好，我下周六从杭州去厦门"},
            {"turn_id": 0, "role": "system", "text": "为您推荐G1。"},
        ],
    }
    assert "票价350元。" not in json.dumps(model_input, ensure_ascii=False)
    assert all(item["turn_id"] < 1 for item in model_input["history"])
