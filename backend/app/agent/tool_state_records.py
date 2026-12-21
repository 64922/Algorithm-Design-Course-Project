"""从真实受控工具结果生成会话展示记录与待确认报价（不伪造、不重放写操作）。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import JsonValue, ValidationError

from app.agent.tool_outcome import TaskExecutionOutcome
from app.agent.tool_schemas import (
    ModifyTripOutput,
    PlanTripOutput,
    PrepareBookingOutput,
    PrepareChangeOutput,
    PrepareRefundOutput,
    SearchTrainsOutput,
)
from app.conversation.display_refs import (
    DisplayCollection,
    DisplayItem,
    create_display_collection,
    merge_display_collections,
)
from app.conversation.state_models import (
    PendingOperation,
    SessionMemory,
    WorkingMemory,
    parse_session_memory,
    parse_working_memory,
)
from app.planning.canvas import CanvasData
from app.planning.result_sets import (
    PlanningResultSet,
    build_result_set,
    merge_result_sets,
)

DEFAULT_DISPLAY_TTL = timedelta(minutes=30)
_PREPARE_OUTPUTS = {
    "prepare_booking": PrepareBookingOutput,
    "prepare_refund": PrepareRefundOutput,
    "prepare_change": PrepareChangeOutput,
}


@dataclass(frozen=True)
class ToolStateRecords:
    display_collections: tuple[DisplayCollection, ...] = ()
    pending_operations: tuple[PendingOperation, ...] = ()
    canvas: CanvasData | None = None
    focus_updates: dict[str, Any] = field(default_factory=dict)
    planning_sets: tuple[PlanningResultSet, ...] = ()
    pending_operation_update: PendingOperation | None = None
    order_refs: tuple[dict[str, Any], ...] = ()


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _success_payload(outcome: TaskExecutionOutcome) -> dict[str, Any] | None:
    result = outcome.result
    if result is None or outcome.status != "COMPLETED":
        return None
    payload = result.model_dump(mode="json")
    if payload.get("status") != "SUCCESS" or not isinstance(payload.get("data"), dict):
        return None
    return payload


def _plan_option_fields(
    evaluation: Any,
    tags: Sequence[str],
) -> dict[str, JsonValue]:
    train_numbers: list[JsonValue] = []
    segment_rows: list[JsonValue] = []
    first_departure: str | None = None
    last_arrival: str | None = None
    for segment in sorted(
        evaluation.option.segments, key=lambda item: item.segment_position
    ):
        legs = sorted(segment.legs, key=lambda item: item.position)
        if not legs:
            continue
        first = legs[0].service_snapshot
        last = legs[-1].service_snapshot
        segment_trains: list[JsonValue] = [
            leg.service_snapshot.train_number for leg in legs
        ]
        for train_number in segment_trains:
            train_numbers.append(train_number)
        departure = _aware_utc(first.departure_at).isoformat()
        arrival = _aware_utc(last.arrival_at).isoformat()
        if first_departure is None:
            first_departure = departure
        last_arrival = arrival
        segment_rows.append(
            {
                "segment_position": segment.segment_position,
                "train_numbers": segment_trains,
                "departure_at": departure,
                "arrival_at": arrival,
            }
        )
    fields: dict[str, JsonValue] = {
        "train_numbers": train_numbers,
        "train_number": train_numbers[0] if train_numbers else "",
        "departure_at": first_departure,
        "arrival_at": last_arrival,
        "total_price_fen": evaluation.total_price_fen,
        "total_travel_minutes": evaluation.total_travel_minutes,
        "transfer_count": evaluation.transfer_count,
        "tags": list(tags),
        "segments": segment_rows,
    }
    return fields


def _collection_from_planning(
    planning: Any,
    result_set_id: object,
    ttl: timedelta,
) -> DisplayCollection | None:
    entries: list[tuple[Any, list[str]]] = []
    recommendation = planning.recommendation
    if recommendation is not None and recommendation.recommended:
        entries = [
            (row.evaluation, [tag.value for tag in row.tags])
            for row in recommendation.recommended
        ]
    else:
        entries = [(evaluation, []) for evaluation in planning.feasible]
    items: list[DisplayItem] = []
    seen: set[str] = set()
    for evaluation, tags in entries:
        stable_id = str(evaluation.option.option_id)
        if stable_id in seen:
            continue
        seen.add(stable_id)
        items.append(
            DisplayItem(
                position=len(items) + 1,
                stable_id=stable_id,
                kind="OPTION",
                fields=_plan_option_fields(evaluation, tags),
            )
        )
    if not items:
        return None
    queried_at = _aware_utc(planning.queried_at)
    return create_display_collection(
        str(result_set_id),
        items,
        kind="CANDIDATE",
        source=planning.source.value,
        queried_at=queried_at,
        expires_at=queried_at + ttl,
    )


def _plan_trip_collection(
    outcome: TaskExecutionOutcome, ttl: timedelta
) -> DisplayCollection | None:
    payload = _success_payload(outcome)
    if payload is None:
        return None
    if outcome.task.tool == "plan_trip":
        try:
            plan_output = PlanTripOutput.model_validate(payload)
        except ValidationError:
            return None
        if plan_output.data is None:
            return None
        return _collection_from_planning(
            plan_output.data.planning_result,
            plan_output.data.result_set_id,
            ttl,
        )
    try:
        modify_output = ModifyTripOutput.model_validate(payload)
    except ValidationError:
        return None
    if modify_output.data is None or modify_output.data.planning_result is None:
        return None
    fallback_id = (
        modify_output.data.canvas.plan_id
        if modify_output.data.canvas is not None
        else modify_output.data.trip_id
    )
    return _collection_from_planning(
        modify_output.data.planning_result,
        modify_output.data.result_set_id or fallback_id,
        ttl,
    )


def _search_trains_collection(
    outcome: TaskExecutionOutcome, ttl: timedelta
) -> DisplayCollection | None:
    payload = _success_payload(outcome)
    if payload is None:
        return None
    try:
        output = SearchTrainsOutput.model_validate(payload)
    except ValidationError:
        return None
    if output.data is None or not output.data.items:
        return None
    queried_at = _aware_utc(output.data.queried_at)
    params_key = json.dumps(
        outcome.task.params, ensure_ascii=False, sort_keys=True, default=str
    )
    result_set_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"railmind:search_trains:{outcome.task.task_id}:{params_key}:"
            f"{queried_at.isoformat()}",
        )
    )
    items: list[DisplayItem] = []
    seen: set[str] = set()
    for train in output.data.items:
        stable_id = str(train.candidate_id)
        if stable_id in seen:
            continue
        seen.add(stable_id)
        seats: list[JsonValue] = [
            {
                "seat_type": seat.seat_type.value,
                "price_fen": seat.price_fen,
                "availability": seat.availability.value,
                "remaining": seat.remaining,
            }
            for seat in train.seats
        ]
        items.append(
            DisplayItem(
                position=len(items) + 1,
                stable_id=stable_id,
                kind="TRAIN",
                fields={
                    "train_number": train.train_number,
                    "train_type": train.train_type.value,
                    "origin_station": train.origin_station.name,
                    "destination_station": train.destination_station.name,
                    "departure_at": _aware_utc(train.departure_at).isoformat(),
                    "arrival_at": _aware_utc(train.arrival_at).isoformat(),
                    "duration_minutes": train.duration_minutes,
                    "seats": seats,
                    "queried_at": _aware_utc(train.queried_at).isoformat(),
                },
            )
        )
    if not items:
        return None
    return create_display_collection(
        result_set_id,
        items,
        kind="TRAIN",
        source=output.data.source.value,
        queried_at=queried_at,
        expires_at=queried_at + ttl,
    )


def _pending_operation(outcome: TaskExecutionOutcome) -> PendingOperation | None:
    model = _PREPARE_OUTPUTS.get(outcome.task.tool)
    if model is None:
        return None
    payload = _success_payload(outcome)
    if payload is None:
        return None
    try:
        output = model.model_validate(payload)
    except ValidationError:
        return None
    quote = output.data
    if quote is None or quote.status != "PENDING":
        return None
    expires_at = (
        _aware_utc(quote.expires_at).isoformat() if quote.expires_at is not None else None
    )
    return PendingOperation(
        operation_id=str(quote.operation_id),
        operation_type=quote.quote_type,
        status="PENDING",
        targets=[str(item) for item in quote.targets],
        quote={
            "quote_type": quote.quote_type,
            "fee_fen": quote.fee_fen,
            "total_amount_fen": quote.total_amount_fen,
            "difference_fen": quote.difference_fen,
            "status": quote.status,
            "plan_id": str(quote.plan_id) if quote.plan_id is not None else None,
            "revision": quote.revision,
            "option_id": str(quote.option_id) if quote.option_id is not None else None,
            "ticket_count": len(quote.tickets),
            "passenger_count": len(quote.passengers),
            "sources": [source.value for source in quote.sources],
            "segment_positions": list(quote.segment_positions),
            "impact_summary": quote.impact.summary if quote.impact is not None else None,
            "order_id": str(quote.order_id) if quote.order_id is not None else None,
            "order_number": quote.order_number,
            "fee_rule_version": quote.fee_rule_version,
            "fee_rule_source": quote.fee_rule_source,
        },
        expected_revision=quote.revision if quote.revision is not None else 1,
        expires_at=expires_at,
        confirmed=False,
    )


def _canvas_update(outcome: TaskExecutionOutcome) -> CanvasData | None:
    payload = _success_payload(outcome)
    if payload is None:
        return None
    try:
        if outcome.task.tool == "plan_trip":
            plan_output = PlanTripOutput.model_validate(payload)
            return plan_output.data.canvas if plan_output.data is not None else None
        if outcome.task.tool == "modify_trip":
            modify_output = ModifyTripOutput.model_validate(payload)
            return (
                modify_output.data.canvas if modify_output.data is not None else None
            )
    except ValidationError:
        return None
    return None


def _planning_set_update(outcome: TaskExecutionOutcome) -> PlanningResultSet | None:
    payload = _success_payload(outcome)
    if payload is None:
        return None
    plan: Any = None
    planning_result: Any = None
    result_set_id: Any = None
    try:
        if outcome.task.tool == "plan_trip":
            plan_output = PlanTripOutput.model_validate(payload)
            if plan_output.data is None:
                return None
            plan = plan_output.data.plan
            planning_result = plan_output.data.planning_result
            result_set_id = plan_output.data.result_set_id
        elif outcome.task.tool == "modify_trip":
            modify_output = ModifyTripOutput.model_validate(payload)
            if modify_output.data is None:
                return None
            plan = modify_output.data.plan
            planning_result = modify_output.data.planning_result
            result_set_id = modify_output.data.result_set_id
    except ValidationError:
        return None
    if plan is None or planning_result is None or result_set_id is None:
        return None
    try:
        return build_result_set(plan, planning_result, result_set_id)
    except (ValidationError, ValueError):
        return None


def build_tool_state_records(
    outcomes: Sequence[TaskExecutionOutcome],
    *,
    display_ttl: timedelta = DEFAULT_DISPLAY_TTL,
) -> ToolStateRecords:
    """仅从成功/非取消的真实工具输出提取展示映射、待确认报价与画布。"""
    collections: list[DisplayCollection] = []
    pendings: list[PendingOperation] = []
    planning_sets: list[PlanningResultSet] = []
    canvas: CanvasData | None = None
    for outcome in outcomes:
        if outcome.status != "COMPLETED":
            continue
        if outcome.task.tool in {"plan_trip", "modify_trip"}:
            collection = _plan_trip_collection(outcome, display_ttl)
            if collection is not None:
                collections.append(collection)
            update = _canvas_update(outcome)
            if update is not None:
                canvas = update
            result_set = _planning_set_update(outcome)
            if result_set is not None:
                planning_sets.append(result_set)
        elif outcome.task.tool == "search_trains":
            collection = _search_trains_collection(outcome, display_ttl)
            if collection is not None:
                collections.append(collection)
        if outcome.task.tool in _PREPARE_OUTPUTS:
            pending = _pending_operation(outcome)
            if pending is not None:
                pendings.append(pending)
    return ToolStateRecords(
        display_collections=tuple(collections),
        pending_operations=tuple(pendings),
        canvas=canvas,
        planning_sets=tuple(planning_sets),
    )


def apply_tool_records(
    working: WorkingMemory,
    session: SessionMemory,
    records: ToolStateRecords,
) -> tuple[WorkingMemory, SessionMemory]:
    """把工具记录合并到工作记忆/会话记忆，不确认、不重放、不覆盖旧展示版本。"""
    if records.display_collections:
        merged, active = merge_display_collections(
            list(session.display_collections), list(records.display_collections)
        )
        session = session.model_copy(
            update={
                "display_collections": merged,
                "active_collection_id": active or session.active_collection_id,
            }
        )
    if records.pending_operations:
        pending = records.pending_operations[-1].model_copy(
            update={"confirmed": False}
        )
        working = working.model_copy(update={"pending_operation": pending})
    if records.pending_operation_update is not None:
        working = working.model_copy(
            update={"pending_operation": records.pending_operation_update}
        )
    return working, session


def apply_tool_records_to_state(
    focus: dict[str, Any],
    result_refs: list[dict[str, Any]],
    records: ToolStateRecords,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    updated = dict(focus)
    if records.focus_updates:
        updated.update(records.focus_updates)
    if (
        records.display_collections
        or records.pending_operations
        or records.pending_operation_update is not None
    ):
        working = parse_working_memory(updated)
        session = parse_session_memory(updated)
        working, session = apply_tool_records(working, session, records)
        if records.pending_operations or records.pending_operation_update is not None:
            updated["working_memory"] = working.model_dump(mode="json")
        if records.display_collections or "session_memory" in updated:
            updated["session_memory"] = session.model_dump(mode="json")
    if records.planning_sets:
        updated["planning_result_sets"] = merge_result_sets(
            updated.get("planning_result_sets"), records.planning_sets
        )
    refs = list(result_refs)
    for item in records.order_refs:
        normalized_kind = str(item.get("kind", "")).strip().lower()
        if normalized_kind == "order" and any(
            str(existing.get("kind", "")).strip().lower() == "order"
            and existing.get("id") == item.get("id")
            for existing in refs
        ):
            continue
        refs.append(dict(item))
    if records.canvas is not None:
        canvas = records.canvas
        updated["last_canvas"] = canvas.model_dump(mode="json")
        updated["active_plan"] = {
            "trip_id": str(canvas.plan_id),
            "revision": canvas.revision,
        }
        refs.append(
            {
                "kind": "trip",
                "id": str(canvas.plan_id),
                "revision": canvas.revision,
            }
        )
    return updated, refs


__all__ = [
    "DEFAULT_DISPLAY_TTL",
    "ToolStateRecords",
    "apply_tool_records",
    "apply_tool_records_to_state",
    "build_tool_state_records",
]
