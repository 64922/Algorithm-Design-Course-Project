"""确定性工具规划：将明确的管理意图映射到六个行程管理工具。

只使用服务端绑定的当前计划（结果引用/active_plan）；不自动导入未明确选择的计划。
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_schemas import (
    CopyTripInput,
    DeleteTripInput,
    ListTripsInput,
    RenameTripInput,
    SaveTripInput,
)
from app.agent.trip_plan_fields import _active_plan_ref
from app.nlp.schemas import ParseResult


def _title(fields: dict[str, object]) -> str | None:
    raw = fields.get("trip_title")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _task(
    task_id: str, tool: str, params: dict[str, object], model: type[Any]
) -> TaskDefinition | None:
    try:
        model.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id=task_id, tool=tool, params=params)


def build_trip_management_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    binding: ConversationBinding,
    registry: Any,
) -> TaskDefinition | None:
    intents = {intent.value for intent in parse_result.business_intents}
    if "LIST_TRIPS" in intents and registry.is_available("list_trips"):
        task = _task("list_trips", "list_trips", {}, ListTripsInput)
        if task is not None:
            return task
    active = _active_plan_ref(binding)
    if active is None:
        return None
    trip_id, revision = active
    base: dict[str, object] = {"trip_id": str(trip_id), "revision": revision}
    title = _title(fields)
    if "SAVE_TRIP" in intents and registry.is_available("save_trip"):
        params = dict(base)
        if title is not None:
            params["title"] = title
        task = _task("save_trip", "save_trip", params, SaveTripInput)
        if task is not None:
            return task
    if "RENAME_TRIP" in intents and registry.is_available("rename_trip"):
        if title is not None:
            task = _task(
                "rename_trip",
                "rename_trip",
                {**base, "title": title},
                RenameTripInput,
            )
            if task is not None:
                return task
    if "COPY_TRIP" in intents and registry.is_available("copy_trip"):
        params = dict(base)
        if title is not None:
            params["title"] = title
        task = _task("copy_trip", "copy_trip", params, CopyTripInput)
        if task is not None:
            return task
    if "DELETE_TRIP" in intents and registry.is_available("delete_trip"):
        task = _task("delete_trip", "delete_trip", dict(base), DeleteTripInput)
        if task is not None:
            return task
    return None


__all__ = ["build_trip_management_task"]
