"""确定性退票规划：按订单号/票号/乘车人/行程段解析目标票，生成试算或退票准备任务。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.ticket_target_selection import current_fields, resolve_selection
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import EstimateFeeInput, PrepareRefundInput
from app.nlp.schemas import ParseResult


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
    selection = resolve_selection(parse_result, context, binding)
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
    fields = current_fields(parse_result)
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
