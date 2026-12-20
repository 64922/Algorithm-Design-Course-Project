from fixtures import (
    build_nlu_for_dialogue,
    make_dialogue,
    make_turn,
    nlu_entry,
    two_turn_dialogue,
)
from risawoz.pipeline import process_split


def reasons_for(result, dialogue_id, turn_id):
    for item in result["quarantine"]:
        if item["dialogue_id"] == dialogue_id and item["turn_id"] == turn_id:
            return item["reasons"]
    return []


def test_alignment_uses_content_not_array_index_for_reordered_nlu_entries():
    dialogue, nlu = two_turn_dialogue()
    # Reorder the two NLU entries of turn 1: system reply before user turn.
    # Each entry keeps its own role-consistent history so content alignment can recover it.
    nlu = [nlu[0], nlu[1], nlu[3], nlu[2]]
    result = process_split("train", [dialogue], nlu)
    assert result["quarantine"] == []
    assert len(result["samples"]) == 2
    second = result["samples"][1]
    assert second["turn_id"] == 1
    assert second["utterance"] == "杭州到厦门票价是多少？"
    assert second["nlu_entry_index"] == 3
    assert [(e["type"], e["text"]) for e in second["entities"]] == [
        ("DEPARTURE", "杭州"),
        ("DESTINATION", "厦门"),
    ]
    assert result["alignment"]["nlu_unmatched_entries"] == 0


def test_role_mismatch_is_quarantined():
    dialogue, _ = two_turn_dialogue()
    spans = {(1, "user"): [("杭州", "出发地"), ("厦门", "目的地")]}
    nlu = build_nlu_for_dialogue(
        dialogue,
        span_map=spans,
        history_override={(1, "user"): ["你好，我下周六从杭州去厦门", "杭州到厦门票价是多少？"]},
    )
    result = process_split("train", [dialogue], nlu)
    assert reasons_for(result, dialogue["dialogue_id"], 1) == ["role_mismatch"]
    assert len(result["samples"]) == 1


def test_missing_nlu_entry_is_quarantined_not_paired_by_position():
    dialogue, nlu = two_turn_dialogue()
    # Drop the user entry of turn 1; only 3 NLU entries remain for 4 source utterances.
    nlu = [nlu[0], nlu[1], nlu[3]]
    result = process_split("train", [dialogue], nlu)
    assert reasons_for(result, dialogue["dialogue_id"], 1) == ["nlu_missing"]
    assert len(result["samples"]) == 1
    assert result["samples"][0]["turn_id"] == 0
    assert result["alignment"]["nlu_unmatched_entries"] == 0


def test_text_mismatch_is_quarantined_with_reason():
    dialogue, _ = two_turn_dialogue()
    spans = {(1, "user"): [("杭州", "出发地"), ("厦门", "目的地")]}
    nlu = build_nlu_for_dialogue(dialogue, span_map=spans)
    # Same length/order but one character differs from source utterance.
    nlu[2] = nlu_entry(
        "杭州到厦门票价多少？",
        [
            ["Inform", "火车", "出发地", "杭州"],
            ["Inform", "火车", "目的地", "厦门"],
            ["Request", "火车", "票价", ""],
        ],
        ["你好，我下周六从杭州去厦门", "为您推荐G1。"],
        spans=[("杭州", "出发地"), ("厦门", "目的地")],
    )
    result = process_split("train", [dialogue], nlu)
    assert reasons_for(result, dialogue["dialogue_id"], 1) == ["text_mismatch"]


def test_action_semantics_mismatch_is_quarantined():
    dialogue, nlu = two_turn_dialogue()
    nlu[2][3] = [["Inform", "火车", "出发地", "杭州"], ["Request", "火车", "到达时间", ""]]
    result = process_split("train", [dialogue], nlu)
    assert reasons_for(result, dialogue["dialogue_id"], 1) == ["action_mismatch"]


def test_action_whitespace_difference_is_accepted_as_same_semantics():
    dialogue, _ = two_turn_dialogue()
    dialogue["dialogue"][0]["user_actions"] = [
        ["Inform", "火车", "日期", "下 周六"],
        ["Request", "火车", "车次信息", ""],
    ]
    spans = {(0, "user"): [("下周六", "日期")]}
    nlu = build_nlu_for_dialogue(
        dialogue,
        span_map=spans,
        action_override={
            (0, "user"): [
                ["Inform", "火车", "日期", "下周六"],
                ["Request", "火车", "车次信息", ""],
            ]
        },
    )
    result = process_split("train", [dialogue], nlu)
    assert result["quarantine"] == []
    sample = result["samples"][0]
    assert sample["intent_labels"] == ["INFORM_CONSTRAINT", "REQUEST_TRAIN"]
    assert sample["entities"] == [
        {"type": "DATE", "start": 4, "end": 7, "text": "下周六"}
    ]


def test_extra_unrelated_nlu_entry_is_isolated_and_targets_still_align():
    dialogue, nlu = two_turn_dialogue()
    extra = nlu_entry("完全无关的额外话语。", [], ["你好，我下周六从杭州去厦门"])
    nlu = [nlu[0], nlu[1], extra, nlu[2], nlu[3]]
    result = process_split("train", [dialogue], nlu)
    assert result["quarantine"] == []
    assert len(result["samples"]) == 2
    assert [s["turn_id"] for s in result["samples"]] == [0, 1]
    assert result["alignment"]["nlu_unmatched_entries"] == 1


def test_unsupported_entity_tag_and_invalid_bio_are_quarantined():
    dialogue, nlu = two_turn_dialogue()
    # Turn 0 has an extra train Inform 出发时间 tag unsupported by frozen 5-entity schema.
    nlu[0][1] = list(nlu[0][1])
    nlu[0][1][-1] = "B+Inform+火车+出发时间"
    result = process_split("train", [dialogue], nlu)
    assert reasons_for(result, dialogue["dialogue_id"], 0) == ["unsupported_entity_tag"]
    assert len(result["samples"]) == 1

    dialogue2, nlu2 = two_turn_dialogue()
    nlu2[0][1] = ["O"] * len(nlu2[0][1])
    nlu2[0][1][4] = "I+Inform+火车+日期"
    result2 = process_split("train", [dialogue2], nlu2)
    assert reasons_for(result2, dialogue2["dialogue_id"], 0) == ["invalid_bio"]


def test_unknown_action_only_turn_is_kept_with_masked_loss_and_all_o_slots():
    dialogue = make_dialogue(
        "train_syn_2###2",
        [
            make_turn(
                "都有哪两种座次呢？",
                "有一等座和二等座。",
                [["Request", "火车", "坐席", ""]],
            )
        ],
    )
    nlu = build_nlu_for_dialogue(dialogue)
    result = process_split("train", [dialogue], nlu)
    assert result["quarantine"] == []
    assert len(result["samples"]) == 1
    sample = result["samples"][0]
    assert sample["intent_labels"] == []
    assert sample["intent_multi_hot"] == [0, 0, 0, 0, 0, 0, 0, 0]
    assert sample["intent_loss_mask"] is True
    assert sample["unknown_actions"] == ["Request|火车|坐席"]
    assert sample["slot_all_o"] is True
    assert sample["char_labels"] == ["O"] * len("都有哪两种座次呢？")
    assert sample["entities"] == []


def test_dialogue_grouping_uses_history_resets_and_survives_extra_group():
    dialogue1, nlu1 = two_turn_dialogue()
    dialogue2 = make_dialogue(
        "train_syn_3###3",
        [
            make_turn(
                "帮我查上海到北京的票价",
                "票价500元。",
                [
                    ["Inform", "火车", "出发地", "上海"],
                    ["Inform", "火车", "目的地", "北京"],
                    ["Request", "火车", "票价", ""],
                ],
            )
        ],
    )
    nlu2 = build_nlu_for_dialogue(
        dialogue2,
        span_map={(0, "user"): [("上海", "出发地"), ("北京", "目的地")]},
    )
    # Insert an extra bogus dialogue group at the front; content-aware dialogue alignment
    # should still associate groups by anchor evidence.
    bogus = [
        nlu_entry("无关起始句。", [], []),
        nlu_entry("无关回复。", [], ["无关起始句。"]),
    ]
    result = process_split("train", [dialogue1, dialogue2], bogus + nlu1 + nlu2)
    assert result["alignment"]["nlu_dialogue_groups"] == 3
    assert result["alignment"]["nlu_unmatched_entries"] == 2
    assert [s["dialogue_id"] for s in result["samples"]] == [
        dialogue1["dialogue_id"],
        dialogue1["dialogue_id"],
        dialogue2["dialogue_id"],
    ]
