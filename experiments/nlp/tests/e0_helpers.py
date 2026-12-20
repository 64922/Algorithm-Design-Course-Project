"""Synthetic processed datasets and small configs for E0 tests (no real data)."""

from __future__ import annotations

from pathlib import Path

from e0.config import build_config
from fixtures import (
    build_nlu_for_dialogue,
    make_dialogue,
    make_turn,
    two_turn_dialogue,
    write_synthetic_archives,
)
from risawoz.pipeline import prepare_dataset


def _dialogue(dialogue_id, turns, span_map):
    dialogue = make_dialogue(dialogue_id, turns)
    nlu = build_nlu_for_dialogue(dialogue, span_map=span_map)
    return dialogue, nlu


def build_synthetic_splits():
    train_dialogues = []
    train_nlu = []
    base_dialogue, base_nlu = two_turn_dialogue()
    train_dialogues.append(base_dialogue)
    train_nlu.extend(base_nlu)

    train_dialogues.append(
        make_dialogue(
            "train_syn_price###2",
            [
                make_turn(
                    "从杭州出发去厦门，票价多少？",
                    "票价350元。",
                    [
                        ["Inform", "火车", "出发地", "杭州"],
                        ["Inform", "火车", "目的地", "厦门"],
                        ["Request", "火车", "票价", ""],
                    ],
                )
            ],
        )
    )
    train_nlu.extend(
        build_nlu_for_dialogue(
            train_dialogues[-1],
            span_map={(0, "user"): [("杭州", "出发地"), ("厦门", "目的地")]},
        )
    )

    train_dialogues.append(
        make_dialogue(
            "train_syn_greeting###3",
            [make_turn("你好", "您好。", [["Greeting", "火车", "", ""]])],
        )
    )
    train_nlu.extend(build_nlu_for_dialogue(train_dialogues[-1]))

    train_dialogues.append(
        make_dialogue(
            "train_syn_masked###4",
            [
                make_turn(
                    "都有哪两种座次呢？",
                    "有一等座和二等座。",
                    [["Request", "火车", "坐席", ""]],
                )
            ],
        )
    )
    train_nlu.extend(build_nlu_for_dialogue(train_dialogues[-1]))

    train_dialogues.append(
        make_dialogue(
            "train_syn_constraint###5",
            [
                make_turn(
                    "上海到北京下周三上午的高铁",
                    "为您推荐G1。",
                    [
                        ["Inform", "火车", "出发地", "上海"],
                        ["Inform", "火车", "目的地", "北京"],
                        ["Inform", "火车", "日期", "下周三上午"],
                        ["Inform", "火车", "车型", "高铁"],
                    ],
                )
            ],
        )
    )
    train_nlu.extend(
        build_nlu_for_dialogue(
            train_dialogues[-1],
            span_map={
                (0, "user"): [
                    ("上海", "出发地"),
                    ("北京", "目的地"),
                    ("下周三上午", "日期"),
                    ("高铁", "车型"),
                ]
            },
        )
    )

    train_dialogues.append(
        make_dialogue(
            "train_syn_times###6",
            [
                make_turn(
                    "几点出发，什么时候到达，要多久？",
                    "上午八点出发，下午两点到达。",
                    [
                        ["Request", "火车", "出发时间", ""],
                        ["Request", "火车", "到达时间", ""],
                        ["Request", "火车", "时长", ""],
                    ],
                )
            ],
        )
    )
    train_nlu.extend(build_nlu_for_dialogue(train_dialogues[-1]))

    train_dialogues.append(
        make_dialogue(
            "train_syn_general###7",
            [make_turn("好的谢谢", "不客气。", [["General", "火车", "", ""]])],
        )
    )
    train_nlu.extend(build_nlu_for_dialogue(train_dialogues[-1]))

    dev_dialogues = []
    dev_nlu = []
    dev_dialogues.append(
        make_dialogue(
            "dev_syn_price###1",
            [
                make_turn(
                    "你好，我下周六从杭州去厦门，票价是多少？",
                    "350元。",
                    [
                        ["Greeting", "火车", "", ""],
                        ["Inform", "火车", "日期", "下 周六"],
                        ["Inform", "火车", "出发地", "杭州"],
                        ["Inform", "火车", "目的地", "厦门"],
                        ["Request", "火车", "票价", ""],
                    ],
                )
            ],
        )
    )
    dev_nlu.extend(
        build_nlu_for_dialogue(
            dev_dialogues[-1],
            span_map={
                (0, "user"): [
                    ("下周六", "日期"),
                    ("杭州", "出发地"),
                    ("厦门", "目的地"),
                ]
            },
        )
    )
    dev_dialogues.append(
        make_dialogue(
            "dev_syn_train###2",
            [
                make_turn(
                    "上海到北京的高铁车次",
                    "G1。",
                    [
                        ["Inform", "火车", "出发地", "上海"],
                        ["Inform", "火车", "目的地", "北京"],
                        ["Inform", "火车", "车型", "高铁"],
                        ["Request", "火车", "车次信息", ""],
                    ],
                )
            ],
        )
    )
    dev_nlu.extend(
        build_nlu_for_dialogue(
            dev_dialogues[-1],
            span_map={
                (0, "user"): [
                    ("上海", "出发地"),
                    ("北京", "目的地"),
                    ("高铁", "车型"),
                ]
            },
        )
    )
    dev_dialogues.append(
        make_dialogue(
            "dev_syn_masked###3",
            [
                make_turn(
                    "都有哪几种座席？",
                    "一等座和二等座。",
                    [["Request", "火车", "坐席", ""]],
                )
            ],
        )
    )
    dev_nlu.extend(build_nlu_for_dialogue(dev_dialogues[-1]))

    test_dialogues = []
    test_nlu = []
    test_dialogues.append(
        make_dialogue(
            "test_syn_price###1",
            [
                make_turn(
                    "上海到北京的票价",
                    "500元。",
                    [
                        ["Inform", "火车", "出发地", "上海"],
                        ["Inform", "火车", "目的地", "北京"],
                        ["Request", "火车", "票价", ""],
                    ],
                )
            ],
        )
    )
    test_nlu.extend(
        build_nlu_for_dialogue(
            test_dialogues[-1],
            span_map={(0, "user"): [("上海", "出发地"), ("北京", "目的地")]},
        )
    )
    test_dialogues.append(
        make_dialogue(
            "test_syn_all_o###2",
            [
                make_turn(
                    "票价是多少？",
                    "500元。",
                    [["Request", "火车", "票价", ""]],
                )
            ],
        )
    )
    test_nlu.extend(build_nlu_for_dialogue(test_dialogues[-1]))
    test_dialogues.append(
        make_dialogue(
            "test_syn_multi###3",
            [
                make_turn(
                    "杭州到厦门的高铁票价和车次",
                    "G1，350元。",
                    [
                        ["Inform", "火车", "出发地", "杭州"],
                        ["Inform", "火车", "目的地", "厦门"],
                        ["Inform", "火车", "车型", "高铁"],
                        ["Request", "火车", "票价", ""],
                        ["Request", "火车", "车次信息", ""],
                    ],
                )
            ],
        )
    )
    test_nlu.extend(
        build_nlu_for_dialogue(
            test_dialogues[-1],
            span_map={
                (0, "user"): [
                    ("杭州", "出发地"),
                    ("厦门", "目的地"),
                    ("高铁", "车型"),
                ]
            },
        )
    )
    test_dialogues.append(
        make_dialogue(
            "test_syn_ref###4",
            [
                make_turn(
                    "那这趟呢？",
                    "G1。",
                    [
                        ["Request", "火车", "票价", ""],
                        ["Request", "火车", "车次信息", ""],
                    ],
                )
            ],
        )
    )
    test_nlu.extend(build_nlu_for_dialogue(test_dialogues[-1]))
    test_dialogues.append(
        make_dialogue(
            "test_syn_masked###5",
            [
                make_turn(
                    "有哪些座席？",
                    "一等座和二等座。",
                    [["Request", "火车", "坐席", ""]],
                )
            ],
        )
    )
    test_nlu.extend(build_nlu_for_dialogue(test_dialogues[-1]))

    return {
        "train": (train_dialogues, train_nlu),
        "dev": (dev_dialogues, dev_nlu),
        "test": (test_dialogues, test_nlu),
    }


def prepare_synthetic_processed(tmp_path: Path) -> tuple[Path, dict]:
    splits = build_synthetic_splits()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    source_zip, nlu_zip = write_synthetic_archives(raw_dir, splits)
    processed_dir = tmp_path / "data" / "processed" / "risawoz"
    manifest = prepare_dataset(source_zip, nlu_zip, processed_dir)
    return processed_dir, manifest


def tiny_config(seed: int = 20261220) -> dict:
    config = build_config(seed)
    candidate = dict(config["candidate_grid"][1])
    candidate["candidate_id"] = "test_c13_df1_C1_sub"
    candidate["vectorizer"] = {**candidate["vectorizer"], "min_df": 1, "ngram_range": [1, 2]}
    candidate["classifier"] = {**candidate["classifier"], "C": 1.0}
    config["candidate_grid"] = [candidate]
    config["selection"]["threshold_grid"] = [0.2, 0.4, 0.5, 0.6, 0.8]
    config["latency"]["warmup_calls"] = 2
    return config
