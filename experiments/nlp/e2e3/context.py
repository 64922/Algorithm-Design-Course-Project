"""E2/E3 上下文构造：上一轮系统回复与 E3 固定字段状态摘要。"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

from risawoz.labels import ENTITY_TYPES, build_model_input

E2_CONTEXT_SOURCE_PREVIOUS_SYSTEM = "previous_system_reply"
E2_CONTEXT_SOURCE_NONE = "none_no_prior_system_reply"
E3_INFERENCE_SOURCE_PREDICTED = "predicted_history_summary"
E3_INFERENCE_SOURCE_NONE = "none_no_prior_predicted_turn"
E3_TRAINING_SOURCE = "training_teacher_forcing_gold_prior_target_turns"
E3_SUMMARY_BUILDER_VERSION = "e3-state-summary-v1"

# 固定字段顺序：与冻结实体类型顺序一致。
STATE_FIELDS: tuple[str, ...] = tuple(ENTITY_TYPES)
STATE_FIELD_LABELS: dict[str, str] = {
    "DEPARTURE": "出发地",
    "DESTINATION": "目的地",
    "DATE": "日期",
    "TRAIN_TYPE": "车型",
    "SEAT_TYPE": "坐席",
}


def build_e2_context(record: dict[str, Any]) -> dict[str, Any]:
    """E2：仅从可见模型输入前缀取当前轮之前最后一条系统回复。"""
    view = build_model_input(record)
    turn_id = int(record["turn_id"])
    prior_system = [
        item
        for item in view["history"]
        if item["role"] == "system" and int(item["turn_id"]) == turn_id - 1
    ]
    if not prior_system:
        return {
            "context_available": False,
            "context_text": None,
            "context_source": E2_CONTEXT_SOURCE_NONE,
            "previous_system_turn_id": None,
        }
    previous = prior_system[-1]
    return {
        "context_available": True,
        "context_text": str(previous["text"]),
        "context_source": E2_CONTEXT_SOURCE_PREVIOUS_SYSTEM,
        "previous_system_turn_id": int(previous["turn_id"]),
    }


def initial_e3_state() -> dict[str, Any]:
    """E3 回放初始状态：每个对话独立重置。"""
    return {
        "turn_count": 0,
        "known_conditions": {field: None for field in STATE_FIELDS},
        "last_predicted_entities": [],
        "pending_fields": list(STATE_FIELDS),
    }


def _validate_state(state: dict[str, Any]) -> None:
    if not isinstance(state, dict):
        raise ValueError("E3 state must be a dict")
    for field in STATE_FIELDS:
        if field not in state.get("known_conditions", {}):
            raise ValueError(f"E3 state missing fixed known condition field: {field}")
    for key in ("turn_count", "known_conditions", "last_predicted_entities", "pending_fields"):
        if key not in state:
            raise ValueError(f"E3 state missing fixed field: {key}")


def update_e3_state(
    state: dict[str, Any],
    predicted_entities: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """E3 状态更新：仅用本轮预测实体更新已知条件，再重算待补充字段。"""
    _validate_state(state)
    new_state = copy.deepcopy(state)
    per_type: dict[str, list[str]] = {}
    last_entities: list[dict[str, str]] = []
    for entity in predicted_entities:
        entity_type = str(entity["type"])
        if entity_type not in STATE_FIELDS:
            raise ValueError(f"unsupported predicted entity type: {entity_type}")
        text = str(entity["text"])
        per_type.setdefault(entity_type, []).append(text)
        last_entities.append({"type": entity_type, "text": text})
    for entity_type, values in per_type.items():
        new_state["known_conditions"][entity_type] = "、".join(values)
    new_state["last_predicted_entities"] = last_entities
    new_state["pending_fields"] = [
        field for field in STATE_FIELDS if new_state["known_conditions"][field] is None
    ]
    new_state["turn_count"] = int(state["turn_count"]) + 1
    return new_state


def render_e3_summary(state: dict[str, Any]) -> str:
    """按固定字段顺序渲染精简历史状态摘要。"""
    _validate_state(state)
    known = "；".join(
        f"{STATE_FIELD_LABELS[field]}="
        + (
            state["known_conditions"][field]
            if state["known_conditions"][field] is not None
            else "未提及"
        )
        for field in STATE_FIELDS
    )
    last_entities = "、".join(
        f"{STATE_FIELD_LABELS[entity['type']]}={entity['text']}"
        for entity in state["last_predicted_entities"]
    ) or "无"
    pending = "、".join(STATE_FIELD_LABELS[field] for field in state["pending_fields"]) or "无"
    return (
        f"已知条件：{known}。"
        f"最近预测实体：{last_entities}。"
        f"待补充：{pending}。"
        f"已回放轮数：{int(state['turn_count'])}。"
    )


def build_e3_input_summary(state: dict[str, Any]) -> str | None:
    """有此前回放历史时返回固定字段摘要；首个目标轮无历史仅当前句。"""
    _validate_state(state)
    if int(state["turn_count"]) == 0:
        return None
    return render_e3_summary(state)


def _ordered_dialogue_turns(
    records: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    dialogue_order: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        dialogue_id = str(record["dialogue_id"])
        if dialogue_id not in grouped:
            grouped[dialogue_id] = []
            dialogue_order.append(dialogue_id)
        grouped[dialogue_id].append(record)
    ordered: list[list[dict[str, Any]]] = []
    for dialogue_id in dialogue_order:
        turns = sorted(grouped[dialogue_id], key=lambda item: int(item["turn_id"]))
        ordered.append(turns)
    return ordered


def build_e3_training_contexts(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """构造训练用 E3 摘要：teacher forcing 仅用同对话此前目标轮的真值实体。

    当前轮及其未来、其它对话均不进入当前轮摘要；来源与状态快照写入 provenance
    以便产物追溯。dev/test 主结果不使用该真值摘要，而使用此前模型预测状态回放。
    """
    summaries: dict[str, str | None] = {}
    provenance: list[dict[str, Any]] = []
    for turns in _ordered_dialogue_turns(records):
        state = initial_e3_state()
        source_ids: list[str] = []
        for record in turns:
            sample_id = str(record["sample_id"])
            summary = build_e3_input_summary(state)
            summaries[sample_id] = summary
            provenance.append(
                {
                    "sample_id": sample_id,
                    "split": record.get("split"),
                    "dialogue_id": str(record["dialogue_id"]),
                    "turn_id": int(record["turn_id"]),
                    "context_source": E3_TRAINING_SOURCE,
                    "summary_builder_version": E3_SUMMARY_BUILDER_VERSION,
                    "source_turn_sample_ids": list(source_ids),
                    "state_before": copy.deepcopy(state),
                    "summary": summary,
                    "gold_fields_used": ["entities.type", "entities.text"],
                }
            )
            state = update_e3_state(state, record.get("entities", []))
            source_ids.append(sample_id)
    return {"summaries": summaries, "provenance": provenance}
