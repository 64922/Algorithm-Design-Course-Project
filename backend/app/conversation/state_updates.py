"""对话状态追踪的槽位合并、优先级与焦点辅助。"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import JsonValue

from app.conversation.state_models import (
    AppliedChange,
    ClarificationRequest,
    TrackedSlot,
    TrackingSource,
    WorkingMemory,
    json_value,
    object_key_for,
)
from app.nlp.schemas import StateUpdate, UpdateTarget

SOURCE_PRIORITY: dict[str, int] = {
    "USER_EXPLICIT": 50,
    "CONFIRMED_PLAN": 40,
    "SESSION_REQUIREMENT": 30,
    "EXPLICIT_DEFAULT": 20,
    "SYSTEM_DEFAULT": 20,
    "CONTEXT": 10,
    "SUMMARY": 5,
}
PARSE_SOURCE: dict[str, TrackingSource] = {
    "USER_EXPLICIT": "USER_EXPLICIT",
    "CONTEXT": "CONTEXT",
    "SYSTEM_DEFAULT": "SYSTEM_DEFAULT",
}
PURE_INTENTS = frozenset(
    {
        "QUERY_POLICY",
        "GENERAL_CHAT",
        "OUT_OF_SCOPE",
        "LIST_TRIPS",
        "QUERY_ORDER",
        "ESTIMATE_FEE",
    }
)
QUERY_INTENTS = frozenset({"SEARCH_TRAIN", "QUERY_TRAIN_DETAIL"})
# 这些字段会建立或改变当前出行焦点；只有属性问询时视为单纯咨询。
FOCUS_CHANGING_FIELDS = frozenset(
    {
        "origin",
        "destination",
        "departure_date",
        "return_date",
        "departure_time_window",
        "arrival_time_window",
        "budget",
        "target_passenger",
        "target_segment",
        "outbound_option",
        "return_option",
        "options_reference",
        "trip_reference",
        "train_number",
        "trip_title",
    }
)
NON_FOCUS_FIELDS = frozenset(
    {
        "policy_topic", "fee_action", "requested_attributes", "order_reference",
        "relative_time_shift",
    }
)
MIRROR_FIELDS = frozenset(
    {
        "origin",
        "destination",
        "departure_date",
        "return_date",
        "departure_time_window",
        "arrival_time_window",
        "seat_type",
        "seat_types",
        "train_type",
        "train_types",
        "train_number",
        "passenger_count",
        "budget",
    }
)
PAUSE_CUES = ("等等", "暂停", "先不", "别办")


def priority_for_source(source: TrackingSource) -> int:
    """槽位优先级唯一来源：存储值与比较均使用同一优先级表。"""
    return SOURCE_PRIORITY[source]


def downgrade_previous_explicit(working: WorkingMemory) -> None:
    """新轮次开始时，上一轮明示降为本会话有效要求，并同步存储优先级。"""
    for fields in working.slots.values():
        for slot in fields.values():
            if slot.source == "USER_EXPLICIT":
                slot.source = "SESSION_REQUIREMENT"
                slot.priority = priority_for_source("SESSION_REQUIREMENT")


def apply_one(
    working: WorkingMemory,
    *,
    object_key: str,
    field: str,
    op: str,
    value: JsonValue,
    source: TrackingSource,
    turn: int,
    raw_text: str = "",
    revision: int = 1,
    applied: list[AppliedChange],
) -> None:
    if object_key == "GLOBAL" or field in NON_FOCUS_FIELDS or field == "policy_topic":
        return
    bucket = working.slots.setdefault(object_key, {})
    existing = bucket.get(field)
    priority = priority_for_source(source)
    if source == "SUMMARY" and existing is not None:
        return
    if existing is not None and existing.priority > priority:
        return
    if op == "KEEP":
        applied.append(
            AppliedChange(
                op="KEEP", object_key=object_key, field=field,
                value=existing.value if existing is not None else None, source=source,
            )
        )
        return
    if op == "REMOVE":
        if existing is None:
            return
        removed_value: JsonValue = value
        if isinstance(existing.value, list):
            removals = value if isinstance(value, list) else [value]
            remaining = [item for item in existing.value if item not in removals]
            removed_value = remaining
            if remaining:
                existing.value = remaining
            else:
                bucket.pop(field, None)
        elif existing.value == value:
            bucket.pop(field, None)
        applied.append(
            AppliedChange(op="REMOVE", object_key=object_key, field=field,
                          value=removed_value, source=source)
        )
        return
    if op == "ADD":
        incoming = value if isinstance(value, list) else [value]
        if existing is None:
            combined: list[JsonValue] = []
            for item in incoming:
                if item not in combined:
                    combined.append(item)
            new_value: JsonValue = combined
        elif isinstance(existing.value, list):
            combined = list(existing.value)
            for item in incoming:
                if item not in combined:
                    combined.append(item)
            new_value = combined
        else:
            combined = [existing.value]
            for item in incoming:
                if item not in combined:
                    combined.append(item)
            new_value = combined
        bucket[field] = TrackedSlot(
            field=field, value=new_value, source=source, priority=priority,
            turn=turn, raw_text=raw_text, revision=revision, target=object_key,
        )
        applied.append(
            AppliedChange(op="ADD", object_key=object_key, field=field,
                          value=new_value, source=source)
        )
        return
    bucket[field] = TrackedSlot(
        field=field, value=value, source=source, priority=priority,
        turn=turn, raw_text=raw_text, revision=revision, target=object_key,
    )
    applied.append(
        AppliedChange(op=op, object_key=object_key, field=field, value=value, source=source)
    )


def effective_object_key(
    target: UpdateTarget, field: str, active_focus: dict[str, JsonValue]
) -> str:
    key = object_key_for(target)
    if (
        key == "GLOBAL"
        and field in FOCUS_CHANGING_FIELDS
        and active_focus.get("kind") in {"PLAN", "SEARCH"}
    ):
        # 短答补槽（如“九点以后”）可能被语义解析标为 GLOBAL，按当前焦点归回计划。
        return "PLAN"
    return key


def is_consultation(
    intents: set[str],
    updates: list[StateUpdate],
    had_reference: bool,
    active_focus: dict[str, JsonValue],
) -> bool:
    if not intents:
        return True
    if intents <= PURE_INTENTS:
        has_focus = active_focus.get("kind") in {"PLAN", "SEARCH"}
        fills_slot = has_focus and any(
            item.field in FOCUS_CHANGING_FIELDS for item in updates
        )
        return not fills_slot
    if had_reference:
        return False
    if intents <= QUERY_INTENTS | {"QUERY_POLICY"}:
        return not any(item.field in FOCUS_CHANGING_FIELDS for item in updates)
    return False


def active_focus_update(
    current: dict[str, JsonValue], intents: set[str]
) -> dict[str, JsonValue]:
    if intents & {
        "PLAN_TRIP", "MODIFY_TRIP", "COMPARE_OPTIONS", "RECOMMEND_OPTION",
        "SAVE_TRIP", "COPY_TRIP", "RENAME_TRIP", "DELETE_TRIP", "LOAD_TRIP",
    }:
        updated = dict(current)
        updated["kind"] = "PLAN"
        return updated
    if intents & {"SEARCH_TRAIN", "QUERY_TRAIN_DETAIL"}:
        if current.get("kind") in {"PLAN", "ORDER"}:
            return current
        updated = dict(current)
        updated["kind"] = "SEARCH"
        return updated
    if intents & {"BOOK_TICKET", "CHANGE_TICKET", "REFUND_TICKET", "QUERY_ORDER", "ESTIMATE_FEE"}:
        updated = dict(current)
        updated.setdefault("kind", "ORDER")
        return updated
    return current


def parse_expiry(expires_at: str | None) -> datetime | None:
    if not expires_at:
        return None
    try:
        parsed = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _op_values(update: StateUpdate) -> list[JsonValue]:
    value = json_value(update.value)
    return list(value) if isinstance(value, list) else [value]


def find_same_turn_conflicts(
    updates: list[StateUpdate],
    active_focus: dict[str, JsonValue],
) -> tuple[set[tuple[str, str]], list[ClarificationRequest]]:
    """检测同一轮同一对象同一字段的 SET/ADD/REMOVE 冲突，不静默取舍。"""
    grouped: dict[tuple[str, str], list[StateUpdate]] = {}
    for update in updates:
        if update.op == "KEEP":
            continue
        key = (effective_object_key(update.target, update.field, active_focus), update.field)
        grouped.setdefault(key, []).append(update)

    conflicted: set[tuple[str, str]] = set()
    clarifications: list[ClarificationRequest] = []
    for key, items in grouped.items():
        field = key[1]
        set_items = [item for item in items if item.op == "SET"]
        set_values = {repr(json_value(item.value)) for item in set_items}
        set_value: JsonValue | None = (
            json_value(set_items[0].value) if set_items else None
        )
        add_values: list[JsonValue] = []
        remove_values: list[JsonValue] = []
        for item in items:
            if item.op == "ADD":
                add_values.extend(_op_values(item))
            elif item.op == "REMOVE":
                remove_values.extend(_op_values(item))
        conflict: str | None = None
        if len(set_values) > 1:
            conflict = f"同一轮对 {field} 出现多个不同取值，请确认目标值。"
        elif add_values and remove_values and any(
            item in remove_values for item in add_values
        ):
            conflict = f"同一轮对 {field} 同时要求增加和移除同一取值，请确认目标值。"
        elif set_items and add_values and (
            not isinstance(set_value, list)
            or any(item in set_value for item in add_values)
        ):
            conflict = f"同一轮对 {field} 同时出现设置与增加操作，请确认目标值。"
        elif set_items and remove_values:
            consistent_list_sequence = (
                isinstance(set_value, list)
                and bool(add_values)
                and all(item in set_value for item in remove_values)
                and any(item not in remove_values for item in add_values)
            )
            if not consistent_list_sequence:
                conflict = f"同一轮对 {field} 同时出现设置与移除操作，请确认目标值。"
        if conflict is not None:
            conflicted.add(key)
            clarifications.append(
                ClarificationRequest(
                    code="UPDATE_CONFLICT",
                    message=conflict,
                    fields=[field],
                )
            )
    return conflicted, clarifications


__all__ = [
    "FOCUS_CHANGING_FIELDS",
    "MIRROR_FIELDS",
    "NON_FOCUS_FIELDS",
    "PARSE_SOURCE",
    "PAUSE_CUES",
    "PURE_INTENTS",
    "QUERY_INTENTS",
    "SOURCE_PRIORITY",
    "active_focus_update",
    "apply_one",
    "downgrade_previous_explicit",
    "effective_object_key",
    "find_same_turn_conflicts",
    "is_consultation",
    "parse_expiry",
    "priority_for_source",
]
