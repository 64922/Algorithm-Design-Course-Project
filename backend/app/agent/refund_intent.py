"""确定性退票规划：按订单号/票号/乘车人/行程段解析目标票，生成试算或退票准备任务。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.ticketing_context import TicketScopeItem
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import EstimateFeeInput, PrepareRefundInput
from app.nlp.schemas import ParseResult
from app.railway.catalog import PLANNED_CITIES, STATION_NAMES

_CN_DIGITS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_ORDINAL_RE = re.compile(r"第(?P<n>[一二两三四五六七八九十\d]+)(?:段|程|个行程段)")
_KNOWN_LOCATIONS = sorted(
    set(PLANNED_CITIES) | set(STATION_NAMES.values()), key=len, reverse=True
)
_ALL_PASSENGERS_RE = re.compile(r"所有人|全部人|全员|大家|每个人|全部乘客")
_SELF_RE = re.compile(r"本人|我自己|自己|我的")
_INVALID = object()


def _cn_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    return _CN_DIGITS.get(token)


def _current_fields(parse_result: ParseResult) -> dict[str, object]:
    if not parse_result.applied:
        return {}
    return {update.field: update.value for update in parse_result.normalized_fields}


def _parse_uuid(raw: object) -> uuid.UUID | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return uuid.UUID(raw.strip())
    except ValueError:
        return None


def _order_reference(fields: dict[str, object], context: AgentContext) -> object:
    raw = fields.get("order_reference")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return _INVALID
    reference = raw.strip()
    direct = context.order_references.get(reference.upper())
    if direct is None:
        direct = context.order_references.get(reference)
    return direct if direct is not None else _INVALID


def _explicit_tickets(
    raw_text: str, context: AgentContext
) -> tuple[uuid.UUID, list[uuid.UUID]] | None | object:
    tokens: list[uuid.UUID] = []
    for match in _UUID_RE.finditer(raw_text):
        try:
            parsed = uuid.UUID(match.group(0))
        except ValueError:
            continue
        if parsed not in tokens:
            tokens.append(parsed)
    if not tokens:
        return None
    scope = {item.ticket_id: item for item in context.ticket_scope}
    if any(ticket_id not in scope for ticket_id in tokens):
        return _INVALID
    order_ids = {scope[ticket_id].order_id for ticket_id in tokens}
    if len(order_ids) != 1:
        return _INVALID
    return next(iter(order_ids)), tokens


def _segment_filter(
    raw_text: str, items: list[TicketScopeItem]
) -> list[int] | None:
    positions = sorted({item.segment_position for item in items})
    constraints: list[set[int]] = []
    has_out = "去程" in raw_text
    has_return = bool(re.search(r"返程|回程|回来", raw_text))
    if has_out or has_return:
        if has_out and has_return:
            constraints.append(set(positions))
        elif has_out:
            constraints.append({positions[0]})
        else:
            if len(positions) < 2:
                return None
            constraints.append({positions[-1]})
    wanted: set[int] = set()
    for match in _ORDINAL_RE.finditer(raw_text):
        value = _cn_number(match.group("n"))
        if value is None or value not in positions:
            return None
        wanted.add(value)
    if wanted:
        constraints.append(wanted)
    od_matches: set[int] = set()
    for position in positions:
        segment_items = [item for item in items if item.segment_position == position]
        origins = {
            value
            for item in segment_items
            for value in (item.origin_city, item.origin_station_name)
            if value
        }
        destinations = {
            value
            for item in segment_items
            for value in (item.destination_city, item.destination_station_name)
            if value
        }
        for origin in origins:
            for destination in destinations:
                for connector in ("到", "至", "去", "-", "→"):
                    if f"{origin}{connector}{destination}" in raw_text:
                        od_matches.add(position)
    segment_endpoints: dict[int, tuple[set[str], set[str]]] = {}
    for position in positions:
        segment_items = [item for item in items if item.segment_position == position]
        segment_endpoints[position] = (
            {
                value
                for item in segment_items
                for value in (item.origin_city, item.origin_station_name)
                if value
            },
            {
                value
                for item in segment_items
                for value in (item.destination_city, item.destination_station_name)
                if value
            },
        )
    for origin_text in _KNOWN_LOCATIONS:
        for destination_text in _KNOWN_LOCATIONS:
            if origin_text == destination_text:
                continue
            for connector in ("到", "至", "去"):
                if f"{origin_text}{connector}{destination_text}" not in raw_text:
                    continue
                matched_positions = {
                    position
                    for position, (origins, destinations) in segment_endpoints.items()
                    if origin_text in origins and destination_text in destinations
                }
                if not matched_positions:
                    return None
                od_matches |= matched_positions
    if od_matches:
        constraints.append(od_matches)
    if not constraints:
        if re.search(r"段|区间", raw_text):
            return None
        return positions
    selected = set(constraints[0])
    for item in constraints[1:]:
        selected &= item
    if not selected:
        return None
    return sorted(selected)


def _select_in_order(
    items: list[TicketScopeItem],
    raw_text: str,
    fields: dict[str, object],
) -> list[TicketScopeItem]:
    issued = [item for item in items if item.status == "ISSUED"]
    if not issued:
        return []
    known_names = {item.passenger_name for item in items if item.passenger_name}
    target_passenger = fields.get("target_passenger")
    if (
        isinstance(target_passenger, str)
        and target_passenger
        and target_passenger not in known_names
        and target_passenger not in {"本人", "我", "自己"}
    ):
        return []
    for token in re.findall(
        r"(?:^|[退给帮为和与、,，\s])(?P<who>小[\u4e00-\u9fff]|老[\u4e00-\u9fff])",
        raw_text,
    ):
        if token not in known_names:
            return []
    for token in re.findall(r"(?P<who>小[\u4e00-\u9fff])的", raw_text):
        if token not in known_names and token != "小时":
            return []
    selected_passengers = {
        item.passenger_id
        for item in issued
        if item.passenger_name and item.passenger_name in raw_text
    }
    self_marker = bool(_SELF_RE.search(raw_text)) or target_passenger == "本人"
    if self_marker:
        self_ids = {
            item.passenger_id for item in issued if item.passenger_position == 1
        }
        if not self_ids:
            return []
        selected_passengers |= self_ids
    if _ALL_PASSENGERS_RE.search(raw_text):
        selected_passengers = {item.passenger_id for item in issued}
    elif not selected_passengers:
        selected_passengers = {item.passenger_id for item in issued}
    segments = _segment_filter(raw_text, items)
    if segments is None:
        return []
    selected = [
        item
        for item in issued
        if item.passenger_id in selected_passengers
        and item.segment_position in segments
    ]
    selected.sort(
        key=lambda item: (
            item.segment_position,
            item.leg_position,
            item.passenger_position,
            item.ticket_id.hex,
        )
    )
    return selected


def _resolve_selection(
    parse_result: ParseResult,
    context: AgentContext,
    binding: ConversationBinding | None,
) -> tuple[uuid.UUID, list[uuid.UUID]] | None:
    if not context.ticket_scope:
        return None
    fields = _current_fields(parse_result)
    explicit_ref = _order_reference(fields, context)
    if explicit_ref is _INVALID:
        return None
    explicit = _explicit_tickets(parse_result.raw_text, context)
    if explicit is _INVALID:
        return None
    if isinstance(explicit, tuple):
        order_id, ticket_ids = explicit
        if isinstance(explicit_ref, uuid.UUID) and explicit_ref != order_id:
            return None
        return order_id, ticket_ids
    order_ids = sorted({item.order_id for item in context.ticket_scope}, key=lambda x: x.hex)
    if isinstance(explicit_ref, uuid.UUID):
        if explicit_ref not in order_ids:
            return None
        order_ids = [explicit_ref]
    matches: list[tuple[uuid.UUID, list[uuid.UUID]]] = []
    for order_id in order_ids:
        items = [item for item in context.ticket_scope if item.order_id == order_id]
        selected = _select_in_order(items, parse_result.raw_text, fields)
        if selected:
            matches.append((order_id, [item.ticket_id for item in selected]))
    if isinstance(explicit_ref, uuid.UUID):
        return matches[0] if len(matches) == 1 else None
    if len(matches) == 1:
        return matches[0]
    if not matches:
        return None
    if binding is not None:
        for ref in reversed(binding.result_refs):
            if ref.kind.strip().lower() != "order":
                continue
            try:
                order_id = uuid.UUID(ref.id)
            except ValueError:
                continue
            for candidate_order, ticket_ids in matches:
                if candidate_order == order_id:
                    return candidate_order, ticket_ids
    return None


def _build_task(
    *,
    tool: str,
    parse_result: ParseResult,
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None,
    params_extra: dict[str, object] | None = None,
) -> TaskDefinition | None:
    if not registry.is_available(tool):
        return None
    selection = _resolve_selection(parse_result, context, binding)
    if selection is None:
        return None
    order_id, ticket_ids = selection
    params: dict[str, object] = {
        "order_id": str(order_id),
        "ticket_ids": [str(ticket_id) for ticket_id in ticket_ids],
    }
    if params_extra:
        params.update(params_extra)
    try:
        if tool == "estimate_fee":
            EstimateFeeInput.model_validate(params)
        else:
            PrepareRefundInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id=tool, tool=tool, params=params)


def build_estimate_fee_task(
    parse_result: ParseResult,
    _fields: dict[str, object],
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None = None,
) -> TaskDefinition | None:
    fields = _current_fields(parse_result)
    action = fields.get("fee_action")
    if action is not None and str(action).upper() != "REFUND":
        return None
    if action is None and "退" not in parse_result.raw_text:
        return None
    return _build_task(
        tool="estimate_fee",
        parse_result=parse_result,
        context=context,
        registry=registry,
        binding=binding,
        params_extra={"action": "REFUND"},
    )


def build_prepare_refund_task(
    parse_result: ParseResult,
    _fields: dict[str, object],
    context: AgentContext,
    registry: Any,
    binding: ConversationBinding | None = None,
) -> TaskDefinition | None:
    return _build_task(
        tool="prepare_refund",
        parse_result=parse_result,
        context=context,
        registry=registry,
        binding=binding,
    )


__all__ = ["build_estimate_fee_task", "build_prepare_refund_task"]
