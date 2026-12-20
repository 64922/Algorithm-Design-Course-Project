import copy
import hashlib
import json

from fixtures import (
    build_nlu_for_dialogue,
    make_dialogue,
    make_turn,
    two_turn_dialogue,
    write_synthetic_archives,
)
from risawoz.pipeline import DEFAULT_SEED, prepare_dataset


def build_fixture_splits():
    train_dialogue, train_nlu = two_turn_dialogue()

    masked_dialogue = make_dialogue(
        "train_syn_masked###2",
        [
            make_turn(
                "都有哪两种座次呢？",
                "有一等座和二等座。",
                [["Request", "火车", "坐席", ""]],
            )
        ],
    )
    masked_nlu = build_nlu_for_dialogue(masked_dialogue)

    duplicate_dialogue = make_dialogue(
        "train_syn_dup###3",
        [
            make_turn(
                "杭州到厦门票价是多少？",
                "票价350元。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                    ["Request", "火车", "票价", ""],
                ],
            )
        ],
    )
    duplicate_nlu = build_nlu_for_dialogue(
        duplicate_dialogue,
        span_map={(0, "user"): [("杭州", "出发地"), ("厦门", "目的地")]},
    )

    bad_dialogue = make_dialogue(
        "train_syn_bad###4",
        [
            make_turn(
                "从杭州出发",
                "为您推荐G2。",
                [["Inform", "火车", "出发地", "杭州"]],
            )
        ],
    )
    bad_nlu = build_nlu_for_dialogue(bad_dialogue)
    bad_nlu[0][1] = ["O", "I+Inform+火车+出发地", "O", "O", "O"]  # invalid BIO (I without B)

    dev_dialogue = make_dialogue(
        "dev_syn_1###5",
        [
            make_turn(
                "杭州到厦门 票价是多少？",
                "票价350元。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                    ["Request", "火车", "票价", ""],
                ],
            ),
            make_turn(
                "杭州到厦门  票价是多少？",
                "票价350元。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                    ["Request", "火车", "票价", ""],
                ],
            ),
        ],
    )
    dev_nlu = build_nlu_for_dialogue(
        dev_dialogue,
        span_map={
            (0, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
            (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
        },
    )

    weather_dialogue = make_dialogue(
        "dev_weather###6",
        [
            make_turn(
                "今天天气怎么样？",
                "今天晴。",
                [["Request", "天气", "天气", ""]],
                [["Inform", "天气", "天气", "晴"]],
            )
        ],
        domains=["天气"],
    )
    weather_nlu = build_nlu_for_dialogue(weather_dialogue)

    test_dialogue = make_dialogue(
        "test_syn_1###7",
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
    test_nlu = build_nlu_for_dialogue(
        test_dialogue,
        span_map={(0, "user"): [("上海", "出发地"), ("北京", "目的地")]},
    )
    all_o_dialogue = make_dialogue(
        "test_syn_all_o###8",
        [
            make_turn(
                "票价是多少？",
                "票价500元。",
                [["Request", "火车", "票价", ""]],
            )
        ],
    )
    all_o_nlu = build_nlu_for_dialogue(all_o_dialogue)

    return {
        "train": (
            [train_dialogue, masked_dialogue, duplicate_dialogue, bad_dialogue],
            train_nlu + masked_nlu + duplicate_nlu + bad_nlu,
        ),
        "dev": ([dev_dialogue, weather_dialogue], dev_nlu + weather_nlu),
        "test": ([test_dialogue, all_o_dialogue], test_nlu + all_o_nlu),
    }


def test_prepare_dataset_writes_reproducible_outputs_and_real_stats(tmp_path):
    splits = build_fixture_splits()
    source_zip, nlu_zip = write_synthetic_archives(tmp_path, splits)
    output_dir = tmp_path / "out"
    report_path = tmp_path / "report.md"

    manifest = prepare_dataset(
        source_zip, nlu_zip, output_dir, report_path=report_path, seed=DEFAULT_SEED
    )

    # Files and reproducibility metadata.
    for name in ("train.jsonl", "dev.jsonl", "test.jsonl", "quarantine.jsonl"):
        assert (output_dir / name).is_file()
    assert (output_dir / "manifest.json").is_file()
    assert report_path.is_file()
    assert manifest["seed"] == DEFAULT_SEED
    assert manifest["provenance"]["license"] == "CC BY-NC 4.0"
    assert "creativecommons.org/licenses/by-nc/4.0" in manifest["provenance"]["license_url"]
    for archive in ("source-data.zip", "task1-data-NLU.zip"):
        info = manifest["provenance"]["archives"][archive]
        path = source_zip if archive == "source-data.zip" else nlu_zip
        assert info["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert info["size"] == path.stat().st_size
    assert manifest["provenance"]["upstream_commit"] == "1e2d3be2b25a0540519db1664a172d85ddd62b29"
    assert manifest["provenance"]["retrieval_date"] == "2026-12-20"
    assert manifest["provenance"]["modifications"]

    # Pre-clean counts and discrepancy reporting for synthetic fixture.
    train_stats = manifest["splits"]["train"]
    assert train_stats["pre_clean_target_turns"] == 5
    assert train_stats["expected_pre_clean_target_turns"] == 5073
    assert train_stats["matches_reference_counts"] is False
    assert manifest["splits"]["dev"]["pre_clean_target_turns"] == 2
    assert manifest["splits"]["test"]["pre_clean_target_turns"] == 2
    assert train_stats["quarantine_counts"] == {"invalid_bio": 1}
    assert train_stats["processed_count"] == 4

    # Sample schema and absence of target-state/system-reply leakage.
    train_samples = [
        json.loads(line)
        for line in (output_dir / "train.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [s["sample_id"] for s in train_samples] == [
        "train:train_syn_1###1:0",
        "train:train_syn_1###1:1",
        "train:train_syn_masked###2:0",
        "train:train_syn_dup###3:0",
    ]
    first = train_samples[0]
    assert first["intent_labels"] == ["INFORM_CONSTRAINT", "REQUEST_TRAIN", "GREETING"]
    assert first["intent_multi_hot"] == [1, 1, 0, 0, 0, 0, 1, 0]
    assert first["intent_loss_mask"] is False
    assert first["history"] == []
    assert first["history_ref"] == {
        "split": "train",
        "dialogue_id": "train_syn_1###1",
        "before_turn_id": 0,
        "message_count": 0,
    }
    assert "belief_state" not in first
    assert "goal" not in first
    assert "为您推荐G1。" not in json.dumps(first["history"], ensure_ascii=False)
    second = train_samples[1]
    assert [h["role"] for h in second["history"]] == ["user", "system"]
    assert second["history"][1]["text"] == "为您推荐G1。"
    assert "票价350元。" not in json.dumps(second["history"], ensure_ascii=False)
    assert [(e["type"], e["text"]) for e in second["entities"]] == [
        ("DEPARTURE", "杭州"),
        ("DESTINATION", "厦门"),
    ]
    assert "".join(second["char_labels"]).count("O") > 0
    masked = train_samples[2]
    assert masked["intent_labels"] == []
    assert masked["intent_loss_mask"] is True
    assert masked["slot_all_o"] is True
    assert masked["unknown_actions"] == ["Request|火车|坐席"]

    # Label supports before/after cleaning.
    before = train_stats["intent_support_before"]
    after = train_stats["intent_support_after"]
    assert before["INFORM_CONSTRAINT"] == 4  # 2-turn dlg (2) + dup (1) + bad (1)
    assert after["INFORM_CONSTRAINT"] == 3
    assert before["REQUEST_PRICE"] == 2
    assert after["REQUEST_PRICE"] == 2
    assert train_stats["masked_intent_loss_before"] == 1
    assert train_stats["masked_intent_loss_after"] == 1

    # Duplicates and cross-split overlap (exact and normalized).
    train_dups = train_stats["duplicates_before"]
    assert train_dups["exact"]["total"] == 5
    assert train_dups["exact"]["duplicate_extra"] == 1
    dev_dups = manifest["splits"]["dev"]["duplicates_before"]
    assert dev_dups["exact"]["duplicate_extra"] == 0
    assert dev_dups["normalized"]["duplicate_extra"] == 1
    overlap_exact = manifest["cross_split_overlap"]["before_cleaning"]["exact"]
    overlap_normalized = manifest["cross_split_overlap"]["before_cleaning"]["normalized"]
    assert overlap_exact["train__dev"]["shared_distinct"] == 0
    assert overlap_normalized["train__dev"]["shared_distinct"] == 1
    assert overlap_exact["train__test"]["shared_distinct"] == 0

    # Entity / slot audit and wordpiece mismatch audit.
    assert train_stats["slot_all_o_after"] == 1
    test_stats = manifest["splits"]["test"]
    assert test_stats["slot_all_o_after"] == 1
    assert test_stats["slot_all_o_with_request_after"] == 1
    assert test_stats["processed_count"] == 2
    assert train_stats["entity_type_counts_after"]["DEPARTURE"] == 3

    # Report contains real computed values and required topics.
    report = report_path.read_text(encoding="utf-8")
    assert "CC BY-NC 4.0" in report
    assert "1e2d3be2b25a0540519db1664a172d85ddd62b29" in report
    assert "5073" in report
    assert "invalid_bio" in report
    assert "跨集重叠" in report
    assert "未来" in report or "泄漏" in report
    assert "user_actions" in report
    assert "nlu_actions" in report

    # Deterministic rerun: identical JSONL, manifest and report bytes.
    output_dir2 = tmp_path / "out2"
    report_path2 = tmp_path / "report2.md"
    manifest2 = prepare_dataset(
        source_zip, nlu_zip, output_dir2, report_path=report_path2, seed=DEFAULT_SEED
    )
    for name in ("train.jsonl", "dev.jsonl", "test.jsonl", "quarantine.jsonl"):
        assert (output_dir / name).read_bytes() == (output_dir2 / name).read_bytes()
    assert (output_dir / "manifest.json").read_bytes() == (
        output_dir2 / "manifest.json"
    ).read_bytes()
    assert report_path.read_bytes() == report_path2.read_bytes()
    assert manifest == manifest2


def test_greeting_general_audit_records_counts_and_frozen_decision(tmp_path):
    splits = build_fixture_splits()
    source_zip, nlu_zip = write_synthetic_archives(tmp_path, splits)
    manifest = prepare_dataset(source_zip, nlu_zip, tmp_path / "out")
    audit = manifest["greeting_general_audit"]["train"]
    assert audit["greeting_turns"] == 1
    assert audit["general_turns"] == 0
    assert manifest["frozen_labels"]["mapping_decision"]["keep"] == ["GREETING", "GENERAL"]
    assert "risawoz-train-intent-v1" == manifest["frozen_labels"]["intent_label_version"]
    assert manifest["frozen_labels"]["intent_labels"] == [
        "INFORM_CONSTRAINT",
        "REQUEST_TRAIN",
        "REQUEST_PRICE",
        "REQUEST_DEPARTURE_TIME",
        "REQUEST_ARRIVAL_TIME",
        "REQUEST_DURATION",
        "GREETING",
        "GENERAL",
    ]
    assert len(manifest["frozen_labels"]["bio_labels"]) == 11


def test_samples_preserve_raw_source_and_nlu_actions_as_deep_copies():
    from risawoz.process import process_split

    dialogue, _ = two_turn_dialogue()
    spans = {
        (0, "user"): [("下周六", "日期"), ("杭州", "出发地"), ("厦门", "目的地")],
        (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
    }
    source_actions = copy.deepcopy(dialogue["dialogue"][0]["user_actions"])
    nlu_actions = copy.deepcopy(source_actions)
    # NLU 动作带有多余空白，规范化后语义相同；原始数组应各自原样保留。
    nlu_actions[0][3] = "下  周六"
    nlu = build_nlu_for_dialogue(
        dialogue,
        span_map=spans,
        action_override={(0, "user"): nlu_actions},
    )

    result = process_split("train", [dialogue], nlu)
    first = result["samples"][0]

    assert first["user_actions"] == source_actions
    assert first["nlu_actions"] == nlu_actions
    assert first["user_actions"][0][3] == "下 周六"
    assert first["nlu_actions"][0][3] == "下  周六"
    assert first["user_actions"] is not dialogue["dialogue"][0]["user_actions"]
    assert first["user_actions"][0] is not dialogue["dialogue"][0]["user_actions"][0]
    assert first["nlu_actions"][0] is not nlu[0][3][0]

    # 修改样本副本或后续修改源数据均不互相影响。
    first["user_actions"][0][3] = "MUTATED"
    first["nlu_actions"][0][3] = "MUTATED"
    dialogue["dialogue"][0]["user_actions"][0][3] = "SOURCE_MUTATED"
    nlu[0][3][0][3] = "NLU_MUTATED"
    assert first["user_actions"][0][3] == "MUTATED"
    assert first["nlu_actions"][0][3] == "MUTATED"
