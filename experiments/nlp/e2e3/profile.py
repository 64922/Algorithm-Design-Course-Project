"""E2/E3 实验画像：接入共享联合训练/评估执行路径，仅替换上下文输入策略与延迟口径。"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

import torch
from e1.profile import ARTIFACT_FILES as E1_ARTIFACT_FILES

from e2e3.config import EXPERIMENT_SPECS, build_context_config, normalize_experiment
from e2e3.context import (
    E3_TRAINING_SOURCE,
    build_e2_context,
    build_e3_training_contexts,
)
from e2e3.encoding import prepare_context_split
from e2e3.inference import (
    measure_e2_latency,
    measure_e3_latency,
    predict_e2_records,
    predict_e3_records,
)

_CONTEXT_TRACE_FIELDS = (
    "context_source",
    "context_text",
    "context_used",
    "context_trimmed",
    "used_pair",
    "context_info",
    "input_token_count",
)
_E3_STATE_FIELDS = ("state_before", "state_after")


def _artifact_files(experiment: str) -> tuple[str, ...]:
    if experiment == "e3":
        files = list(E1_ARTIFACT_FILES)
        index = files.index("verification.json")
        files.insert(index, "training_context_sources.jsonl")
        return tuple(files)
    return tuple(E1_ARTIFACT_FILES)


class ContextProfile:
    experiment_group = "nlp"

    def __init__(self, experiment: str):
        self.experiment = normalize_experiment(experiment)
        spec = EXPERIMENT_SPECS[self.experiment]
        self.experiment_key = self.experiment
        self.experiment_id = spec["experiment_id"]
        self.name = spec["name"]
        self.model_version = spec["model_version"]
        if self.experiment == "e2":
            self.description = (
                "E2 MacBERT 上一轮系统回复与当前句句对（首轮仅当前句）联合意图与 BIO 槽位"
            )
        else:
            self.description = (
                "E3 MacBERT 预测历史状态摘要与当前句句对（先预测后更新、每对话重置）"
                "联合意图与 BIO 槽位"
            )
        self.artifact_files = _artifact_files(self.experiment)
        self.training_artifact_files = tuple(
            name for name in self.artifact_files if name != "verification.json"
        )

    def build_config(
        self,
        seed: int = 20261220,
        *,
        epochs: int,
        model_name: str = "hfl/chinese-macbert-base",
    ) -> dict[str, Any]:
        return build_context_config(
            self.experiment, seed, epochs=epochs, model_name=model_name
        )

    def encode_split(
        self,
        records: Sequence[dict[str, Any]],
        tokenizer: Any,
        max_length: int,
        split: str,
    ) -> dict[str, Any]:
        if self.experiment == "e2":
            return prepare_context_split(
                records,
                tokenizer,
                max_length,
                split=split,
                context_resolver=build_e2_context,
            )
        if split == "train":
            contexts = build_e3_training_contexts(records)
            summaries = contexts["summaries"]

            def train_resolver(record: dict[str, Any]) -> dict[str, Any]:
                sample_id = record.get("sample_id")
                summary = summaries.get(sample_id)
                if summary is None:
                    return {
                        "context_text": None,
                        "context_source": "none_no_prior_target_turn",
                    }
                return {
                    "context_text": summary,
                    "context_source": E3_TRAINING_SOURCE,
                }

            prepared = prepare_context_split(
                records,
                tokenizer,
                max_length,
                split=split,
                context_resolver=train_resolver,
            )
            prepared["training_context_sources"] = contexts["provenance"]
            return prepared

        # dev/test 的真实句对依赖模型逐轮预测状态；这里仅用当前句做隔离/对齐分析。
        def analysis_resolver(_record: dict[str, Any]) -> dict[str, Any]:
            return {
                "context_text": None,
                "context_source": "analysis_utterance_only_for_quarantine_alignment",
            }

        return prepare_context_split(
            records,
            tokenizer,
            max_length,
            split=split,
            context_resolver=analysis_resolver,
        )

    def make_dev_predictor(
        self,
        dev_records: Sequence[dict[str, Any]],
        tokenizer: Any,
        config: dict[str, Any],
        device: torch.device,
    ):
        max_length = int(config["training"]["max_length"])
        batch_size = int(config["training"].get("eval_batch_size", 32))

        def predict(model: torch.nn.Module, thresholds: dict[str, float]):
            if self.experiment == "e2":
                return predict_e2_records(
                    dev_records,
                    model=model,
                    tokenizer=tokenizer,
                    thresholds=thresholds,
                    max_length=max_length,
                    device=device,
                    batch_size=batch_size,
                )
            return predict_e3_records(
                dev_records,
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                max_length=max_length,
                device=device,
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
        max_length = int(config["training"]["max_length"])
        batch_size = int(config["training"].get("eval_batch_size", 32))
        if self.experiment == "e2":
            return predict_e2_records(
                records,
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                max_length=max_length,
                device=device,
                batch_size=batch_size,
            )
        return predict_e3_records(
            records,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=device,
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
        max_length = int(config["training"]["max_length"])
        warmup_calls = int(config["latency"]["warmup_calls"])
        boundary = str(config["latency"]["boundary"])
        timer_name = str(config["latency"]["timer"])
        if self.experiment == "e2":
            return measure_e2_latency(
                test_records,
                train_records,
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                max_length=max_length,
                device=device,
                warmup_calls=warmup_calls,
                boundary=boundary,
                timer_name=timer_name,
            )
        trace_map = {
            trace["sample_id"]: trace.get("context_text_original")
            for trace in train_encoding.get("context_traces", [])
        }
        warmup_inputs = [
            (record, trace_map.get(record.get("sample_id"))) for record in train_records
        ]
        return measure_e3_latency(
            test_records,
            warmup_inputs,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=device,
            warmup_calls=warmup_calls,
            boundary=boundary,
            timer_name=timer_name,
        )

    def decorate_predictions(
        self,
        enriched: list[dict[str, Any]],
        raw_predictions: Sequence[dict[str, Any]],
        split: str,
    ) -> list[dict[str, Any]]:
        if len(enriched) != len(raw_predictions):
            raise ValueError("enriched/raw prediction count mismatch")
        extra_fields = list(_CONTEXT_TRACE_FIELDS)
        if self.experiment == "e2":
            extra_fields.append("previous_system_turn_id")
        else:
            extra_fields.extend(_E3_STATE_FIELDS)
        for row, raw in zip(enriched, raw_predictions, strict=True):
            raw["sample_id"] = row.get("sample_id")
            for field in extra_fields:
                if field in raw:
                    row[field] = copy.deepcopy(raw[field])
        return enriched

    def decorate_error_cases(
        self,
        error_cases: list[dict[str, Any]],
        raw_predictions: Sequence[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        by_id = {
            row.get("sample_id"): row
            for row in raw_predictions
            if row.get("sample_id") is not None
        }
        for case in error_cases:
            sample_id = case.get("sample_id")
            raw = by_id.get(sample_id)
            if raw is not None:
                for field in _CONTEXT_TRACE_FIELDS:
                    if field in raw:
                        case[field] = copy.deepcopy(raw[field])
                if self.experiment == "e3":
                    for field in _E3_STATE_FIELDS:
                        if field in raw:
                            case[field] = copy.deepcopy(raw[field])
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
        evaluated_ids = {record.get("sample_id") for record in train_records}
        train_rows = [
            trace
            for trace in train_encoding.get("context_traces", [])
            if trace.get("sample_id") in evaluated_ids
        ]

        def _info_value(row: dict[str, Any], key: str) -> int:
            info = row.get("context_info")
            if isinstance(info, dict) and key in info:
                return int(info.get(key) or 0)
            return int(row.get(key) or 0)

        def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
            total = len(rows)
            paired = sum(1 for row in rows if row.get("used_pair"))
            trimmed = sum(1 for row in rows if row.get("context_trimmed"))
            original_tokens = [
                _info_value(row, "original_context_token_count") for row in rows
            ]
            kept_tokens = [_info_value(row, "kept_context_token_count") for row in rows]
            max_context_budget = [
                _info_value(row, "max_context_tokens") for row in rows
            ]
            return {
                "evaluated_samples": total,
                "context_pair_samples": paired,
                "single_input_samples": total - paired,
                "trimmed_context_samples": trimmed,
                "original_context_tokens_max": max(original_tokens, default=0),
                "kept_context_tokens_min": min(kept_tokens, default=0),
                "context_token_budget_min": min(max_context_budget, default=0),
            }

        return {
            "policy": config["input_policy"]["context_cropping"],
            "note": (
                "统计基于各划分参与训练/评测的样本；train 为训练句对（E3 为 teacher forcing "
                "真值先验摘要），dev/test 为按对话回放的预测输入（E3 为预测历史摘要）。"
            ),
            "splits": {
                "train": summarize(train_rows),
                "dev": summarize(dev_predictions),
                "test": summarize(test_predictions),
            },
        }

    def model_metadata_extras(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "input_policy": copy.deepcopy(config["input_policy"]),
            "context_policy": copy.deepcopy(config["context_policy"]),
        }

    def extra_artifacts(self, train_encoding: dict[str, Any]) -> dict[str, Any]:
        if self.experiment == "e3" and "training_context_sources" in train_encoding:
            return {
                "training_context_sources.jsonl": train_encoding[
                    "training_context_sources"
                ]
            }
        return {}


__all__ = ["ContextProfile"]
