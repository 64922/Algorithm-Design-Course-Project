"""确定性订单查询规划：解析订单号/状态/出发日期并派发只读订单工具。"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from pydantic import ValidationError

from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import ListOrdersInput
from app.nlp.schemas import ParseResult

_STATUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PARTIALLY_REFUNDED", re.compile(r"部分退票|部分退款|部分退")),
    ("REFUNDED", re.compile(r"已退票|已退款|全退|退票的订单|退票订单")),
    ("COMPLETED", re.compile(r"已完成|已结束|完成的订单")),
    ("ISSUED", re.compile(r"已出票|未出行|待出行|待出发")),
)


def _status_from_text(text: str) -> str | None:
    for status, pattern in _STATUS_PATTERNS:
        if pattern.search(text):
            return status
    return None


def _date_text(value: object) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        stripped = value.strip()
        try:
            return date.fromisoformat(stripped).isoformat()
        except ValueError:
            return None
    return None


def build_order_query_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    context: AgentContext,
    registry: Any,
) -> TaskDefinition | None:
    current_fields: dict[str, object] = (
        {update.field: update.value for update in parse_result.normalized_fields}
        if parse_result.applied
        else {}
    )
    raw_reference = current_fields.get("order_reference")
    reference = (
        raw_reference.strip()
        if isinstance(raw_reference, str) and raw_reference.strip()
        else None
    )
    if reference is not None and registry.is_available("get_order_details"):
        direct = context.order_references.get(reference.upper())
        if direct is None:
            direct = context.order_references.get(reference)
        if direct is not None:
            return TaskDefinition(
                task_id="get_order_details",
                tool="get_order_details",
                params={"order_id": str(direct)},
            )
    if not registry.is_available("list_orders"):
        return None
    params: dict[str, object] = {}
    if reference is not None:
        params["query"] = reference
    status = _status_from_text(parse_result.raw_text)
    if status is not None:
        params["status"] = status
    departure_text = _date_text(current_fields.get("departure_date"))
    if departure_text is not None:
        params["departure_date"] = departure_text
    try:
        ListOrdersInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(
        task_id="list_orders", tool="list_orders", params=params
    )


__all__ = ["build_order_query_task"]
