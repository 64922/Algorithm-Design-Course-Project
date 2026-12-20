"""对话状态追踪的槽位合并、优先级与焦点辅助。"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import JsonValue

from app.conversation.state_models import (
    AppliedChange,
    TrackedSlot,
    TrackingSource,
    WorkingMemory,
    object_key_for,
)
from app.nlp.schemas import StateUpdate, UpdateTarget

_PRIORITY: dict[str, int] = {
    "USER_EXPLICIT": 50,
    "CONFIRMED_PLAN": 40,
    "SESSION_REQUIREMENT": 30,
    "EXPLICIT_DEFAULT": 20,
    "SYSTEM_DEFAULT": 20,
    "CONTEXT": 10,
    "SUMMARY": 5,
}
_PARSE_SOURCE: dict[str, TrackingSource] = {
    "USER_EXPLICIT": "USER_EXPLICIT",
    "CONTEXT": "SESSION_REQUIREMENT",
    "SYSTEM_DEFAULT": "EXPLICIT_DEFAULT",
}
_PURE_INTENTS = frozenset(
    {
        "QUERY_POLICY",
        "GENERAL_CHAT",
        "OUT_OF_SCOPE",
        "LIST_TRIPS",
        "QUERY_ORDER",
        "ESTIMATE_FEE",
    }
)
_QUERY_INTENTS = frozenset({"SEARCH_TRAIN", "QUERY_TRAIN_DETAIL"})
# 这些字段会建立或改变当前出行焦点；只有属性问询时视为单纯咨询。
_FOCUS_CHANGING_FIELDS = frozenset(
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
_NON_FOCUS_FIELDS = frozenset(
    {"policy_topic", "fee_action", "requested_attributes", "order_reference"}
)
_MIRROR_FIELDS = frozenset(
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
_PAUSE_CUES = ("等等", "暂停", "先不", "别办")


def _effective_priority(slot: TrackedSlot, current_turn: int) -> int:
    if slot.source == "USER_EXPLICIT" and slot.turn < current_turn:
        return _PRIORITY["SESSION_REQUIREMENT"]
    return _PRIORITY[slot.source]


def _source_priority(source: TrackingSource, turn: int, current_turn: int) -> int:
    if source == "USER_EXPLICIT" and turn < current_turn:
        return _PRIORITY["SESSION_REQUIREMENT"]
    return _PRIORITY[source]


def _apply_one(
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
    if object_key == "GLOBAL" or field in _NON_FOCUS_FIELDS or field == "policy_topic":
        return
    bucket = working.slots.setdefault(object_key, {})
    existing = bucket.get(field)
    priority = _source_priority(source, turn, working.turn)
    if source == "SUMMARY" and existing is not None:
        return
    if existing is not None and _effective_priority(existing, working.turn) > priority:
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


def _effective_object_key(
    target: UpdateTarget, field: str, active_focus: dict[str, JsonValue]
) -> str:
    key = object_key_for(target)
    if (
        key == "GLOBAL"
        and field in _FOCUS_CHANGING_FIELDS
        and active_focus.get("kind") in {"PLAN", "SEARCH"}
    ):
        # 短答补槽（如“九点以后”）可能被语义解析标为 GLOBAL，按当前焦点归回计划。
        return "PLAN"
    return key


def _is_consultation(
    intents: set[str],
    updates: list[StateUpdate],
    had_reference: bool,
    active_focus: dict[str, JsonValue],
) -> bool:
    if not intents:
        return True
    if intents <= _PURE_INTENTS:
        has_focus = active_focus.get("kind") in {"PLAN", "SEARCH"}
        fills_slot = has_focus and any(
            item.field in _FOCUS_CHANGING_FIELDS for item in updates
        )
        return not fills_slot
    if had_reference:
        return False
    if intents <= _QUERY_INTENTS | {"QUERY_POLICY"}:
        return not any(item.field in _FOCUS_CHANGING_FIELDS for item in updates)
    return False


def _active_focus_update(current: dict[str, JsonValue], intents: set[str]) -> dict[str, JsonValue]:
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


def _parse_expiry(expires_at: str | None) -> datetime | None:
    if not expires_at:
        return None
    try:
        parsed = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
