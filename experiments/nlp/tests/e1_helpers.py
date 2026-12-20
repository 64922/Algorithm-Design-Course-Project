"""Synthetic tiny tokenizer/model/config helpers for offline E1 tests."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import string
from pathlib import Path
from typing import Any

import torch
from e0_helpers import prepare_synthetic_processed
from transformers import BertConfig, BertModel, BertTokenizerFast

SEED = 20261220
FIXED_TIME = "2026-12-20T00:00:00+00:00"


def _unique(items):
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def build_tiny_tokenizer(directory: Path, texts=(), extra_tokens=()) -> BertTokenizerFast:
    """Build a tiny offline fast tokenizer covering test characters and subwords."""
    directory.mkdir(parents=True, exist_ok=True)
    chars = set(string.ascii_lowercase) | set(string.digits)
    for text in texts:
        chars.update(text)
    tokens = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"]
    tokens.extend(extra_tokens)
    for char in sorted(chars):
        if char.isspace():
            continue
        lowered = char.lower()
        if len(lowered) != 1:
            continue
        tokens.append(lowered)
        if lowered.isascii() and lowered.isalnum() and lowered not in string.digits:
            tokens.append("##" + lowered)
    for char in sorted(chars):
        lowered = char.lower()
        if len(lowered) == 1 and lowered.isascii() and lowered.isdigit():
            tokens.append("##" + lowered)
    vocab = _unique(tokens)
    vocab_path = directory / "vocab.txt"
    vocab_path.write_text("\n".join(vocab) + "\n", encoding="utf-8", newline="\n")
    tokenizer = BertTokenizerFast(vocab=str(vocab_path), do_lower_case=True)
    tokenizer.save_pretrained(str(directory))
    return tokenizer


def build_tiny_base_model_dir(
    directory: Path,
    texts=(),
    *,
    extra_tokens=(),
    seed: int = SEED,
    max_position_embeddings: int = 128,
) -> tuple[Path, BertTokenizerFast]:
    tokenizer = build_tiny_tokenizer(directory, texts=texts, extra_tokens=extra_tokens)
    config = BertConfig(
        vocab_size=tokenizer.vocab_size,
        hidden_size=16,
        num_hidden_layers=1,
        num_attention_heads=2,
        intermediate_size=32,
        max_position_embeddings=max_position_embeddings,
        type_vocab_size=2,
        hidden_dropout_prob=0.0,
        attention_probs_dropout_prob=0.0,
    )
    torch.manual_seed(seed)
    encoder = BertModel(config, add_pooling_layer=False)
    encoder.save_pretrained(str(directory), safe_serialization=True)
    return directory, tokenizer


def read_split_records(processed_dir: Path) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for split in ("train", "dev", "test"):
        path = processed_dir / f"{split}.jsonl"
        result[split] = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    return result


def synthetic_texts(processed_dir: Path) -> list[str]:
    records = read_split_records(processed_dir)
    return [record["utterance"] for split in ("train", "dev", "test") for record in records[split]]


def tiny_e1_config(
    base_model: str | Path,
    *,
    seed: int = SEED,
    epochs: int = 3,
    max_length: int = 64,
    device: str = "cpu",
) -> dict[str, Any]:
    from e1.config import build_config

    config = build_config(seed, epochs=epochs, model_name=str(base_model))
    config["training"].update(
        {
            "max_length": max_length,
            "micro_batch_size": 2,
            "gradient_accumulation_steps": 2,
            "effective_batch_size": 4,
            "eval_batch_size": 3,
            "use_amp": False,
            "device": device,
        }
    )
    config["latency"]["warmup_calls"] = 2
    return config


def prepare_tiny_e1_dataset(
    tmp_path: Path,
    *,
    epochs: int = 3,
    max_length: int = 64,
    extra_tokens=(),
) -> dict[str, Any]:
    processed_dir, manifest = prepare_synthetic_processed(tmp_path)
    texts = synthetic_texts(processed_dir)
    base_dir, tokenizer = build_tiny_base_model_dir(
        tmp_path / "base_model", texts=texts, extra_tokens=extra_tokens
    )
    config = tiny_e1_config(
        base_dir, epochs=epochs, max_length=max_length, device="cpu"
    )
    return {
        "processed_dir": processed_dir,
        "manifest": manifest,
        "base_model_dir": base_dir,
        "tokenizer": tokenizer,
        "config": config,
    }


def _rewrite_split(processed_dir: Path, split: str, records: list[dict[str, Any]]) -> None:
    path = processed_dir / f"{split}.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )
    manifest_path = processed_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data = path.read_bytes()
    manifest["files"][f"{split}.jsonl"] = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "lines": data.count(b"\n"),
    }
    if split in manifest.get("splits", {}):
        manifest["splits"][split]["processed_count"] = data.count(b"\n")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def mutate_test_labels(processed_dir: Path, destination: Path) -> Path:
    """Copy processed data and mutate only test gold intent/entity labels."""
    from risawoz.labels import INTENT_LABELS

    shutil.copytree(processed_dir, destination)
    records = read_split_records(destination)["test"]
    for record in records:
        flipped = [1 - int(value) for value in record["intent_multi_hot"]]
        labels = [
            label for label, bit in zip(INTENT_LABELS, flipped, strict=True) if bit
        ]
        record["intent_multi_hot"] = flipped
        record["intent_labels"] = labels
        record["intent_loss_mask"] = not labels
        record["entities"] = []
        record["char_labels"] = ["O"] * len(record["utterance"])
        record["slot_all_o"] = True
    _rewrite_split(destination, "test", records)
    return destination


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def run_tiny_e1(
    tmp_path: Path,
    dataset: dict[str, Any],
    *,
    name: str = "project",
    processed_dir: Path | None = None,
    report_path: Path | None = None,
    invocation: str = "python experiments/nlp/run_e1.py --tiny-test",
):
    from e1.experiment import run_e1_experiment

    project_root = tmp_path / name
    project_root.mkdir(parents=True, exist_ok=True)
    output_dir = project_root / "artifacts" / "experiments" / "nlp" / "e1"
    model_dir = project_root / "artifacts" / "models" / "nlp" / "e1"
    result = run_e1_experiment(
        processed_dir or dataset["processed_dir"],
        output_dir,
        model_dir=model_dir,
        seed=SEED,
        config=dataset["config"],
        project_root=project_root,
        invocation=invocation,
        created_at=FIXED_TIME,
        report_path=report_path,
    )
    return project_root, output_dir, model_dir, result


def append_overlong_records(
    processed_dir: Path,
    destination: Path,
    *,
    max_length: int,
    splits=("train", "dev", "test"),
) -> Path:
    """Copy processed data and append one valid overlong record per selected split."""
    from risawoz.labels import INTENT_LABELS

    shutil.copytree(processed_dir, destination)
    all_records = read_split_records(destination)
    for split in splits:
        records = all_records[split]
        base = copy.deepcopy(records[-1])
        utterance = "上海到北京" * (max_length + 10) + "票价多少？"
        dialogue_id = f"{split}_overlong###0"
        base.update(
            {
                "sample_id": f"{split}:overlong:0",
                "dialogue_id": dialogue_id,
                "turn_id": 0,
                "utterance": utterance,
                "history": [],
                "history_ref": {
                    "split": split,
                    "dialogue_id": dialogue_id,
                    "before_turn_id": 0,
                    "message_count": 0,
                },
                "user_actions": [["Request", "火车", "票价", ""]],
                "nlu_actions": [["Request", "火车", "票价", ""]],
                "intent_labels": ["REQUEST_PRICE"],
                "intent_multi_hot": [
                    1 if label == "REQUEST_PRICE" else 0 for label in INTENT_LABELS
                ],
                "intent_loss_mask": False,
                "entities": [],
                "char_labels": ["O"] * len(utterance),
                "slot_all_o": True,
                "unknown_actions": [],
                "non_train_actions": [],
            }
        )
        records.append(base)
        _rewrite_split(destination, split, records)
    return destination
