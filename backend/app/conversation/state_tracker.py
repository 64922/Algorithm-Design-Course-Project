"""对话状态追踪：工作记忆、会话记忆与按对象/字段的槽位合并。

展示集合与稳定 ID 先于槽位更新解析；同一轮只合并明确改动，优先级为
本轮明示 > 确认计划 > 本会话有效要求 > 明示默认，摘要永不覆盖业务事实。
持久业务数据（计划/订单/票据）不复制到会话状态，也不在此模块执行写操作。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import JsonValue

from app.conversation.reference_resolver import (
    implicit_ordinal_update,
    resolve_reference_update,
)
from app.conversation.state_models import (
    AppliedChange,
    ClarificationRequest,
    PendingOperation,
    ReferenceBinding,
    SessionMemory,
    StateEvolution,
    TrackedSlot,
    TrackingOutcome,
    WorkingMemory,
    object_key_for,
    parse_session_memory,
    parse_working_memory,
)
from app.conversation.state_models import json_value as _json_value
from app.conversation.state_updates import (
    _MIRROR_FIELDS,
    _PARSE_SOURCE,
    _PAUSE_CUES,
    _PURE_INTENTS,
    _active_focus_update,
    _apply_one,
    _effective_object_key,
    _is_consultation,
    _parse_expiry,
)
from app.nlp.schemas import ParseResult


def evolve_conversation_state(
    *,
    focus: dict[str, Any],
    slots: dict[str, Any],
    summary: str | None,
    result_refs: list[dict[str, Any]],
    parse_result: ParseResult | None,
    now: datetime | None = None,
    confirmed_plan: dict[str, JsonValue] | None = None,
    explicit_defaults: dict[str, JsonValue] | None = None,
    summary_facts: dict[str, JsonValue] | None = None,
    summary_update: str | None = None,
) -> StateEvolution:
    current_now = now or datetime.now(UTC)
    working = parse_working_memory(focus)
    session = parse_session_memory(focus)
    new_summary = summary if summary_update is None else summary_update
    if parse_result is None:
        return StateEvolution(
            focus=dict(focus), slots=dict(slots), summary=new_summary,
            result_refs=list(result_refs),
            outcome=TrackingOutcome(
                consultation_only=True, working_memory=working, session_memory=session
            ),
        )

    intents = {item.value for item in parse_result.business_intents}
    raw_updates = list(parse_result.state_updates) if parse_result.applied else []
    bound_plan_ref = next(
        (
            str(item.get("id"))
            for item in reversed(result_refs)
            if isinstance(item.get("kind"), str)
            and str(item["kind"]).strip().lower() in {"plan", "trip"}
            and isinstance(item.get("id"), str)
        ),
        None,
    )
    for index, item in enumerate(raw_updates):
        if (
            item.op == "REFERENCE"
            and item.field == "trip_reference"
            and str(_json_value(item.value)).strip().upper() == "CURRENT"
        ):
            reference = working.active_focus.get("reference")
            target_plan = (
                str(reference) if isinstance(reference, str) else bound_plan_ref
            )
            if target_plan is not None:
                raw_updates[index] = item.model_copy(
                    update={"op": "SET", "value": target_plan}
                )
    implicit = implicit_ordinal_update(parse_result) if parse_result.applied else None
    if implicit is not None:
        raw_updates.append(implicit)
    reference_updates = [item for item in raw_updates if item.op == "REFERENCE"]
    other_updates = [item for item in raw_updates if item.op != "REFERENCE"]

    consultations = _is_consultation(
        intents, raw_updates, bool(reference_updates), working.active_focus
    )
    if consultations:
        outcome = TrackingOutcome(
            consultation_only=True, working_memory=working, session_memory=session
        )
        return StateEvolution(
            focus=dict(focus), slots=dict(slots), summary=new_summary,
            result_refs=list(result_refs), outcome=outcome,
        )

    # 先解析全部引用，任一不唯一/缺失则先澄清，不写入不明确的状态。
    resolved_bindings: list[ReferenceBinding] = []
    clarifications: list[ClarificationRequest] = []
    for update in reference_updates:
        binding, clarification = resolve_reference_update(
            update, session.display_collections, session, current_now
        )
        if clarification is not None:
            clarifications.append(clarification)
        elif binding is not None:
            resolved_bindings.append(binding)
    if clarifications:
        clarified = working.model_copy(deep=True)
        clarified.pending_clarifications = list(clarifications)
        clarified_focus = dict(focus)
        clarified_focus["working_memory"] = clarified.model_dump(mode="json")
        outcome = TrackingOutcome(
            clarifications=clarifications,
            requires_clarification=True,
            working_memory=clarified,
            session_memory=session,
        )
        return StateEvolution(
            focus=clarified_focus, slots=dict(slots), summary=new_summary,
            result_refs=list(result_refs), outcome=outcome,
        )

    new_working = working.model_copy(deep=True)
    new_working.pending_clarifications = []
    new_working.turn = working.turn + 1
    turn = new_working.turn
    applied: list[AppliedChange] = []

    # 检测同一轮同一对象同一字段的冲突 SET，不静默取舍。
    set_values: dict[tuple[str, str], JsonValue] = {}
    conflicted: set[tuple[str, str]] = set()
    for update in other_updates:
        if update.op != "SET":
            continue
        key = (
            _effective_object_key(update.target, update.field, working.active_focus),
            update.field,
        )
        value = _json_value(update.value)
        if key in set_values and set_values[key] != value:
            conflicted.add(key)
            clarifications.append(
                ClarificationRequest(
                    code="UPDATE_CONFLICT",
                    message=f"同一轮对 {update.field} 出现多个不同取值，请确认目标值。",
                    fields=[update.field],
                )
            )
        else:
            set_values[key] = value
    if clarifications:
        clarified = working.model_copy(deep=True)
        clarified.pending_clarifications = list(clarifications)
        clarified_focus = dict(focus)
        clarified_focus["working_memory"] = clarified.model_dump(mode="json")
        outcome = TrackingOutcome(
            clarifications=clarifications,
            requires_clarification=True,
            working_memory=clarified,
            session_memory=session,
        )
        return StateEvolution(
            focus=clarified_focus, slots=dict(slots), summary=new_summary,
            result_refs=list(result_refs), outcome=outcome,
        )

    # 结构化来源：确认计划、明示默认、摘要（最低，永不覆盖事实）。
    for field, value in (confirmed_plan or {}).items():
        _apply_one(
            new_working, object_key="PLAN", field=field, op="SET",
            value=_json_value(value), source="CONFIRMED_PLAN", turn=turn,
            applied=applied,
        )
    for field, value in (explicit_defaults or {}).items():
        _apply_one(
            new_working, object_key="PLAN", field=field, op="SET",
            value=_json_value(value), source="EXPLICIT_DEFAULT", turn=turn,
            applied=applied,
        )
    for field, value in (summary_facts or {}).items():
        _apply_one(
            new_working, object_key="PLAN", field=field, op="SET",
            value=_json_value(value), source="SUMMARY", turn=turn,
            applied=applied,
        )

    for update in other_updates:
        key = (
            _effective_object_key(update.target, update.field, working.active_focus),
            update.field,
        )
        if key in conflicted:
            continue
        source = _PARSE_SOURCE.get(update.source, "USER_EXPLICIT")
        _apply_one(
            new_working,
            object_key=key[0],
            field=update.field,
            op=update.op,
            value=_json_value(update.value),
            source=source,
            turn=turn,
            raw_text=update.raw_text,
            revision=update.revision,
            applied=applied,
        )

    for binding in resolved_bindings:
        binding = binding.model_copy(update={"turn": turn})
        new_working.reference_bindings.append(binding)
        if len(new_working.reference_bindings) > 32:
            new_working.reference_bindings = new_working.reference_bindings[-32:]
        _apply_one(
            new_working, object_key=binding.object_key, field=binding.field,
            op="REFERENCE", value=binding.stable_id, source="USER_EXPLICIT",
            turn=turn, applied=applied,
        )
        if binding.stale:
            new_working.revalidation_required = [
                item for item in new_working.revalidation_required
                if not (item.field == binding.field and item.object_key == binding.object_key)
            ]
            new_working.revalidation_required.append(binding)
    stale_bindings = [item for item in resolved_bindings if item.stale]

    new_working.active_focus = _active_focus_update(new_working.active_focus, intents)
    if parse_result.applied:
        if intents <= _PURE_INTENTS and other_updates:
            updated_fields = {item.field for item in other_updates}
            new_working.missing_fields = [
                field for field in working.missing_fields if field not in updated_fields
            ]
            new_working.next_question_fields = [
                field
                for field in working.next_question_fields
                if field not in updated_fields
            ]
        else:
            new_working.missing_fields = list(parse_result.missing_fields)
            new_working.next_question_fields = list(parse_result.next_question_fields)

    if new_working.pending_operation is not None:
        pending = new_working.pending_operation
        expiry = _parse_expiry(pending.expires_at)
        if pending.status == "PENDING" and expiry is not None and current_now > expiry:
            pending.status = "EXPIRED"
        if "CANCEL" in intents and pending.status in {"PENDING", "PAUSED"}:
            is_pause = any(cue in parse_result.raw_text for cue in _PAUSE_CUES)
            pending.status = "PAUSED" if is_pause else "CANCELLED"
        # CONFIRM / RESUME_TASK 只记录意图，绝不自动确认或重放写操作。
        pending.confirmed = False

    new_focus = dict(focus)
    new_focus["working_memory"] = new_working.model_dump(mode="json")
    if session.display_collections or "session_memory" in focus:
        new_focus["session_memory"] = session.model_dump(mode="json")

    new_slots = dict(slots)
    for field, slot in new_working.slots.get("PLAN", {}).items():
        if field in _MIRROR_FIELDS:
            new_slots[field] = slot.value
    for change in applied:
        if change.op == "REMOVE" and change.object_key == "PLAN" and change.field in new_slots:
            new_slots.pop(change.field, None)

    focus_updated = bool(applied) or bool(resolved_bindings) or parse_result.applied
    outcome = TrackingOutcome(
        applied=applied,
        resolved_references=[item.model_copy() for item in resolved_bindings],
        stale_references=[item.model_copy() for item in stale_bindings],
        consultation_only=False,
        focus_updated=focus_updated,
        revalidation_required=bool(stale_bindings),
        write_replay_triggered=False,
        working_memory=new_working,
        session_memory=session,
    )
    return StateEvolution(
        focus=new_focus, slots=new_slots, summary=new_summary,
        result_refs=list(result_refs), outcome=outcome,
    )


__all__ = [
    "AppliedChange",
    "ClarificationRequest",
    "PendingOperation",
    "ReferenceBinding",
    "SessionMemory",
    "StateEvolution",
    "TrackedSlot",
    "TrackingOutcome",
    "WorkingMemory",
    "evolve_conversation_state",
    "object_key_for",
    "parse_session_memory",
    "parse_working_memory",
]
