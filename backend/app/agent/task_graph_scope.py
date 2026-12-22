"""对象归属、按类型上游产出与嵌套版本校验。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel

from app.agent.primitives import parse_uuid
from app.agent.task_errors import TaskGraphError, info_message
from app.agent.tool_registry import AgentContext

ObjectKind = Literal["trip", "order", "candidate", "option", "ticket", "passenger"]
_OBJECT_KEYS: dict[str, str] = {
    "trip_id": "trip",
    "order_id": "order",
    "candidate_id": "candidate",
    "replacement_id": "candidate",
    "option_id": "option",
    "ticket_id": "ticket",
}
_OBJECT_LIST_KEYS: dict[str, str] = {
    "ticket_ids": "ticket",
    "passenger_ids": "passenger",
    "option_ids": "option",
    "segment_option_ids": "option",
}
_KIND_HINTS: dict[str, str] = {
    "plan": "trip",
    "plans": "trip",
    "trip": "trip",
    "trips": "trip",
    "order": "order",
    "orders": "order",
    "ticket": "ticket",
    "tickets": "ticket",
    "candidate": "candidate",
    "candidates": "candidate",
    "option": "option",
    "options": "option",
    "passenger": "passenger",
    "passengers": "passenger",
}
ProducedIds = Mapping[str, frozenset[uuid.UUID]]


def _allowed_for(
    kind: str, context: AgentContext, produced: ProducedIds
) -> frozenset[uuid.UUID]:
    base = {
        "trip": context.allowed_trip_ids,
        "order": context.allowed_order_ids,
        "ticket": context.allowed_ticket_ids,
        "candidate": context.allowed_candidate_ids,
        "option": context.allowed_option_ids,
        "passenger": context.allowed_passenger_ids,
    }[kind]
    return frozenset(base) | frozenset(produced.get(kind, ()))


def _validate_object_value(
    value: object,
    *,
    kind: str,
    context: AgentContext,
    produced: ProducedIds,
    task_id: str,
) -> None:
    allowed = _allowed_for(kind, context, produced)
    items: list[object] = list(value) if isinstance(value, list) else [value]
    for item in items:
        if item is None:
            continue
        parsed = parse_uuid(item)
        if parsed is None or parsed not in allowed:
            raise TaskGraphError(
                "UNAUTHORIZED_OBJECT", info_message("UNAUTHORIZED_OBJECT"), task_id=task_id
            )


def _bound_revision(
    *,
    kind: str,
    object_id: uuid.UUID,
    context: AgentContext,
    task_id: str,
) -> int:
    if kind != "trip":
        raise TaskGraphError(
            "REVISION_CONFLICT", "对象缺少服务端版本绑定，已拒绝", task_id=task_id
        )
    expected = context.trip_revisions.get(object_id)
    if expected is None:
        raise TaskGraphError(
            "REVISION_CONFLICT", "对象未绑定当前版本，已拒绝", task_id=task_id
        )
    return expected


def _check_revision_node(
    value: dict[object, object],
    *,
    kind_hint: str | None,
    bound_kind: str | None,
    bound_id: uuid.UUID | None,
    context: AgentContext,
    task_id: str,
) -> None:
    revision_raw = value.get("revision")
    if revision_raw is None:
        return
    if isinstance(revision_raw, bool) or not isinstance(revision_raw, int):
        raise TaskGraphError("INVALID_PARAMS", "revision 必须是整数", task_id=task_id)
    if bound_kind is not None and bound_id is not None:
        expected = _bound_revision(
            kind=bound_kind, object_id=bound_id, context=context, task_id=task_id
        )
    elif kind_hint is not None:
        raise TaskGraphError(
            "REVISION_CONFLICT", "对象缺少标识，无法校验版本", task_id=task_id
        )
    else:
        expected = context.state_revision
    if revision_raw != expected:
        raise TaskGraphError(
            "REVISION_CONFLICT", info_message("REVISION_CONFLICT"), task_id=task_id
        )


def _scan_scope_objects(
    value: object,
    *,
    context: AgentContext,
    produced: ProducedIds,
    task_id: str,
    kind_hint: str | None = None,
) -> None:
    if isinstance(value, list):
        for item in value:
            _scan_scope_objects(
                item,
                context=context,
                produced=produced,
                task_id=task_id,
                kind_hint=kind_hint,
            )
        return
    if not isinstance(value, dict):
        return
    bound_kind: str | None = None
    bound_id: uuid.UUID | None = None
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        if key in _OBJECT_KEYS:
            kind = _OBJECT_KEYS[key]
            _validate_object_value(
                item, kind=kind, context=context, produced=produced, task_id=task_id
            )
            if bound_id is None and item is not None:
                parsed = parse_uuid(item)
                if parsed is not None:
                    bound_kind, bound_id = kind, parsed
        elif key in _OBJECT_LIST_KEYS:
            _validate_object_value(
                item,
                kind=_OBJECT_LIST_KEYS[key],
                context=context,
                produced=produced,
                task_id=task_id,
            )
        elif key == "id" and kind_hint is not None:
            _validate_object_value(
                item, kind=kind_hint, context=context, produced=produced, task_id=task_id
            )
            if bound_id is None and item is not None:
                parsed = parse_uuid(item)
                if parsed is not None:
                    bound_kind, bound_id = kind_hint, parsed
    _check_revision_node(
        value,
        kind_hint=kind_hint,
        bound_kind=bound_kind,
        bound_id=bound_id,
        context=context,
        task_id=task_id,
    )
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        if key in _OBJECT_KEYS or key in _OBJECT_LIST_KEYS or key in {"revision", "id"}:
            continue
        child_hint = _KIND_HINTS.get(key) if isinstance(item, (dict, list)) else None
        if isinstance(item, (dict, list)):
            _scan_scope_objects(
                item,
                context=context,
                produced=produced,
                task_id=task_id,
                kind_hint=child_hint,
            )


def validate_scope_for_params(
    params: Mapping[str, object],
    *,
    context: AgentContext,
    produced: ProducedIds | None = None,
    task_id: str,
) -> None:
    _scan_scope_objects(
        params,
        context=context,
        produced=produced or {},
        task_id=task_id,
    )


def _infer_dict_kind(value: Mapping[object, object]) -> str | None:
    keys = set(value)
    if {"trip_type", "segments"} <= keys:
        return "trip"
    if {"segments", "passengers", "revision"} <= keys:
        return "trip"
    return None


def extract_produced_ids(output: BaseModel) -> dict[str, frozenset[uuid.UUID]]:
    found: dict[str, set[uuid.UUID]] = {
        kind: set() for kind in (*set(_OBJECT_KEYS.values()), *_OBJECT_LIST_KEYS.values())
    }

    def record(kind: str, raw: object) -> None:
        parsed = parse_uuid(raw)
        if parsed is not None:
            found[kind].add(parsed)

    def walk(value: object, hint: str | None) -> None:
        if isinstance(value, dict):
            local_hint = hint or _infer_dict_kind(value)
            for key, item in value.items():
                if not isinstance(key, str):
                    continue
                if key in _OBJECT_KEYS:
                    record(_OBJECT_KEYS[key], item)
                elif key in _OBJECT_LIST_KEYS and isinstance(item, list):
                    for element in item:
                        record(_OBJECT_LIST_KEYS[key], element)
                elif key == "id" and local_hint is not None:
                    record(local_hint, item)
                child_hint = _KIND_HINTS.get(key)
                if isinstance(item, dict):
                    walk(item, child_hint)
                elif isinstance(item, list):
                    for element in item:
                        walk(element, child_hint)
        elif isinstance(value, list):
            for item in value:
                walk(item, hint)

    walk(output.model_dump(mode="json"), None)
    return {kind: frozenset(values) for kind, values in found.items()}


__all__ = [
    "ObjectKind",
    "ProducedIds",
    "extract_produced_ids",
    "validate_scope_for_params",
]
