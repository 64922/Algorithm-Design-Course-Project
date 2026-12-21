"""从会话焦点提取结果集/候选授权范围与结果集快照（供工具上下文绑定）。"""

from __future__ import annotations

import uuid

from app.agent.primitives import parse_uuid
from app.agent.state_stage import ConversationBinding
from app.conversation.state_models import parse_session_memory
from app.planning.result_sets import (
    PlanningResultSet,
    ResultSetCollection,
    parse_result_sets,
)


def canvas_scopes(
    binding: ConversationBinding,
) -> tuple[frozenset[uuid.UUID], frozenset[uuid.UUID], ResultSetCollection]:
    allowed_options: set[uuid.UUID] = set()
    allowed_result_sets: set[uuid.UUID] = set()
    planning_sets: list[PlanningResultSet] = []
    for result_set in parse_result_sets(
        binding.focus.get("planning_result_sets")
    ).values():
        planning_sets.append(result_set)
        allowed_result_sets.add(result_set.result_set_id)
        recommendation = result_set.planning_result.recommendation
        if recommendation is not None:
            for row in recommendation.recommended:
                allowed_options.add(row.option_id)
        for evaluation in result_set.planning_result.feasible:
            allowed_options.add(evaluation.option.option_id)
    last_canvas = binding.focus.get("last_canvas")
    if isinstance(last_canvas, dict):
        parsed_result_set = parse_uuid(last_canvas.get("result_set_id"))
        if parsed_result_set is not None:
            allowed_result_sets.add(parsed_result_set)
        raw_recommended = last_canvas.get("recommended_option_ids")
        if isinstance(raw_recommended, list):
            for raw_option in raw_recommended:
                parsed_option = parse_uuid(raw_option)
                if parsed_option is not None:
                    allowed_options.add(parsed_option)
        selected_option = parse_uuid(last_canvas.get("selected_option_id"))
        if selected_option is not None:
            allowed_options.add(selected_option)
        comparison = last_canvas.get("comparison")
        if isinstance(comparison, dict):
            comparison_set = parse_uuid(comparison.get("result_set_id"))
            if comparison_set is not None:
                allowed_result_sets.add(comparison_set)
            raw_options = comparison.get("options")
            if isinstance(raw_options, list):
                for item in raw_options:
                    if not isinstance(item, dict):
                        continue
                    parsed_option = parse_uuid(item.get("option_id"))
                    if parsed_option is not None:
                        allowed_options.add(parsed_option)
    for collection in parse_session_memory(binding.focus).display_collections:
        for display_item in collection.items:
            if display_item.kind.strip().upper() != "OPTION":
                continue
            parsed_option = parse_uuid(display_item.stable_id)
            if parsed_option is not None:
                allowed_options.add(parsed_option)
    return (
        frozenset(allowed_options),
        frozenset(allowed_result_sets),
        tuple(planning_sets),
    )


__all__ = ["canvas_scopes"]
