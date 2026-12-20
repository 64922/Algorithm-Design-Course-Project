"""E1 configuration constants and default experiment configuration."""

from __future__ import annotations

import copy
from typing import Any

from e0.config import GROUPING_CONFIG
from risawoz.labels import (
    BIO_LABEL_VERSION,
    BIO_LABELS,
    ENTITY_TYPES,
    INTENT_LABEL_VERSION,
    INTENT_LABELS,
)

DEFAULT_SEED = 20261220
EXPERIMENT_ID = "nlp-e1"
EXPERIMENT_GROUP = "nlp"
MODEL_VERSION = "e1-macbert-joint-v1"
CONFIG_SCHEMA_VERSION = "e1-config-v1"
SELECTION_SCHEMA_VERSION = "e1-dev-selection-v1"
TRAINING_HISTORY_SCHEMA_VERSION = "e1-training-history-v1"
METRICS_SCHEMA_VERSION = "e1-metrics-v1"
ALIGNMENT_ISSUES_SCHEMA_VERSION = "e1-alignment-issues-v1"
MODEL_ARTIFACT_SCHEMA_VERSION = "e1-model-artifact-v1"
VERIFICATION_SCHEMA_VERSION = "e1-verification-v1"

DEFAULT_BASE_MODEL = "hfl/chinese-macbert-base"
DEFAULT_MAX_LENGTH = 128
DEFAULT_MICRO_BATCH_SIZE = 4
DEFAULT_GRADIENT_ACCUMULATION_STEPS = 4
DEFAULT_EVAL_BATCH_SIZE = 32
DEFAULT_EPOCHS = 8
MIN_EPOCHS = 3
MAX_EPOCHS = 8
DEFAULT_LEARNING_RATE = 2e-5
DEFAULT_WEIGHT_DECAY = 0.01
DEFAULT_THRESHOLD_GRID: list[float] = [round(0.10 + 0.05 * index, 2) for index in range(17)]

SELECTION_TIE_BREAK = [
    "dev_intent_macro_f1_tuned",
    "dev_entity_strict_micro_f1",
    "dev_intent_exact_match_rate_tuned",
    "smaller_epoch",
]
THRESHOLD_TIE_BREAK = ["higher_f1", "closer_to_0.5", "lower_threshold"]


def validate_epochs(epochs: int) -> int:
    value = int(epochs)
    if not MIN_EPOCHS <= value <= MAX_EPOCHS:
        raise ValueError(
            f"epochs must be between {MIN_EPOCHS} and {MAX_EPOCHS}, got {epochs}"
        )
    return value


def labels_payload() -> dict[str, Any]:
    """Frozen label mapping payload shared by training, artifacts, and inference."""
    return {
        "intent_label_version": INTENT_LABEL_VERSION,
        "bio_label_version": BIO_LABEL_VERSION,
        "intent_labels": list(INTENT_LABELS),
        "bio_labels": list(BIO_LABELS),
        "entity_types": list(ENTITY_TYPES),
    }


def build_config(
    seed: int = DEFAULT_SEED,
    *,
    epochs: int = DEFAULT_EPOCHS,
    model_name: str = DEFAULT_BASE_MODEL,
) -> dict[str, Any]:
    """Return the complete mutable E1 configuration skeleton."""
    epochs = validate_epochs(epochs)
    micro_batch_size = DEFAULT_MICRO_BATCH_SIZE
    gradient_accumulation_steps = DEFAULT_GRADIENT_ACCUMULATION_STEPS
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "experiment_id": EXPERIMENT_ID,
        "experiment_group": EXPERIMENT_GROUP,
        "name": "E1",
        "seed": int(seed),
        "model_version": MODEL_VERSION,
        "base_model": {
            "name": str(model_name),
            "local_files_only": True,
            "add_pooling_layer": False,
        },
        "labels": labels_payload(),
        "input_policy": {
            "builder": "risawoz.labels.build_model_input",
            "visible_fields": ["utterance"],
            "ignored_fields": [
                "history",
                "system_reply",
                "future_messages",
                "belief_state",
                "goal",
                "user_actions",
                "nlu_actions",
                "labels",
            ],
            "history_used": False,
            "offline": True,
            "deepseek_enabled": False,
        },
        "training": {
            "max_length": DEFAULT_MAX_LENGTH,
            "precision": "fp16_amp_cuda",
            "use_amp": True,
            "micro_batch_size": micro_batch_size,
            "gradient_accumulation_steps": gradient_accumulation_steps,
            "effective_batch_size": micro_batch_size * gradient_accumulation_steps,
            "optimizer": {
                "type": "AdamW",
                "lr": DEFAULT_LEARNING_RATE,
                "weight_decay": DEFAULT_WEIGHT_DECAY,
                "betas": [0.9, 0.999],
                "eps": 1e-8,
            },
            "scheduler": {"type": "none", "note": "固定学习率，无 scheduler"},
            "epochs": epochs,
            "eval_batch_size": DEFAULT_EVAL_BATCH_SIZE,
            "loss": {
                "intent": (
                    "BCEWithLogitsLoss 逐元素平均；仅 intent_loss_mask=false 样本参与，"
                    "无有效项时跳过为 0"
                ),
                "slot": (
                    "11 类交叉熵；屏蔽特殊符号、padding(ignore_index=-100)与无法对齐的"
                    "异常监督；有效 token 取平均，无有效 token 时跳过为 0"
                ),
                "combination": "intent + slot（两项分别按有效监督取均值后相加）",
            },
            "device": "auto",
            "shuffle_generator": "torch.Generator().manual_seed(seed); num_workers=0",
            "cudnn_deterministic": True,
            "cudnn_benchmark": False,
        },
        "selection": {
            "split": "dev",
            "primary_metric": "dev_intent_macro_f1_tuned",
            "tie_break": list(SELECTION_TIE_BREAK),
            "epoch_objective": (
                "maximize (dev_intent_macro_f1_tuned, dev_entity_strict_micro_f1, "
                "dev_intent_exact_match_rate_tuned, -epoch)"
            ),
            "threshold_grid": list(DEFAULT_THRESHOLD_GRID),
            "threshold_objective": "per_label_f1",
            "threshold_tie_break": list(THRESHOLD_TIE_BREAK),
            "masked_policy": (
                "intent_loss_mask=true 的样本不参与意图损失、意图阈值选择与意图指标；"
                "槽位监督与槽位评估保留"
            ),
            "freeze_order": (
                "train_fit -> dev_select_best_epoch_and_thresholds -> "
                "freeze_model_and_thresholds -> test_evaluate_once"
            ),
            "test_usage": "test 仅在模型与阈值冻结后加载并一次性评估，不参与训练、选模或阈值",
        },
        "grouping": copy.deepcopy(GROUPING_CONFIG),
        "latency": {
            "unit": "ms",
            "timer": "time.perf_counter",
            "warmup_calls": 20,
            "measured_split": "test",
            "boundary": (
                "单样本推理计时包含 tokenizer 分词（含 offset 映射）、模型前向与 BIO 解码"
                "（意图逐类 sigmoid 阈值判定与槽位实体回读）；不含模型加载、语料读取、"
                "指标计算与产物写出；CUDA 上计时前后同步。"
            ),
            "warmup_source": "train 前若干条当前句（不含测试标签）",
        },
        "data_version": None,
        "data_filtering": None,
        "selected": None,
        "adjustments": [],
        "environment_notes": [
            "transformers==5.27.1 默认 use_kernels=True，在 CUDA 首次 model.train() 时"
            "会经 kernels 库尝试解析 kernels-community/activation；离线环境首次试跑因此"
            "报错，已在 AutoModel.from_pretrained 显式 use_kernels=False 关闭，"
            "不改变训练超参数，也不发起网络请求。"
        ],
        "execution": None,
        "environment": None,
    }
