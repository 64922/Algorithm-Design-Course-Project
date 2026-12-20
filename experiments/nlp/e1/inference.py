"""Current-utterance E1 inference, decoding, and single-sample latency measurement."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import torch
from e0.data import model_input_utterance
from e0.metrics import latency_stats
from risawoz.labels import INTENT_LABELS

from e1.encoding import (
    OverlongUtteranceError,
    decode_slot_predictions,
    pad_batch_inputs,
    tokenize_text,
)
from e1.model import normalize_thresholds


def predict_utterances(
    utterances: Sequence[str],
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: str | torch.device,
    batch_size: int = 32,
) -> list[dict[str, Any]]:
    """Predict intent and slots from current utterances only (no labels/history/groups)."""
    texts = list(utterances)
    if not texts:
        return []
    threshold_map = normalize_thresholds(thresholds)
    resolved_device = torch.device(device)
    model.eval()
    model.to(resolved_device)
    pad_token_id = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else 0
    predictions: list[dict[str, Any]] = []
    for start in range(0, len(texts), max(1, int(batch_size))):
        batch_texts = texts[start : start + max(1, int(batch_size))]
        tokenized = [
            tokenize_text(text, tokenizer, max_length) for text in batch_texts
        ]
        for tokenized_text in tokenized:
            if tokenized_text.overlong:
                raise OverlongUtteranceError(
                    tokenized_text.token_length, tokenized_text.max_length
                )
        tensors = pad_batch_inputs(
            [item.input_ids for item in tokenized],
            [item.attention_mask for item in tokenized],
            [item.token_type_ids for item in tokenized],
            pad_token_id=int(pad_token_id),
            device=resolved_device,
        )
        with torch.no_grad():
            outputs = model(
                input_ids=tensors["input_ids"],
                attention_mask=tensors["attention_mask"],
                token_type_ids=tensors["token_type_ids"],
            )
            intent_probabilities = (
                torch.sigmoid(outputs["intent_logits"].float()).cpu().tolist()
            )
            slot_label_ids = outputs["slot_logits"].argmax(dim=-1).cpu().tolist()
        for row_index, (text, tokenized_text) in enumerate(
            zip(batch_texts, tokenized, strict=True)
        ):
            row_probabilities = intent_probabilities[row_index]
            probability_map = {
                label: float(row_probabilities[column])
                for column, label in enumerate(INTENT_LABELS)
            }
            predicted_multi_hot = [
                1 if probability_map[label] >= threshold_map[label] else 0
                for label in INTENT_LABELS
            ]
            predicted_labels = [
                label
                for label, bit in zip(INTENT_LABELS, predicted_multi_hot, strict=True)
                if bit
            ]
            entities, char_labels = decode_slot_predictions(
                text,
                tokenized_text.offsets,
                tokenized_text.special_tokens_mask,
                slot_label_ids[row_index][: tokenized_text.token_length],
            )
            predictions.append(
                {
                    "utterance": text,
                    "predicted_intent_labels": predicted_labels,
                    "predicted_intent_multi_hot": predicted_multi_hot,
                    "intent_probabilities": probability_map,
                    "intent_thresholds": dict(threshold_map),
                    "predicted_entities": entities,
                    "predicted_char_labels": char_labels,
                    "input_token_count": tokenized_text.token_length,
                }
            )
    return predictions


def _predict_single_for_timing(
    utterance: str,
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: torch.device,
) -> None:
    _predictions = predict_utterances(
        [utterance],
        model=model,
        tokenizer=tokenizer,
        thresholds=thresholds,
        max_length=max_length,
        device=device,
        batch_size=1,
    )


def measure_latency(
    test_records: Sequence[dict[str, Any]],
    warmup_texts: Sequence[str],
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: str | torch.device,
    warmup_calls: int,
    boundary: str,
    timer_name: str = "time.perf_counter",
) -> dict[str, Any]:
    """Measure per-sample tokenizer+forward+decode latency after warm-up."""
    resolved_device = torch.device(device)
    cuda_device = resolved_device.type == "cuda"
    warmup_used = 0
    for text in list(warmup_texts)[: max(0, int(warmup_calls))]:
        _predict_single_for_timing(
            text,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=resolved_device,
        )
        warmup_used += 1
    measurements: list[float] = []
    for record in test_records:
        utterance = model_input_utterance(record)
        if cuda_device:
            torch.cuda.synchronize(resolved_device)
        start = time.perf_counter()
        _predict_single_for_timing(
            utterance,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=resolved_device,
        )
        if cuda_device:
            torch.cuda.synchronize(resolved_device)
        measurements.append((time.perf_counter() - start) * 1000.0)
    stats = latency_stats(measurements, warmup_calls=warmup_used)
    stats.update(
        {
            "timer": timer_name,
            "boundary": boundary,
            "warmup_source": "train 前若干条当前句（不含测试标签）",
            "device": str(resolved_device),
            "gpu_used": cuda_device,
            "cuda_synchronized": cuda_device,
            "batch_size": 1,
            "precision": "fp32",
            "note": "仅本机单进程参考，不同机器与负载下延迟会变化",
        }
    )
    return stats
