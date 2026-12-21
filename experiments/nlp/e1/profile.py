"""E1 实验画像：把 E1 当前句输入策略接入共享的联合训练/评估执行路径。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import torch
from e0.data import model_input_utterance

from e1.config import (
    DEFAULT_BASE_MODEL,
    DEFAULT_SEED,
    EXPERIMENT_GROUP,
    EXPERIMENT_ID,
    MODEL_VERSION,
    build_config,
)
from e1.encoding import prepare_split_encoding
from e1.inference import measure_latency, predict_utterances

EXPERIMENT_KEY = "e1"
ARTIFACT_FILES = (
    "config.json",
    "dev_selection.json",
    "training_history.json",
    "metrics.json",
    "dev_metrics.json",
    "predictions_dev.jsonl",
    "predictions_test.jsonl",
    "error_cases.jsonl",
    "error_cases_dev.jsonl",
    "quarantine.jsonl",
    "alignment_issues.json",
    "verification.json",
    "experiment_run.json",
)
TRAINING_ARTIFACT_FILES = tuple(
    name for name in ARTIFACT_FILES if name != "verification.json"
)


class E1Profile:
    experiment_key = EXPERIMENT_KEY
    experiment_id = EXPERIMENT_ID
    experiment_group = EXPERIMENT_GROUP
    name = "E1"
    model_version = MODEL_VERSION
    description = "E1 MacBERT 当前句共享编码器联合意图多标签与 BIO 槽位填充"
    artifact_files = ARTIFACT_FILES
    training_artifact_files = TRAINING_ARTIFACT_FILES

    def build_config(
        self,
        seed: int = DEFAULT_SEED,
        *,
        epochs: int,
        model_name: str = DEFAULT_BASE_MODEL,
    ) -> dict[str, Any]:
        return build_config(seed, epochs=epochs, model_name=model_name)

    def encode_split(
        self,
        records: Sequence[dict[str, Any]],
        tokenizer: Any,
        max_length: int,
        split: str,
    ) -> dict[str, Any]:
        return prepare_split_encoding(records, tokenizer, max_length, split=split)

    def make_dev_predictor(
        self,
        dev_records: Sequence[dict[str, Any]],
        tokenizer: Any,
        config: dict[str, Any],
        device: torch.device,
    ):
        utterances = [model_input_utterance(record) for record in dev_records]
        max_length = int(config["training"]["max_length"])
        batch_size = int(config["training"].get("eval_batch_size", 32))

        def predict(model: torch.nn.Module, thresholds: dict[str, float]):
            return predict_utterances(
                utterances,
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                max_length=max_length,
                device=device,
                batch_size=batch_size,
            )

        return predict

    def predict_split(
        self,
        records: Sequence[dict[str, Any]],
        tokenizer: Any,
        config: dict[str, Any],
        model: torch.nn.Module,
        thresholds: dict[str, float],
        device: torch.device,
    ) -> list[dict[str, Any]]:
        utterances = [model_input_utterance(record) for record in records]
        return predict_utterances(
            utterances,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=int(config["training"]["max_length"]),
            device=device,
            batch_size=int(config["training"].get("eval_batch_size", 32)),
        )

    def measure_latency(
        self,
        test_records: Sequence[dict[str, Any]],
        train_records: Sequence[dict[str, Any]],
        train_encoding: dict[str, Any],
        tokenizer: Any,
        config: dict[str, Any],
        *,
        model: torch.nn.Module,
        thresholds: dict[str, float],
        device: torch.device,
    ) -> dict[str, Any]:
        warmup_texts = [model_input_utterance(record) for record in train_records]
        return measure_latency(
            test_records,
            warmup_texts,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=int(config["training"]["max_length"]),
            device=device,
            warmup_calls=int(config["latency"]["warmup_calls"]),
            boundary=str(config["latency"]["boundary"]),
            timer_name=str(config["latency"]["timer"]),
        )

    def decorate_predictions(
        self,
        enriched: list[dict[str, Any]],
        raw_predictions: Sequence[dict[str, Any]],
        split: str,
    ) -> list[dict[str, Any]]:
        return enriched

    def decorate_error_cases(
        self,
        error_cases: list[dict[str, Any]],
        raw_predictions: Sequence[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return error_cases

    def context_trimming_summary(
        self,
        *,
        train_records: Sequence[dict[str, Any]],
        train_encoding: dict[str, Any],
        dev_predictions: Sequence[dict[str, Any]],
        test_predictions: Sequence[dict[str, Any]],
        config: dict[str, Any],
    ) -> dict[str, Any] | None:
        return None

    def model_metadata_extras(self, config: dict[str, Any]) -> dict[str, Any]:
        return {}

    def extra_artifacts(self, train_encoding: dict[str, Any]) -> dict[str, Any]:
        return {}

    def write_report(self, output_dir: str | Path, report_path: str | Path) -> Path:
        from e1.report import write_e1_report

        return write_e1_report(output_dir, report_path)


__all__ = [
    "ARTIFACT_FILES",
    "TRAINING_ARTIFACT_FILES",
    "E1Profile",
]
