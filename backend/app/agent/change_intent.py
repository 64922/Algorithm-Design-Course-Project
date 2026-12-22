"""确定性改签规划：绑定目标票与确切替代车次，生成试算或改签准备任务。"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from pydantic import ValidationError

from app.agent.refund_intent import (
    _INVALID,
    _current_fields,
    _order_reference,
    _resolve_selection,
)
from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.ticketing_context import ChangeCandidateItem, TicketScopeItem
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import (
    EstimateFeeInput,
    PrepareChangeInput,
    TicketReplacement,
)
from app.core.time import SHANGHAI_TZ
from app.nlp.schemas import ParseResult
from app.railway.enums import SeatType

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_EXPLICIT_RE = re.compile(
    rf"车票\s+(?P<ticket>{_UUID})\s+替代(?:车次)?\s+(?P<cand>{_UUID})"
    rf"\s+席别\s+(?P<seat>[A-Z_]+)"
)
_TRAIN_RE = re.compile(r"(?<![A-Za-z0-9])([GDCZTK]\d{1,5})(?![A-Za-z0-9])")
_SEAT_LABELS = {
    "商务座": SeatType.BUSINESS_CLASS,
    "一等座": SeatType.FIRST_CLASS,
    "二等座": SeatType.SECOND_CLASS,
    "软卧": SeatType.SOFT_SLEEPER,
    "硬卧": SeatType.HARD_SLEEPER,
    "硬座": SeatType.HARD_SEAT,
    "无座": SeatType.NO_SEAT,
}


def _session_time(parse_result: ParseResult) -> datetime | None:
    try:
        value = datetime.fromisoformat(parse_result.session_time)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=SHANGHAI_TZ)
    return value


def _candidate_map(
    context: AgentContext,
) -> dict[tuple[uuid.UUID, str], ChangeCandidateItem]:
    result: dict[tuple[uuid.UUID, str], ChangeCandidateItem] = {}
    for item in context.change_candidates:
        result[(item.candidate_id, item.seat_type)] = item
    return result


def _scope_map(context: AgentContext) -> dict[uuid.UUID, TicketScopeItem]:
    return {item.ticket_id: item for item in context.ticket_scope}


def _parse_explicit(
    raw_text: str,
) -> list[tuple[uuid.UUID, uuid.UUID, SeatType]] | None | object:
    matches = list(_EXPLICIT_RE.finditer(raw_text))
    if not matches:
        return None
    pairs: list[tuple[uuid.UUID, uuid.UUID, SeatType]] = []
    for match in matches:
        try:
            ticket_id = uuid.UUID(match.group("ticket"))
            candidate_id = uuid.UUID(match.group("cand"))
            seat_type = SeatType(match.group("seat"))
        except ValueError:
            return _INVALID
        pairs.append((ticket_id, candidate_id, seat_type))
    return pairs


def _explicit_selection(
    parse_result: ParseResult,
    fields: dict[str, object],
    context: AgentContext,
    pairs: list[tuple[uuid.UUID, uuid.UUID, SeatType]],
) -> tuple[uuid.UUID, list[uuid.UUID]] | None:
    scope = _scope_map(context)
    ticket_ids = [item[0] for item in pairs]
    if len(set(ticket_ids)) != len(ticket_ids):
        return None
    if any(ticket_id not in scope for ticket_id in ticket_ids):
        return None
    order_ids = {scope[ticket_id].order_id for ticket_id in ticket_ids}
    if len(order_ids) != 1:
        return None
    order_id = next(iter(order_ids))
    explicit_ref = _order_reference(fields, context)
    if explicit_ref is _INVALID:
        return None
    if isinstance(explicit_ref, uuid.UUID) and explicit_ref != order_id:
        return None
    if any(scope[ticket_id].status != "ISSUED" for ticket_id in ticket_ids):
        return None
    return order_id, ticket_ids


def _explicit_replacements(
    selected_ids: list[uuid.UUID],
    pairs: list[tuple[uuid.UUID, uuid.UUID, SeatType]],
    context: AgentContext,
) -> list[TicketReplacement] | None:
    if set(item[0] for item in pairs) != set(selected_ids):
        return None
    candidates = _candidate_map(context)
    scope = _scope_map(context)
    replacements: list[TicketReplacement] = []
    for ticket_id, candidate_id, seat_type in pairs:
        candidate = candidates.get((candidate_id, seat_type.value))
        if candidate is None:
            return None
        item = scope.get(ticket_id)
        if item is None:
            return None
        if (
            item.origin_station_code
            and candidate.origin_station_code != item.origin_station_code
        ):
            return None
        if (
            item.destination_station_code
            and candidate.destination_station_code != item.destination_station_code
        ):
            return None
        replacements.append(
            TicketReplacement(
                ticket_id=ticket_id,
                candidate_id=candidate_id,
                seat_type=seat_type,
            )
        )
    return replacements


def _requested_seat(
    raw_text: str, fields: dict[str, object]
) -> SeatType | None | object:
    raw = fields.get("seat_type")
    if isinstance(raw, str) and raw:
        try:
            return SeatType(raw)
        except ValueError:
            return _INVALID
    raw_list = fields.get("seat_types")
    if isinstance(raw_list, list) and raw_list:
        values = []
        for item in raw_list:
            if not isinstance(item, str):
                return _INVALID
            try:
                values.append(SeatType(item))
            except ValueError:
                return _INVALID
        if len(set(values)) != 1:
            return _INVALID
        return values[0]
    found = {seat for label, seat in _SEAT_LABELS.items() if label in raw_text}
    if len(found) > 1:
        return _INVALID
    if found:
        return next(iter(found))
    return None


def _train_numbers(raw_text: str, fields: dict[str, object]) -> list[str]:
    numbers: list[str] = []
    for match in _TRAIN_RE.finditer(raw_text.upper()):
        if match.group(1) not in numbers:
            numbers.append(match.group(1))
    raw = fields.get("train_number")
    if isinstance(raw, str) and raw.upper() not in numbers:
        numbers.append(raw.upper())
    return numbers


def _requested_date(fields: dict[str, object]) -> date | None | object:
    raw = fields.get("departure_date")
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return _INVALID
    return _INVALID


def _natural_replacements(
    parse_result: ParseResult,
    fields: dict[str, object],
    selected_ids: list[uuid.UUID],
    context: AgentContext,
) -> list[TicketReplacement] | None:
    numbers = _train_numbers(parse_result.raw_text, fields)
    if len(numbers) != 1:
        return None
    train_number = numbers[0]
    requested_seat = _requested_seat(parse_result.raw_text, fields)
    if requested_seat is _INVALID:
        return None
    requested_date = _requested_date(fields)
    if requested_date is _INVALID:
        return None
    now = _session_time(parse_result)
    scope = _scope_map(context)
    candidates = _candidate_map(context)
    replacements: list[TicketReplacement] = []
    for ticket_id in selected_ids:
        item = scope.get(ticket_id)
        if item is None:
            return None
        seat_values = (
            {requested_seat.value}
            if isinstance(requested_seat, SeatType)
            else {item.seat_type}
            if item.seat_type
            else set()
        )
        matches: list[ChangeCandidateItem] = []
        for (_candidate_id, seat_type), candidate in candidates.items():
            if candidate.train_number.upper() != train_number:
                continue
            if seat_type not in seat_values:
                continue
            if item.origin_station_code and (
                candidate.origin_station_code != item.origin_station_code
            ):
                continue
            if item.destination_station_code and (
                candidate.destination_station_code != item.destination_station_code
            ):
                continue
            if now is not None and candidate.departure_at <= now:
                continue
            if isinstance(requested_date, date):
                local_date = candidate.departure_at.astimezone(SHANGHAI_TZ).date()
                if local_date != requested_date:
                    continue
            matches.append(candidate)
        if len(matches) != 1:
            return None
        chosen = matches[0]
        replacements.append(
            TicketReplacement(
                ticket_id=ticket_id,
                candidate_id=chosen.candidate_id,
                seat_type=SeatType(chosen.seat_type),
            )
        )
    return replacements


def _resolve_replacements(
    parse_result: ParseResult,
    fields: dict[str, object],
    selected_ids: list[uuid.UUID],
    context: AgentContext,
) -> list[TicketReplacement] | None:
    explicit = _parse_explicit(parse_result.raw_text)
    if explicit is _INVALID:
        return None
    if isinstance(explicit, list):
        return _explicit_replacements(selected_ids, explicit, context)
    return _natural_replacements(parse_result, fields, selected_ids, context)


def _selection(
    parse_result: ParseResult,
    fields: dict[str, object],
    context: AgentContext,
    binding: ConversationBinding | None,
) -> tuple[uuid.UUID, list[uuid.UUID]] | None:
    if not context.ticket_scope:
        return None
    explicit = _parse_explicit(parse_result.raw_text)
    if explicit is _INVALID:
        return None
    if isinstance(explicit, list):
        return _explicit_selection(parse_result, fields, context, explicit)
    return _resolve_selection(parse_result, context, binding)


def _build_task(
    *,
    tool: str,
    parse_result: ParseResult,
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None,
) -> TaskDefinition | None:
    if not registry.is_available(tool):
        return None
    fields = _current_fields(parse_result)
    selection = _selection(parse_result, fields, context, binding)
    if selection is None:
        return None
    order_id, ticket_ids = selection
    replacements = _resolve_replacements(parse_result, fields, ticket_ids, context)
    if replacements is None:
        return None
    ordered_replacements = sorted(
        replacements, key=lambda item: ticket_ids.index(item.ticket_id)
    )
    if tool == "estimate_fee":
        params: dict[str, object] = {
            "order_id": str(order_id),
            "ticket_ids": [str(ticket_id) for ticket_id in ticket_ids],
            "action": "CHANGE",
            "replacements": [
                item.model_dump(mode="json") for item in ordered_replacements
            ],
        }
        try:
            EstimateFeeInput.model_validate(params)
        except ValidationError:
            return None
        return TaskDefinition(task_id=tool, tool=tool, params=params)
    params = {
        "order_id": str(order_id),
        "ticket_ids": [str(ticket_id) for ticket_id in ticket_ids],
        "replacements": [
            item.model_dump(mode="json") for item in ordered_replacements
        ],
    }
    try:
        PrepareChangeInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id=tool, tool=tool, params=params)


def build_change_estimate_task(
    parse_result: ParseResult,
    _fields: dict[str, object],
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None = None,
) -> TaskDefinition | None:
    fields = _current_fields(parse_result)
    action = fields.get("fee_action")
    if action is not None and str(action).upper() != "CHANGE":
        return None
    if action is None and not re.search(r"改签|改了", parse_result.raw_text):
        return None
    return _build_task(
        tool="estimate_fee",
        parse_result=parse_result,
        context=context,
        registry=registry,
        binding=binding,
    )


def build_prepare_change_task(
    parse_result: ParseResult,
    _fields: dict[str, object],
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None = None,
) -> TaskDefinition | None:
    return _build_task(
        tool="prepare_change",
        parse_result=parse_result,
        context=context,
        registry=registry,
        binding=binding,
    )


__all__ = ["build_change_estimate_task", "build_prepare_change_task"]
