"""Offline tiny E2/E3 dataset/model helpers and a controllable stub model for tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
from e1_helpers import (
    FIXED_TIME,
    SEED,
    build_tiny_base_model_dir,
    read_json,
    read_jsonl,
)
from e2e3.config import build_context_config
from e2e3.context import initial_e3_state, render_e3_summary, update_e3_state
from fixtures import (
    build_nlu_for_dialogue,
    make_dialogue,
    make_turn,
    write_synthetic_archives,
)
from risawoz.labels import BIO_LABELS, INTENT_LABELS
from risawoz.pipeline import prepare_dataset


class StubIntentSlotModel(torch.nn.Module):
    """Deterministic rule stub: entity spans and intents depend only on utterance chars.

    It deliberately ignores context tokens when emitting slot logits, mirroring the
    contract that history never provides entity supervision/predictions.
    """

    def __init__(self, tokenizer, entity_rules=None, intent_rules=None):
        super().__init__()
        self.tokenizer = tokenizer
        self.entity_rules = list(
            entity_rules
            or [
                ("杭州", "DEPARTURE"),
                ("厦门", "DESTINATION"),
                ("上海", "DEPARTURE"),
                ("北京", "DESTINATION"),
            ]
        )
        self.intent_rules = list(
            intent_rules or [("票价", "REQUEST_PRICE"), ("从", "INFORM_CONSTRAINT")]
        )
        self._special_ids = {
            tokenizer.cls_token_id,
            tokenizer.sep_token_id,
            tokenizer.pad_token_id,
        }

    def _utterance_positions(self, row_ids, row_types, row_mask):
        positions = []
        has_pair = any(int(value) == 1 for value in row_types)
        for index, (token_id, token_type, mask) in enumerate(
            zip(row_ids, row_types, row_mask, strict=True)
        ):
            if not int(mask) or int(token_id) in self._special_ids:
                continue
            if has_pair:
                if int(token_type) == 1:
                    positions.append(index)
            else:
                positions.append(index)
        return positions

    def forward(self, *, input_ids, attention_mask=None, token_type_ids=None):
        batch_size, seq_len = input_ids.shape
        intent_logits = torch.full(
            (batch_size, len(INTENT_LABELS)), -10.0, dtype=torch.float32
        )
        slot_logits = torch.full(
            (batch_size, seq_len, len(BIO_LABELS)), -10.0, dtype=torch.float32
        )
        slot_logits[:, :, BIO_LABELS.index("O")] = 10.0
        for row in range(batch_size):
            row_ids = input_ids[row].tolist()
            row_mask = (
                attention_mask[row].tolist()
                if attention_mask is not None
                else [1] * seq_len
            )
            row_types = (
                token_type_ids[row].tolist()
                if token_type_ids is not None
                else [0] * seq_len
            )
            positions = self._utterance_positions(row_ids, row_types, row_mask)
            tokens = self.tokenizer.convert_ids_to_tokens(
                [row_ids[index] for index in positions]
            )
            chars = "".join(str(token).removeprefix("##") for token in tokens)
            for label, word in self.intent_rules:
                if word in chars:
                    intent_logits[row, INTENT_LABELS.index(label)] = 10.0
            for substring, entity_type in self.entity_rules:
                start = 0
                while True:
                    found = chars.find(substring, start)
                    if found < 0:
                        break
                    if len(substring) == len(chars[found : found + len(substring)]):
                        for offset, char_index in enumerate(
                            range(found, found + len(substring))
                        ):
                            token_index = positions[char_index]
                            label = (
                                f"B-{entity_type}" if offset == 0 else f"I-{entity_type}"
                            )
                            slot_logits[row, token_index, :] = -10.0
                            slot_logits[row, token_index, BIO_LABELS.index(label)] = 10.0
                    start = found + 1
        return {"intent_logits": intent_logits, "slot_logits": slot_logits}


def _dialogue(dialogue_id, turns, span_map):
    dialogue = make_dialogue(dialogue_id, turns)
    nlu = build_nlu_for_dialogue(dialogue, span_map=span_map)
    return dialogue, nlu


def _build_context_splits():
    train_dialogues: list[dict] = []
    train_nlu: list[list] = []

    dlg, nlu = _dialogue(
        "train_syn_ctx###1",
        [
            make_turn(
                "从杭州到厦门",
                "为您推荐G1。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "厦门"],
                ],
            ),
            make_turn(
                "那票价呢？",
                "票价350元。",
                [["Request", "火车", "票价", ""]],
            ),
        ],
        {
            (0, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
        },
    )
    train_dialogues.append(dlg)
    train_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "train_syn_price###2",
        [
            make_turn(
                "上海到北京的票价",
                "票价500元。",
                [
                    ["Inform", "火车", "出发地", "上海"],
                    ["Inform", "火车", "目的地", "北京"],
                    ["Request", "火车", "票价", ""],
                ],
            )
        ],
        {
            (0, "user"): [("上海", "出发地"), ("北京", "目的地")],
        },
    )
    train_dialogues.append(dlg)
    train_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "train_syn_short###3",
        [
            make_turn(
                "那这趟呢？",
                "G1，350元。",
                [
                    ["Request", "火车", "票价", ""],
                    ["Request", "火车", "车次信息", ""],
                ],
            )
        ],
        {},
    )
    train_dialogues.append(dlg)
    train_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "train_syn_greeting###4",
        [make_turn("你好", "您好。", [["Greeting", "火车", "", ""]])],
        {},
    )
    train_dialogues.append(dlg)
    train_nlu.extend(nlu)

    dev_dialogues: list[dict] = []
    dev_nlu: list[list] = []
    dlg, nlu = _dialogue(
        "dev_syn_ctx###1",
        [
            make_turn(
                "从上海到北京",
                "为您推荐G2。",
                [
                    ["Inform", "火车", "出发地", "上海"],
                    ["Inform", "火车", "目的地", "北京"],
                ],
            ),
            make_turn(
                "那票价呢？",
                "票价500元。",
                [["Request", "火车", "票价", ""]],
            ),
        ],
        {
            (0, "user"): [("上海", "出发地"), ("北京", "目的地")],
        },
    )
    dev_dialogues.append(dlg)
    dev_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "dev_syn_multi###2",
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
        {
            (0, "user"): [
                ("杭州", "出发地"),
                ("厦门", "目的地"),
                ("高铁", "车型"),
            ]
        },
    )
    dev_dialogues.append(dlg)
    dev_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "dev_syn_short###3",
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
        {},
    )
    dev_dialogues.append(dlg)
    dev_nlu.extend(nlu)

    test_dialogues: list[dict] = []
    test_nlu: list[list] = []
    dlg, nlu = _dialogue(
        "test_syn_ctx###1",
        [
            make_turn(
                "从杭州到上海",
                "为您推荐G3。",
                [
                    ["Inform", "火车", "出发地", "杭州"],
                    ["Inform", "火车", "目的地", "上海"],
                ],
            ),
            make_turn(
                "那票价呢？",
                "票价350元。",
                [["Request", "火车", "票价", ""]],
            ),
        ],
        {
            (0, "user"): [("杭州", "出发地"), ("上海", "目的地")],
        },
    )
    test_dialogues.append(dlg)
    test_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "test_syn_multi###2",
        [
            make_turn(
                "上海到北京的高铁票价和车次",
                "G1，500元。",
                [
                    ["Inform", "火车", "出发地", "上海"],
                    ["Inform", "火车", "目的地", "北京"],
                    ["Inform", "火车", "车型", "高铁"],
                    ["Request", "火车", "票价", ""],
                    ["Request", "火车", "车次信息", ""],
                ],
            )
        ],
        {
            (0, "user"): [
                ("上海", "出发地"),
                ("北京", "目的地"),
                ("高铁", "车型"),
            ]
        },
    )
    test_dialogues.append(dlg)
    test_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "test_syn_short###3",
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
        {},
    )
    test_dialogues.append(dlg)
    test_nlu.extend(nlu)

    dlg, nlu = _dialogue(
        "test_syn_masked###4",
        [
            make_turn(
                "有哪些座席？",
                "一等座和二等座。",
                [["Request", "火车", "坐席", ""]],
            )
        ],
        {},
    )
    test_dialogues.append(dlg)
    test_nlu.extend(nlu)
    return {
        "train": (train_dialogues, train_nlu),
        "dev": (dev_dialogues, dev_nlu),
        "test": (test_dialogues, test_nlu),
    }


def _summary_reference_texts() -> list[str]:
    state0 = initial_e3_state()
    state1 = update_e3_state(
        state0,
        [
            {"type": "DEPARTURE", "start": 0, "end": 2, "text": "杭州"},
            {"type": "DESTINATION", "start": 0, "end": 2, "text": "厦门"},
            {"type": "DATE", "start": 0, "end": 3, "text": "下周六"},
            {"type": "TRAIN_TYPE", "start": 0, "end": 2, "text": "高铁"},
            {"type": "SEAT_TYPE", "start": 0, "end": 3, "text": "二等座"},
        ],
    )
    return [render_e3_summary(state0), render_e3_summary(state1)]


def prepare_tiny_context_dataset(
    tmp_path: Path,
    *,
    epochs: int = 3,
    max_length: int = 128,
) -> dict[str, Any]:
    splits = _build_context_splits()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    source_zip, nlu_zip = write_synthetic_archives(raw_dir, splits)
    processed_dir = tmp_path / "data" / "processed" / "risawoz"
    manifest = prepare_dataset(source_zip, nlu_zip, processed_dir)
    texts: list[str] = []
    for split in ("train", "dev", "test"):
        records = read_jsonl(processed_dir / f"{split}.jsonl")
        for record in records:
            texts.append(record["utterance"])
            texts.extend(item["text"] for item in record["history"])
    texts.extend(_summary_reference_texts())
    base_dir, tokenizer = build_tiny_base_model_dir(
        tmp_path / "base_model",
        texts=texts,
        max_position_embeddings=256,
    )
    configs: dict[str, dict[str, Any]] = {}
    for experiment in ("e2", "e3"):
        config = build_context_config(
            experiment, SEED, epochs=epochs, model_name=str(base_dir)
        )
        config["training"].update(
            {
                "max_length": max_length,
                "micro_batch_size": 2,
                "gradient_accumulation_steps": 2,
                "effective_batch_size": 4,
                "eval_batch_size": 3,
                "use_amp": False,
                "device": "cpu",
            }
        )
        config["latency"]["warmup_calls"] = 2
        configs[experiment] = config
    return {
        "processed_dir": processed_dir,
        "manifest": manifest,
        "base_model_dir": base_dir,
        "tokenizer": tokenizer,
        "configs": configs,
    }


def run_tiny_context(
    tmp_path: Path,
    dataset: dict[str, Any],
    experiment: str,
    *,
    name: str | None = None,
    processed_dir: Path | None = None,
    project_root: Path | None = None,
    invocation: str = "python experiments/nlp/run_context.py --tiny-test",
):
    from e2e3.experiment import run_context_experiment

    if project_root is None:
        project_root = tmp_path / (name or f"project_{experiment}")
        project_root.mkdir(parents=True, exist_ok=True)
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / experiment
    model_dir = project_root / "artifacts" / "models" / "nlp" / experiment
    result = run_context_experiment(
        experiment,
        processed_dir or dataset["processed_dir"],
        output_dir,
        model_dir=model_dir,
        seed=SEED,
        config=dataset["configs"][experiment],
        project_root=project_root,
        invocation=invocation,
        created_at=FIXED_TIME,
    )
    return project_root, output_dir, model_dir, result


__all__ = [
    "FIXED_TIME",
    "SEED",
    "StubIntentSlotModel",
    "prepare_tiny_context_dataset",
    "read_json",
    "read_jsonl",
    "run_tiny_context",
]
