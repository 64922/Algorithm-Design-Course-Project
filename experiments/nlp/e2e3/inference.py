"""E2/E3 推理与回放：复用 E1 共用前向/阈值/解码，E3 严格按对话顺序先预测后更新。"""

from __future__ import annotations

import copy
import time
from collections.abc import Sequence
from typing import Any

import torch
from e0.metrics import latency_stats
from e1.encoding import OverlongUtteranceError
from e1.inference import predict_tokenized_inputs
from risawoz.labels import build_model_input

from e2e3.context import (
    E3_INFERENCE_SOURCE_NONE,
    E3_INFERENCE_SOURCE_PREDICTED,
    build_e2_context,
    build_e3_input_summary,
    initial_e3_state,
    update_e3_state,
)
from e2e3.encoding import PreparedContextPair, prepare_context_pair


def _context_fields(prepared: PreparedContextPair, context_text: str | None) -> dict[str, Any]:
    return {
        "context_text": context_text,
        "context_used": prepared.context_used,
        "context_trimmed": prepared.context_trimmed,
        "used_pair": prepared.used_pair,
        "context_info": copy.deepcopy(prepared.context_info),
    }


def _prepare_or_raise(
    context_text: str | None, utterance: str, tokenizer: Any, max_length: int
) -> PreparedContextPair:
    prepared = prepare_context_pair(context_text, utterance, tokenizer, max_length)
    if prepared.overlong:
        raise OverlongUtteranceError(prepared.tokenized.token_length, max_length)
    return prepared


def predict_e2_records(
    records: Sequence[dict[str, Any]],
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: str | torch.device,
    batch_size: int = 32,
) -> list[dict[str, Any]]:
    """E2：上一轮系统回复与当前句句对；首轮仅当前句。"""
    record_list = list(records)
    if not record_list:
        return []
    inputs = []
    metadata = []
    for record in record_list:
        utterance = build_model_input(record)["utterance"]
        context = build_e2_context(record)
        prepared = _prepare_or_raise(
            context["context_text"], utterance, tokenizer, max_length
        )
        inputs.append((utterance, prepared.tokenized))
        metadata.append((context, prepared))
    predictions = predict_tokenized_inputs(
        inputs,
        model=model,
        tokenizer=tokenizer,
        thresholds=thresholds,
        device=device,
        batch_size=batch_size,
    )
    for prediction, (context, prepared) in zip(predictions, metadata, strict=True):
        prediction["context_source"] = context["context_source"]
        prediction.update(_context_fields(prepared, context["context_text"]))
        prediction["previous_system_turn_id"] = context["previous_system_turn_id"]
    return predictions


def _dialogue_groups(
    records: Sequence[dict[str, Any]],
) -> list[list[tuple[int, dict[str, Any]]]]:
    dialogue_order: list[str] = []
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, record in enumerate(records):
        dialogue_id = str(record["dialogue_id"])
        if dialogue_id not in grouped:
            grouped[dialogue_id] = []
            dialogue_order.append(dialogue_id)
        grouped[dialogue_id].append((index, record))
    return [
        sorted(grouped[dialogue_id], key=lambda item: int(item[1]["turn_id"]))
        for dialogue_id in dialogue_order
    ]


def predict_e3_records(
    records: Sequence[dict[str, Any]],
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: str | torch.device,
) -> list[dict[str, Any]]:
    """E3：按对话顺序回放，先用此前预测状态摘要预测本轮，再用本轮预测实体更新状态。

    每个对话独立重置状态；输入只来自此前预测状态，不读取任何历史真值标签。
    """
    record_list = list(records)
    if not record_list:
        return []
    results: list[dict[str, Any] | None] = [None] * len(record_list)
    for turns in _dialogue_groups(record_list):
        state = initial_e3_state()
        for original_index, record in turns:
            utterance = build_model_input(record)["utterance"]
            summary = build_e3_input_summary(state)
            source = (
                E3_INFERENCE_SOURCE_PREDICTED
                if summary is not None
                else E3_INFERENCE_SOURCE_NONE
            )
            prepared = _prepare_or_raise(summary, utterance, tokenizer, max_length)
            prediction = predict_tokenized_inputs(
                [(utterance, prepared.tokenized)],
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                device=device,
                batch_size=1,
            )[0]
            prediction["context_source"] = source
            prediction.update(_context_fields(prepared, summary))
            prediction["state_before"] = copy.deepcopy(state)
            state = update_e3_state(state, prediction["predicted_entities"])
            prediction["state_after"] = copy.deepcopy(state)
            results[original_index] = prediction
    return [row for row in results if row is not None]


def _predict_e2_single(
    record: dict[str, Any],
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    thresholds: dict[str, float] | Sequence[float],
    max_length: int,
    device: torch.device,
) -> None:
    utterance = build_model_input(record)["utterance"]
    context = build_e2_context(record)
    prepared = _prepare_or_raise(
        context["context_text"], utterance, tokenizer, max_length
    )
    predict_tokenized_inputs(
        [(utterance, prepared.tokenized)],
        model=model,
        tokenizer=tokenizer,
        thresholds=thresholds,
        device=device,
        batch_size=1,
    )


def _finalize_latency(
    measurements: Sequence[float],
    *,
    warmup_used: int,
    timer_name: str,
    boundary: str,
    warmup_source: str,
    device: torch.device,
) -> dict[str, Any]:
    cuda_device = device.type == "cuda"
    stats = latency_stats(measurements, warmup_calls=warmup_used)
    stats.update(
        {
            "timer": timer_name,
            "boundary": boundary,
            "warmup_source": warmup_source,
            "device": str(device),
            "gpu_used": cuda_device,
            "cuda_synchronized": cuda_device,
            "batch_size": 1,
            "precision": "fp32",
            "note": "仅本机单进程参考，不同机器与负载下延迟会变化",
        }
    )
    return stats


def measure_e2_latency(
    test_records: Sequence[dict[str, Any]],
    warmup_records: Sequence[dict[str, Any]],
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
    """预热后测量 E2 单样本：上下文构造/裁剪 + 分词 + 前向 + 解码。"""
    resolved_device = torch.device(device)
    cuda_device = resolved_device.type == "cuda"
    warmup_used = 0
    for record in list(warmup_records)[: max(0, int(warmup_calls))]:
        _predict_e2_single(
            record,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=resolved_device,
        )
        warmup_used += 1
    measurements: list[float] = []
    for record in test_records:
        if cuda_device:
            torch.cuda.synchronize(resolved_device)
        start = time.perf_counter()
        _predict_e2_single(
            record,
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            max_length=max_length,
            device=resolved_device,
        )
        if cuda_device:
            torch.cuda.synchronize(resolved_device)
        measurements.append((time.perf_counter() - start) * 1000.0)
    return _finalize_latency(
        measurements,
        warmup_used=warmup_used,
        timer_name=timer_name,
        boundary=boundary,
        warmup_source="train 前若干条样本（不含测试标签）",
        device=resolved_device,
    )


def measure_e3_latency(
    test_records: Sequence[dict[str, Any]],
    warmup_inputs: Sequence[tuple[dict[str, Any], str | None]],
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
    """预热后按对话顺序回放测量 E3 单轮：摘要构造 + 裁剪/分词 + 前向 + 解码 + 状态更新。"""
    resolved_device = torch.device(device)
    cuda_device = resolved_device.type == "cuda"
    warmup_used = 0
    for record, summary in list(warmup_inputs)[: max(0, int(warmup_calls))]:
        utterance = build_model_input(record)["utterance"]
        prepared = _prepare_or_raise(summary, utterance, tokenizer, max_length)
        predict_tokenized_inputs(
            [(utterance, prepared.tokenized)],
            model=model,
            tokenizer=tokenizer,
            thresholds=thresholds,
            device=resolved_device,
            batch_size=1,
        )
        warmup_used += 1
    measurements: list[float] = []
    for turns in _dialogue_groups(test_records):
        state = initial_e3_state()
        for _original_index, record in turns:
            utterance = build_model_input(record)["utterance"]
            if cuda_device:
                torch.cuda.synchronize(resolved_device)
            start = time.perf_counter()
            summary = build_e3_input_summary(state)
            prepared = _prepare_or_raise(summary, utterance, tokenizer, max_length)
            prediction = predict_tokenized_inputs(
                [(utterance, prepared.tokenized)],
                model=model,
                tokenizer=tokenizer,
                thresholds=thresholds,
                device=resolved_device,
                batch_size=1,
            )[0]
            state = update_e3_state(state, prediction["predicted_entities"])
            if cuda_device:
                torch.cuda.synchronize(resolved_device)
            measurements.append((time.perf_counter() - start) * 1000.0)
    return _finalize_latency(
        measurements,
        warmup_used=warmup_used,
        timer_name=timer_name,
        boundary=boundary,
        warmup_source="train 前若干条训练摘要输入（不含测试标签）",
        device=resolved_device,
    )
