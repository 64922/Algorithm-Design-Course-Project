"""E1 训练循环、dev 阈值调整与最佳 checkpoint 选择。"""

from __future__ import annotations

import contextlib
import math
import random
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import torch
from e0.intent import select_thresholds
from e0.metrics import compute_entity_metrics, compute_intent_metrics
from risawoz.labels import INTENT_LABELS
from torch.utils.data import DataLoader, Dataset

from e1.encoding import EncodedSample
from e1.inference import predict_utterances
from e1.losses import IGNORE_INDEX, compute_joint_loss


def set_seed(seed: int) -> None:
    """设置 random/numpy/torch/cuda 随机种子与确定性 cuDNN 配置。"""
    seed = int(seed)
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False


class EncodedDataset(Dataset):
    def __init__(self, samples: Sequence[EncodedSample]):
        self.samples = list(samples)

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, index: int) -> EncodedSample:
        return self.samples[index]


def make_collate_fn(pad_token_id: int):
    """将变长编码样本补齐到微批次内最大长度。"""

    def collate(batch: Sequence[EncodedSample]) -> dict[str, torch.Tensor]:
        max_len = max(sample.token_length for sample in batch)
        input_ids: list[list[int]] = []
        attention_mask: list[list[int]] = []
        token_type_ids: list[list[int]] = []
        slot_labels: list[list[int]] = []
        for sample in batch:
            pad_len = max_len - sample.token_length
            input_ids.append(list(sample.input_ids) + [int(pad_token_id)] * pad_len)
            attention_mask.append(list(sample.attention_mask) + [0] * pad_len)
            token_type_ids.append(list(sample.token_type_ids) + [0] * pad_len)
            slot_labels.append(list(sample.slot_labels) + [IGNORE_INDEX] * pad_len)
        return {
            "input_ids": torch.tensor(input_ids, dtype=torch.long),
            "attention_mask": torch.tensor(attention_mask, dtype=torch.long),
            "token_type_ids": torch.tensor(token_type_ids, dtype=torch.long),
            "slot_labels": torch.tensor(slot_labels, dtype=torch.long),
            "intent_labels": torch.tensor(
                [sample.intent_multi_hot for sample in batch], dtype=torch.float32
            ),
            "intent_loss_mask": torch.tensor(
                [sample.intent_loss_mask for sample in batch], dtype=torch.bool
            ),
        }

    return collate


def select_best_trial_index(trials: Sequence[dict[str, Any]]) -> int:
    """按调优后宏平均 F1、实体 micro F1、完全匹配率、更小 epoch 选择最佳 dev 轮次。"""
    if not trials:
        raise ValueError("no dev selection trials available")
    return max(
        range(len(trials)),
        key=lambda index: (
            float(trials[index]["dev_metrics_tuned"]["intent_macro_f1"]),
            float(trials[index]["dev_metrics_tuned"]["entity_strict_micro_f1"]),
            float(trials[index]["dev_metrics_tuned"]["intent_exact_match_rate"]),
            -int(trials[index]["epoch"]),
        ),
    )


def _intent_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "sample_count": metrics["sample_count"],
        "macro_f1": metrics["macro_f1"],
        "micro_f1": metrics["micro_f1"],
        "exact_match_count": metrics["exact_match_count"],
        "exact_match_rate": metrics["exact_match_rate"],
    }


def evaluate_dev_trial(
    dev_records: Sequence[dict[str, Any]],
    predictions: Sequence[dict[str, Any]],
    threshold_grid: Sequence[float],
) -> dict[str, Any]:
    """调整各标签阈值并计算单轮 dev 指标（仅使用 dev）。"""
    if len(dev_records) != len(predictions):
        raise ValueError("dev record and prediction counts must match")
    unmasked_indices = [
        index
        for index, record in enumerate(dev_records)
        if not bool(record.get("intent_loss_mask", False))
    ]
    gold_unmasked = [
        [int(value) for value in dev_records[index]["intent_multi_hot"]]
        for index in unmasked_indices
    ]
    if predictions:
        probabilities = np.asarray(
            [
                [float(row["intent_probabilities"][label]) for label in INTENT_LABELS]
                for row in predictions
            ],
            dtype=float,
        )
    else:
        probabilities = np.zeros((0, len(INTENT_LABELS)), dtype=float)
    probs_unmasked = (
        probabilities[unmasked_indices]
        if unmasked_indices
        else np.zeros((0, len(INTENT_LABELS)), dtype=float)
    )
    gold_matrix = (
        np.asarray(gold_unmasked, dtype=int)
        if gold_unmasked
        else np.zeros((0, len(INTENT_LABELS)), dtype=int)
    )
    threshold_result = select_thresholds(
        gold_matrix,
        probs_unmasked,
        threshold_grid=threshold_grid,
        label_names=INTENT_LABELS,
    )
    thresholds = [float(value) for value in threshold_result["thresholds"]]
    tuned_rows = [
        [
            1 if float(probs_unmasked[row, column]) >= thresholds[column] else 0
            for column in range(len(INTENT_LABELS))
        ]
        for row in range(len(unmasked_indices))
    ]
    untuned_rows = [
        [
            1 if float(probs_unmasked[row, column]) >= 0.5 else 0
            for column in range(len(INTENT_LABELS))
        ]
        for row in range(len(unmasked_indices))
    ]
    tuned_intent = compute_intent_metrics(gold_unmasked, tuned_rows)
    untuned_intent = compute_intent_metrics(gold_unmasked, untuned_rows)
    gold_entities = [list(record["entities"]) for record in dev_records]
    pred_entities = [list(prediction["predicted_entities"]) for prediction in predictions]
    entity_metrics = compute_entity_metrics(gold_entities, pred_entities)
    masked_count = sum(
        1 for record in dev_records if bool(record.get("intent_loss_mask", False))
    )
    summary = {
        "sample_count": len(dev_records),
        "intent_eval_sample_count": tuned_intent["sample_count"],
        "intent_excluded_masked_count": masked_count,
        "intent_macro_f1": tuned_intent["macro_f1"],
        "intent_micro_f1": tuned_intent["micro_f1"],
        "intent_exact_match_rate": tuned_intent["exact_match_rate"],
        "intent_exact_match_count": tuned_intent["exact_match_count"],
        "entity_strict_micro_f1": entity_metrics["micro_f1"],
        "entity_strict_macro_f1": entity_metrics["macro_f1"],
        "intent_untuned_at_0_5": _intent_summary(untuned_intent),
    }
    return {
        "selected_thresholds": {
            label: value for label, value in zip(INTENT_LABELS, thresholds, strict=True)
        },
        "threshold_selection": threshold_result["labels"],
        "metrics": summary,
    }


def _autocast_context(use_amp: bool):
    if not use_amp:
        return contextlib.nullcontext()
    return torch.amp.autocast(device_type="cuda", dtype=torch.float16)


def train_joint_model(
    *,
    model: torch.nn.Module,
    tokenizer: Any,
    train_samples: Sequence[EncodedSample],
    dev_records: Sequence[dict[str, Any]],
    dev_utterances: Sequence[str] | None = None,
    dev_predictor: Callable[[torch.nn.Module, dict[str, float]], list[dict[str, Any]]]
    | None = None,
    config: dict[str, Any],
    device: torch.device,
    seed: int,
) -> dict[str, Any]:
    """在 train 上训练，每轮在 dev 上评估/调阈值/选模，并恢复最佳权重。"""
    if not train_samples:
        raise ValueError("no train samples available after overlong quarantine")
    training_cfg = config["training"]
    selection_cfg = config["selection"]
    micro_batch_size = int(training_cfg["micro_batch_size"])
    grad_accum = int(training_cfg["gradient_accumulation_steps"])
    epochs = int(training_cfg["epochs"])
    eval_batch_size = int(training_cfg.get("eval_batch_size", 32))
    max_length = int(training_cfg["max_length"])
    threshold_grid = list(selection_cfg["threshold_grid"])
    optimizer_cfg = training_cfg["optimizer"]

    model.to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=float(optimizer_cfg["lr"]),
        weight_decay=float(optimizer_cfg["weight_decay"]),
        betas=tuple(float(value) for value in optimizer_cfg.get("betas", [0.9, 0.999])),
        eps=float(optimizer_cfg.get("eps", 1e-8)),
    )
    pad_token_id = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else 0
    generator = torch.Generator()
    generator.manual_seed(int(seed))
    loader = DataLoader(
        EncodedDataset(train_samples),
        batch_size=micro_batch_size,
        shuffle=True,
        num_workers=0,
        generator=generator,
        collate_fn=make_collate_fn(int(pad_token_id)),
        drop_last=False,
    )
    use_amp = bool(training_cfg.get("use_amp", True)) and device.type == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=True) if use_amp else None
    base_thresholds = {label: 0.5 for label in INTENT_LABELS}

    trials: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    best_state: dict[str, torch.Tensor] | None = None
    best_epoch: int | None = None
    best_rank: tuple[float, float, float, int] | None = None

    for epoch in range(1, epochs + 1):
        model.train()
        if device.type == "cuda":
            torch.cuda.synchronize(device)
            torch.cuda.reset_peak_memory_stats(device)
        epoch_start = time.perf_counter()
        optimizer.zero_grad(set_to_none=True)
        acc_total = torch.zeros((), device=device)
        acc_intent = torch.zeros((), device=device)
        acc_slot = torch.zeros((), device=device)
        seen_samples = 0
        optimizer_steps = 0
        pending_micro_batches = 0
        num_batches = len(loader)
        for batch_index, raw_batch in enumerate(loader):
            batch = {key: value.to(device) for key, value in raw_batch.items()}
            with _autocast_context(use_amp):
                outputs = model(
                    input_ids=batch["input_ids"],
                    attention_mask=batch["attention_mask"],
                    token_type_ids=batch["token_type_ids"],
                )
                losses = compute_joint_loss(
                    outputs["intent_logits"],
                    outputs["slot_logits"],
                    batch["intent_labels"],
                    batch["intent_loss_mask"],
                    batch["slot_labels"],
                )
            loss = losses["loss"]
            scaled_loss = loss / grad_accum
            if scaler is not None:
                scaler.scale(scaled_loss).backward()
            else:
                scaled_loss.backward()
            batch_size = int(batch["input_ids"].shape[0])
            seen_samples += batch_size
            acc_total = acc_total + losses["loss"].detach().float() * batch_size
            acc_intent = acc_intent + losses["intent_loss"].detach().float() * batch_size
            acc_slot = acc_slot + losses["slot_loss"].detach().float() * batch_size
            pending_micro_batches += 1
            is_last_batch = batch_index == num_batches - 1
            if pending_micro_batches == grad_accum or is_last_batch:
                if scaler is not None:
                    scaler.step(optimizer)
                    scaler.update()
                else:
                    optimizer.step()
                optimizer.zero_grad(set_to_none=True)
                optimizer_steps += 1
                pending_micro_batches = 0
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        epoch_seconds = time.perf_counter() - epoch_start
        peak_mb = (
            round(torch.cuda.max_memory_allocated(device) / (1024 * 1024), 3)
            if device.type == "cuda"
            else None
        )
        divisor = float(max(seen_samples, 1))
        loss_total = float((acc_total / divisor).item())
        loss_intent = float((acc_intent / divisor).item())
        loss_slot = float((acc_slot / divisor).item())
        if not all(math.isfinite(value) for value in (loss_total, loss_intent, loss_slot)):
            raise RuntimeError(
                f"non-finite train loss at epoch {epoch}: "
                f"total={loss_total}, intent={loss_intent}, slot={loss_slot}"
            )
        learning_rate = float(optimizer.param_groups[0]["lr"])

        model.eval()
        if dev_predictor is not None:
            dev_predictions = dev_predictor(model, base_thresholds)
        else:
            if dev_utterances is None:
                raise ValueError("dev_utterances is required when dev_predictor is not given")
            dev_predictions = predict_utterances(
                dev_utterances,
                model=model,
                tokenizer=tokenizer,
                thresholds=base_thresholds,
                max_length=max_length,
                device=device,
                batch_size=eval_batch_size,
            )
        trial_eval = evaluate_dev_trial(dev_records, dev_predictions, threshold_grid)
        trial = {
            "epoch": epoch,
            "selected_thresholds": trial_eval["selected_thresholds"],
            "threshold_selection": trial_eval["threshold_selection"],
            "dev_metrics_tuned": trial_eval["metrics"],
            "selected": False,
        }
        trials.append(trial)
        tuned = trial["dev_metrics_tuned"]
        rank = (
            float(tuned["intent_macro_f1"]),
            float(tuned["entity_strict_micro_f1"]),
            float(tuned["intent_exact_match_rate"]),
            -epoch,
        )
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_epoch = epoch
            best_state = {
                name: tensor.detach().cpu().clone()
                for name, tensor in model.state_dict().items()
            }
        history.append(
            {
                "epoch": epoch,
                "train_loss_total": loss_total,
                "train_loss_intent": loss_intent,
                "train_loss_slot": loss_slot,
                "train_seconds": round(float(epoch_seconds), 6),
                "peak_gpu_memory_mb": peak_mb,
                "optimizer_steps": optimizer_steps,
                "learning_rate": learning_rate,
                "dev_metrics_tuned": trial_eval["metrics"],
                "selected": False,
            }
        )

    best_index = select_best_trial_index(trials)
    best_epoch = int(trials[best_index]["epoch"])
    trials[best_index]["selected"] = True
    for entry in history:
        if int(entry["epoch"]) == best_epoch:
            entry["selected"] = True
    assert best_state is not None
    model.load_state_dict(best_state, strict=True)
    model.eval()
    total_train_seconds = sum(float(entry["train_seconds"]) for entry in history)
    return {
        "trials": trials,
        "history": history,
        "best_epoch": best_epoch,
        "best_index": best_index,
        "best_trial": trials[best_index],
        "amp_used": use_amp,
        "total_train_seconds": total_train_seconds,
    }
