"""确定性工具规划器：仅从本轮语义解析结果与最小会话状态绑定生成任务图。

模型建议/检索正文不能直接授权工具或交易；任何计划都必须经后端统一校验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Protocol

from pydantic import BaseModel, ValidationError

from app.agent.booking_intent import build_booking_task
from app.agent.change_intent import (
    build_change_estimate_task,
    build_prepare_change_task,
)
from app.agent.comparison_planning import (
    build_adoption_task,
    build_compare_trips_task,
    build_recommend_trips_task,
)
from app.agent.order_intent import build_order_query_task
from app.agent.refund_intent import build_estimate_fee_task, build_prepare_refund_task
from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import AgentContext, ToolRegistry
from app.agent.tool_schemas import SearchKnowledgeInput, SearchTrainsInput
from app.agent.trip_management_intent import build_trip_management_task
from app.agent.trip_plan_intent import build_modify_trip_task, build_plan_trip_task
from app.core.time import SHANGHAI_TZ
from app.nlp.schemas import ParseResult
from app.rag.qa_contracts import KnowledgeQueryResolution
from app.rag.qa_resolution import resolve_knowledge_query

_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@dataclass(frozen=True)
class PlannedExecution:
    graph: TaskGraph
    notes: tuple[str, ...] = field(default_factory=tuple)


class TaskPlanner(Protocol):
    def plan(
        self,
        parse_result: ParseResult,
        binding: ConversationBinding,
        registry: ToolRegistry,
        context: AgentContext,
    ) -> PlannedExecution: ...


def _dump_model(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def _location_text(value: object) -> str | None:
    raw = _dump_model(value)
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped or None
    if isinstance(raw, dict):
        kind = raw.get("kind")
        for key in ("name", "station_code", "city"):
            candidate = raw.get(key)
            if isinstance(candidate, str) and candidate.strip():
                if kind == "STATION" and key == "city":
                    continue
                return candidate.strip()
        if kind == "STATION" and isinstance(raw.get("station_code"), str):
            code = raw["station_code"].strip()
            return code or None
    return None


def _window_bounds(value: object) -> tuple[str | None, str | None]:
    raw = _dump_model(value)
    if not isinstance(raw, dict):
        return None, None
    after = raw.get("after") if isinstance(raw.get("after"), str) else None
    before = raw.get("before") if isinstance(raw.get("before"), str) else None
    return after, before


def _combine_date_time(date_text: str, hhmm: str) -> str | None:
    if not _TIME_PATTERN.match(hhmm):
        return None
    try:
        day = date.fromisoformat(date_text)
        clock = time.fromisoformat(hhmm)
    except ValueError:
        return None
    return datetime.combine(day, clock, tzinfo=SHANGHAI_TZ).isoformat()


def _snapshot_fields(binding: ConversationBinding) -> dict[str, object]:
    values: dict[str, object] = {}
    snapshot = binding.focus.get("last_semantic_parse")
    if not isinstance(snapshot, dict):
        return values
    parsed = snapshot.get("parse_result")
    if not isinstance(parsed, dict):
        return values
    fields = parsed.get("normalized_fields")
    if not isinstance(fields, list):
        fields = parsed.get("state_updates")
    if not isinstance(fields, list):
        return values
    for item in fields:
        if not isinstance(item, dict) or "value" not in item:
            continue
        field_name = item.get("field")
        if isinstance(field_name, str):
            values[field_name] = item["value"]
    return values


def _collect_fields(
    parse_result: ParseResult, binding: ConversationBinding
) -> dict[str, object]:
    values: dict[str, object] = {}
    previous = _snapshot_fields(binding)
    for key in ("origin", "destination"):
        if key in previous:
            values[key] = previous[key]
    for key in ("origin", "destination"):
        if key in binding.slots:
            values[key] = binding.slots[key]
    for update in parse_result.normalized_fields:
        values[update.field] = update.value
    return values


def _string_list(value: object) -> list[str] | None:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


def _local_date(parse_result: ParseResult) -> date | None:
    try:
        session_time = datetime.fromisoformat(parse_result.session_time)
    except ValueError:
        return None
    if session_time.tzinfo is None:
        session_time = session_time.replace(tzinfo=SHANGHAI_TZ)
    return session_time.astimezone(SHANGHAI_TZ).date()


def _search_params(
    fields: dict[str, object],
    date_text: str,
) -> dict[str, object] | None:
    origin = _location_text(fields.get("origin"))
    destination = _location_text(fields.get("destination"))
    if origin is None or destination is None or origin == destination:
        return None
    passenger_count = fields.get("passenger_count", 1)
    if isinstance(passenger_count, bool) or not isinstance(passenger_count, int):
        return None
    params: dict[str, object] = {
        "origin": origin,
        "destination": destination,
        "departure_date": date_text,
        "passenger_count": passenger_count,
    }
    train_types = _string_list(
        fields.get("train_types", fields.get("train_type"))
    )
    if train_types is not None:
        params["train_types"] = train_types
    seat_types = _string_list(
        fields.get("seat_types", fields.get("seat_type"))
    )
    if seat_types is not None:
        params["seat_types"] = seat_types

    departure_after, _departure_before = _window_bounds(
        fields.get("departure_time_window")
    )
    if departure_after is not None:
        combined = _combine_date_time(date_text, departure_after)
        if combined is None:
            return None
        params["departure_after"] = combined
    _arrival_after, arrival_before = _window_bounds(
        fields.get("arrival_time_window")
    )
    if arrival_before is not None:
        combined = _combine_date_time(date_text, arrival_before)
        if combined is None:
            return None
        params["arrival_before"] = combined

    try:
        SearchTrainsInput.model_validate(params)
    except ValidationError:
        return None
    return params


def _search_task(
    task_id: str,
    fields: dict[str, object],
    date_text: str,
) -> TaskDefinition | None:
    params = _search_params(fields, date_text)
    if params is None:
        return None
    return TaskDefinition(task_id=task_id, tool="search_trains", params=params)


def _date_strings(value: object) -> list[str] | None:
    raw = _dump_model(value)
    if not isinstance(raw, list) or len(raw) < 2:
        return None
    dates: list[str] = []
    for item in raw:
        if isinstance(item, datetime):
            dates.append(item.date().isoformat())
        elif isinstance(item, date):
            dates.append(item.isoformat())
        elif isinstance(item, str):
            dates.append(item)
        else:
            return None
    return dates


class DeterministicToolPlanner:
    def plan(
        self,
        parse_result: ParseResult,
        binding: ConversationBinding,
        registry: ToolRegistry,
        context: AgentContext,
    ) -> PlannedExecution:
        if not parse_result.applied or parse_result.conflicts:
            return PlannedExecution(TaskGraph())
        intents = {intent.value for intent in parse_result.business_intents}
        fields = _collect_fields(parse_result, binding)
        tasks: list[TaskDefinition] = []

        if "COMPARE_OPTIONS" in intents:
            dates = _date_strings(fields.get("compare_dates"))
            if dates is not None:
                compare_tasks = [
                    _search_task(f"search_trains_{index + 1}", fields, date_text)
                    for index, date_text in enumerate(dates)
                ]
                if all(item is not None for item in compare_tasks):
                    tasks.extend(item for item in compare_tasks if item is not None)
            else:
                comparison_task = (
                    build_adoption_task(parse_result, binding)
                    or build_compare_trips_task(binding)
                    or build_recommend_trips_task(parse_result, binding)
                )
                if comparison_task is not None:
                    tasks.append(comparison_task)
        else:
            plan_task = (
                build_plan_trip_task(parse_result, fields, context)
                if "PLAN_TRIP" in intents
                else None
            )
            adoption_task = build_adoption_task(parse_result, binding)
            stay_cue = bool(re.search(r"多停留|多住", parse_result.raw_text))
            modify_task = (
                build_modify_trip_task(parse_result, fields, binding)
                if ("MODIFY_TRIP" in intents or stay_cue)
                else None
            )
            management_task = build_trip_management_task(
                parse_result, fields, binding, registry
            )
            booking_task = (
                build_booking_task(parse_result, fields, binding, registry)
                if "BOOK_TICKET" in intents
                else None
            )
            order_task = (
                build_order_query_task(parse_result, fields, context, registry)
                if "QUERY_ORDER" in intents
                else None
            )
            estimate_task = (
                build_estimate_fee_task(parse_result, fields, context, registry, binding)
                or build_change_estimate_task(
                    parse_result, fields, context, registry, binding
                )
                if "ESTIMATE_FEE" in intents
                else None
            )
            change_task = (
                build_prepare_change_task(parse_result, fields, context, registry, binding)
                if "CHANGE_TICKET" in intents
                else None
            )
            refund_task = (
                build_prepare_refund_task(parse_result, fields, context, registry, binding)
                if "REFUND_TICKET" in intents
                else None
            )
            if plan_task is not None:
                tasks.append(plan_task)
            elif adoption_task is not None:
                tasks.append(adoption_task)
            elif "RECOMMEND_OPTION" in intents:
                recommend_task = build_recommend_trips_task(parse_result, binding)
                if recommend_task is not None:
                    tasks.append(recommend_task)
            elif modify_task is not None:
                tasks.append(modify_task)
            elif management_task is not None:
                tasks.append(management_task)
            elif booking_task is not None:
                tasks.append(booking_task)
            elif estimate_task is not None:
                tasks.append(estimate_task)
            elif change_task is not None:
                tasks.append(change_task)
            elif refund_task is not None:
                tasks.append(refund_task)
            elif order_task is not None:
                tasks.append(order_task)
            elif "SEARCH_TRAIN" in intents:
                local_date = _local_date(parse_result)
                if local_date is not None:
                    date_value = fields.get("departure_date")
                    date_text = (
                        date_value.isoformat()
                        if isinstance(date_value, date)
                        else date_value
                        if isinstance(date_value, str)
                        else local_date.isoformat()
                    )
                    task = _search_task("search_trains", fields, date_text)
                    if task is not None:
                        tasks.append(task)

        resolution: KnowledgeQueryResolution | None = context.knowledge_resolution
        if resolution is None:
            topic = fields.get("policy_topic")
            resolution = resolve_knowledge_query(
                parse_result.raw_text,
                explicit_intents=sorted(intents),
                policy_topic=topic if isinstance(topic, str) else None,
            )
        knowledge_requested = "QUERY_POLICY" in intents or resolution.is_knowledge
        if knowledge_requested and registry.is_available("search_railway_knowledge"):
            conditions: dict[str, str] = dict(resolution.conditions)
            if not conditions:
                topic = fields.get("policy_topic")
                if isinstance(topic, str) and topic:
                    conditions["policy_topic"] = topic
            params: dict[str, object] = {
                "original_query": resolution.original_query,
                "resolved_query": resolution.resolved_query,
            }
            if conditions:
                params["conditions"] = conditions
            try:
                SearchKnowledgeInput.model_validate(params)
            except ValidationError:
                pass
            else:
                tasks.append(
                    TaskDefinition(
                        task_id="search_railway_knowledge",
                        tool="search_railway_knowledge",
                        params=params,
                    )
                )

        return PlannedExecution(TaskGraph(tasks=tasks))


__all__ = ["DeterministicToolPlanner", "PlannedExecution", "TaskPlanner"]
