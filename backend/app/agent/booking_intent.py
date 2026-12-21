"""确定性购票规划：基于当前绑定计划、画布选中方案与所选乘车人生成 prepare_booking 任务。"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_schemas import PrepareBookingInput
from app.agent.trip_plan_fields import _active_plan_ref
from app.nlp.schemas import ParseResult


def _uuid_value(raw: object) -> uuid.UUID | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _canvas_passengers(canvas: dict[str, Any]) -> list[dict[str, Any]]:
    raw = canvas.get("passengers")
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        parsed_id = _uuid_value(item.get("id"))
        name = item.get("display_name")
        position = item.get("position")
        if (
            parsed_id is None
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(position, int)
            or isinstance(position, bool)
        ):
            return []
        result.append(
            {"id": parsed_id, "display_name": name.strip(), "position": position}
        )
    result.sort(key=lambda row: row["position"])
    return result


def _select_passengers(
    raw_text: str, passengers: list[dict[str, Any]], count: object
) -> list[uuid.UUID] | None:
    if not passengers:
        return None
    explicit = [
        item
        for item in passengers
        if item["display_name"] in raw_text
    ]
    requested_count = (
        count
        if isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= 5
        else None
    )
    if explicit:
        if requested_count is not None and requested_count != len(explicit):
            return None
        return [item["id"] for item in explicit]
    if requested_count is not None and requested_count != len(passengers):
        return None
    return [item["id"] for item in passengers]


def build_booking_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    binding: ConversationBinding,
    registry: Any,
) -> TaskDefinition | None:
    if not registry.is_available("prepare_booking"):
        return None
    ref = _active_plan_ref(binding)
    if ref is None:
        return None
    trip_id, revision = ref
    canvas = binding.focus.get("last_canvas")
    if not isinstance(canvas, dict):
        return None
    if (
        _uuid_value(canvas.get("plan_id")) != trip_id
        or canvas.get("revision") != revision
    ):
        return None
    option_id = _uuid_value(canvas.get("selected_option_id"))
    if option_id is None:
        recommended = canvas.get("recommended_option_ids")
        candidates = (
            [_uuid_value(item) for item in recommended]
            if isinstance(recommended, list)
            else []
        )
        unique = {item for item in candidates if item is not None}
        if len(unique) == 1:
            option_id = next(iter(unique))
    if option_id is None:
        return None
    passengers = _canvas_passengers(canvas)
    if not passengers:
        return None
    current_fields = (
        {update.field: update.value for update in parse_result.normalized_fields}
        if parse_result.applied
        else {}
    )
    selected = _select_passengers(
        parse_result.raw_text, passengers, current_fields.get("passenger_count")
    )
    if selected is None:
        return None
    params = {
        "trip_id": str(trip_id),
        "revision": revision,
        "option_id": str(option_id),
        "passenger_ids": [str(item) for item in selected],
    }
    try:
        PrepareBookingInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(
        task_id="prepare_booking", tool="prepare_booking", params=params
    )


__all__ = ["build_booking_task"]
