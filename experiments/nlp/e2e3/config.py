"""E2/E3 配置：继承 E1 固定训练条件/划分/选模/阈值/指标，只改输入策略。"""

from __future__ import annotations

import copy
from typing import Any

from e1.config import (
    DEFAULT_BASE_MODEL,
    DEFAULT_EPOCHS,
    DEFAULT_SEED,
)
from e1.config import build_config as build_e1_config

from e2e3.context import (
    E2_CONTEXT_SOURCE_NONE,
    E2_CONTEXT_SOURCE_PREVIOUS_SYSTEM,
    E3_INFERENCE_SOURCE_NONE,
    E3_INFERENCE_SOURCE_PREDICTED,
    E3_SUMMARY_BUILDER_VERSION,
    E3_TRAINING_SOURCE,
    STATE_FIELD_LABELS,
    STATE_FIELDS,
)

EXPERIMENT_SPECS: dict[str, dict[str, str]] = {
    "e2": {
        "experiment_id": "nlp-e2",
        "name": "E2",
        "model_version": "e2-macbert-system-reply-pair-v1",
        "config_schema_version": "e2-config-v1",
    },
    "e3": {
        "experiment_id": "nlp-e3",
        "name": "E3",
        "model_version": "e3-macbert-predicted-state-pair-v1",
        "config_schema_version": "e3-config-v1",
    },
}

_CONTEXT_CROPPING_POLICY = (
    "token_length > max_length 时仅从右端裁剪上下文（保留靠前前缀），当前句完整保留且不截断；"
    "当前句自身 token_length > max_length 时标记 overlong 隔离并记录 token_length，"
    "不静默截断。首轮/无历史时仅当前句。"
)

_ENTITY_SUPERVISION_POLICY = (
    "仅当前句原文 token 提供意图与 BIO 槽位监督；上下文 token、特殊符号与 padding "
    "的槽位目标为 -100，历史不提供实体监督；实体只从当前句 offsets 回读半开区间。"
)


def normalize_experiment(experiment: str) -> str:
    value = str(experiment).strip().lower()
    if value in ("e2", "nlp-e2"):
        return "e2"
    if value in ("e3", "nlp-e3"):
        return "e3"
    raise ValueError(f"unsupported context experiment: {experiment!r} (expected e2 or e3)")


def build_context_config(
    experiment: str,
    seed: int = DEFAULT_SEED,
    *,
    epochs: int = DEFAULT_EPOCHS,
    model_name: str = DEFAULT_BASE_MODEL,
) -> dict[str, Any]:
    key = normalize_experiment(experiment)
    spec = EXPERIMENT_SPECS[key]
    config = copy.deepcopy(
        build_e1_config(seed, epochs=epochs, model_name=model_name)
    )
    config["schema_version"] = spec["config_schema_version"]
    config["experiment_id"] = spec["experiment_id"]
    config["name"] = spec["name"]
    config["model_version"] = spec["model_version"]
    if key == "e2":
        config["input_policy"] = {
            "builder": "risawoz.labels.build_model_input",
            "visible_fields": [
                "utterance",
                "history[role=system & turn_id=current_turn_id-1]",
            ],
            "ignored_fields": [
                "current_turn_system_reply",
                "future_messages",
                "belief_state",
                "goal",
                "user_actions",
                "nlu_actions",
                "labels",
            ],
            "history_used": True,
            "context_builder": "e2e3.context.build_e2_context",
            "context_source_previous_system": E2_CONTEXT_SOURCE_PREVIOUS_SYSTEM,
            "context_source_none": E2_CONTEXT_SOURCE_NONE,
            "context_description": (
                "上一轮（turn_id=当前轮-1）系统回复与当前句作为句对；"
                "首轮或无上一轮系统回复时仅当前句。"
            ),
            "context_cropping": _CONTEXT_CROPPING_POLICY,
            "entity_supervision_scope": _ENTITY_SUPERVISION_POLICY,
            "offline": True,
            "deepseek_enabled": False,
        }
        config["context_policy"] = {
            "experiment": "E2",
            "input_mode": "pair(previous_system_reply, current_utterance)",
            "first_turn": "current_utterance_only",
            "history_selection": (
                "仅可见模型输入 history 中 role=system 且 turn_id=当前轮-1 的最后一条；"
                "未来消息（turn_id>=当前轮）、当前轮系统回复、状态/目标/动作/标签不读取。"
            ),
            "context_cropping": _CONTEXT_CROPPING_POLICY,
            "entity_supervision_scope": _ENTITY_SUPERVISION_POLICY,
            "summary_source": None,
        }
        config["latency"]["boundary"] = (
            "单样本推理计时包含上一轮系统回复读取/上下文裁剪、tokenizer 句对分词"
            "（含 offset 映射）、模型前向与 BIO 解码（意图逐类 sigmoid 阈值判定与当前句"
            "实体回读）；不含模型加载、语料读取、指标计算与产物写出；CUDA 上计时前后同步。"
        )
    else:
        config["input_policy"] = {
            "builder": "risawoz.labels.build_model_input",
            "visible_fields": [
                "utterance",
                "predicted_state_summary_from_prior_target_turns",
            ],
            "ignored_fields": [
                "raw_history_for_inference_summary",
                "current_turn_system_reply",
                "future_messages",
                "belief_state",
                "goal",
                "user_actions",
                "nlu_actions",
                "labels",
            ],
            "history_used": True,
            "history_usage_note": (
                "dev/test 主结果回放摘要只来自同对话此前目标轮的模型预测状态（预测历史），"
                "不直接读取原始 history 或任何真值标签；训练句对摘要用同对话 train 划分"
                "此前目标轮真值实体做 teacher forcing，来源单独写入 "
                "training_context_sources.jsonl。"
            ),
            "context_builder": (
                "e2e3.context.build_e3_input_summary/render_e3_summary/update_e3_state"
            ),
            "context_source_predicted": E3_INFERENCE_SOURCE_PREDICTED,
            "context_source_none": E3_INFERENCE_SOURCE_NONE,
            "context_source_training": E3_TRAINING_SOURCE,
            "state_fields": list(STATE_FIELDS),
            "state_field_labels": dict(STATE_FIELD_LABELS),
            "summary_builder_version": E3_SUMMARY_BUILDER_VERSION,
            "context_description": (
                "精简预测历史状态摘要与当前句作为句对；固定字段顺序为已知条件、"
                "最近预测实体、待补充、已回放轮数；按对话顺序先预测本轮再更新状态，"
                "每个对话重置状态；首个目标轮无历史仅当前句。"
            ),
            "context_cropping": _CONTEXT_CROPPING_POLICY,
            "entity_supervision_scope": _ENTITY_SUPERVISION_POLICY,
            "offline": True,
            "deepseek_enabled": False,
        }
        config["context_policy"] = {
            "experiment": "E3",
            "input_mode": "pair(predicted_state_summary, current_utterance)",
            "first_turn": "current_utterance_only",
            "state_fields": list(STATE_FIELDS),
            "state_field_labels": dict(STATE_FIELD_LABELS),
            "summary_builder_version": E3_SUMMARY_BUILDER_VERSION,
            "summary_format": (
                "已知条件：<出发地=...；目的地=...；日期=...；车型=...；坐席=...>。"
                "最近预测实体：<出发地=...、... 或 无>。待补充：<缺失固定字段或 无>。"
                "已回放轮数：<N>。"
            ),
            "summary_update_order": (
                "按 dialogue_id 分组、turn_id 升序回放；本轮先由 state_before 生成摘要预测本轮"
                "（意图+实体），再用本轮 predicted_entities 更新已知条件并重算待补充字段与轮数；"
                "每个 dialogue_id 重置为空状态。"
            ),
            "state_update_signals": [
                "predicted_entities(argmax, threshold-independent)",
                "turn_count",
            ],
            "pending_fields_rule": (
                "按固定 STATE_FIELDS 顺序保留 known_conditions 为空（未提及）的字段"
            ),
            "training_summary_source": E3_TRAINING_SOURCE,
            "training_summary_source_detail": (
                "训练句对摘要仅用同对话 train 划分此前目标轮的样本真值 entities"
                "（teacher forcing）构造；不读取当前轮真值、未来消息、dev/test 标签；"
                "每个样本的来源轮次 sample_id 与 state_before 记录在 "
                "training_context_sources.jsonl 中可追溯。"
            ),
            "inference_summary_source": E3_INFERENCE_SOURCE_PREDICTED,
            "training_context_sources_artifact": "training_context_sources.jsonl",
            "context_cropping": _CONTEXT_CROPPING_POLICY,
            "entity_supervision_scope": _ENTITY_SUPERVISION_POLICY,
        }
        config["latency"]["boundary"] = (
            "单样本推理计时包含此前预测状态摘要渲染/上下文裁剪、tokenizer 句对分词"
            "（含 offset 映射）、模型前向与 BIO 解码（意图逐类 sigmoid 阈值判定与当前句"
            "实体回读）及本轮预测后状态更新；不含模型加载、语料读取、指标计算与产物写出；"
            "CUDA 上计时前后同步。"
        )
    return config
