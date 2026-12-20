from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from test_business_semantics import FakeLocalPredictor

from app.agent.state_stage import ConversationBinding
from app.agent.tool_planner import DeterministicToolPlanner
from app.agent.tool_registry import AgentContext, ToolRegistry, create_tool_registry
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
SESSION_TIME = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _parse(text: str) -> ParseResult:
    service = SemanticService(local_predictor=FakeLocalPredictor())
    return asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=1))


def _registry(settings: Settings) -> tuple[Database, ToolRegistry]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    return database, create_tool_registry(database, clock=lambda: FIXED_NOW)


def _binding(**overrides: Any) -> ConversationBinding:
    values: dict[str, Any] = {
        "revision": 1,
        "slots": {},
        "focus": {},
        "result_refs": [],
    }
    values.update(overrides)
    return ConversationBinding(**values)


def _context() -> AgentContext:
    import uuid

    return AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4())


def _plan(
    text: str,
    binding: ConversationBinding | None = None,
    registry: ToolRegistry | None = None,
) -> tuple[ParseResult, Any]:
    assert registry is not None
    parsed = _parse(text)
    planner = DeterministicToolPlanner()
    return parsed, planner.plan(parsed, binding or _binding(), registry, _context())


def test_search_train_maps_normalized_fields_and_defaults_missing_date_to_local_today(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        parsed, planned = _plan("查询武汉到上海车次", registry=registry)
        assert [intent.value for intent in parsed.business_intents] == ["SEARCH_TRAIN"]
        assert len(planned.graph.tasks) == 1
        task = planned.graph.tasks[0]
        assert task.tool == "search_trains"
        assert task.depends_on == []
        assert task.params["origin"] == "武汉"
        assert task.params["destination"] == "上海"
        assert task.params["departure_date"] == "2026-12-20"
        assert task.params["passenger_count"] == 1

        parsed_date, planned_date = _plan("明天从武汉到上海的高铁票有哪些", registry=registry)
        assert parsed_date.applied is True
        assert len(planned_date.graph.tasks) == 1
        params = planned_date.graph.tasks[0].params
        assert params["departure_date"] == "2026-12-21"
        assert params["train_types"] == ["G"]
    finally:
        database.dispose()


def test_planner_emits_no_tasks_for_clarification_conflict_or_general_chat(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        for text in (
            "二等座多少钱",
            "测试问题",
            "从武汉到武汉，明天的车票",
            "我想买明天去上海的高铁票",
            "申请退票小王的去程",
        ):
            _parsed, planned = _plan(text, registry=registry)
            assert planned.graph.tasks == [], text
    finally:
        database.dispose()


def test_planner_degrades_to_no_task_on_parameter_mapping_failure(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        parsed = _parse("查询武汉到上海车次")
        origin_update = next(
            item for item in parsed.normalized_fields if item.field == "origin"
        )
        bad_window = origin_update.model_copy(
            update={
                "field": "departure_time_window",
                "value": {"after": "99:99", "before": None, "period": None},
            }
        )
        broken = parsed.model_copy(
            update={"normalized_fields": [*parsed.normalized_fields, bad_window]}
        )
        planned = DeterministicToolPlanner().plan(
            broken, _binding(), registry, _context()
        )
        assert planned.graph.tasks == []

        empty_slot_binding = _binding(slots={"origin": "", "destination": "上海"})
        planned_slots = DeterministicToolPlanner().plan(
            _parse("比较周五周六票价"), empty_slot_binding, registry, _context()
        )
        assert planned_slots.graph.tasks == []
    finally:
        database.dispose()


def test_compare_dates_creates_two_independent_search_tasks_using_binding_route(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        parsed, planned = _plan(
            "比较周五周六票价",
            binding=_binding(slots={"origin": "武汉", "destination": "上海"}),
            registry=registry,
        )
        assert "COMPARE_OPTIONS" in [intent.value for intent in parsed.business_intents]
        assert [task.tool for task in planned.graph.tasks] == [
            "search_trains",
            "search_trains",
        ]
        assert all(task.depends_on == [] for task in planned.graph.tasks)
        assert [task.params["departure_date"] for task in planned.graph.tasks] == [
            "2026-12-25",
            "2026-12-26",
        ]
        assert {task.params["origin"] for task in planned.graph.tasks} == {"武汉"}
        assert {task.params["destination"] for task in planned.graph.tasks} == {"上海"}
        assert len({task.task_id for task in planned.graph.tasks}) == 2

        focus_binding = _binding(
            focus={
                "last_semantic_parse": {
                    "parse_result": {
                        "normalized_fields": [
                            {
                                "field": "origin",
                                "value": {
                                    "kind": "CITY",
                                    "city": "武汉",
                                    "name": "武汉",
                                    "station_code": None,
                                    "candidates": [],
                                },
                            },
                            {
                                "field": "destination",
                                "value": {
                                    "kind": "CITY",
                                    "city": "上海",
                                    "name": "上海",
                                    "station_code": None,
                                    "candidates": [],
                                },
                            },
                        ]
                    }
                }
            }
        )
        _parsed_focus, planned_focus = _plan(
            "比较周五周六票价", binding=focus_binding, registry=registry
        )
        assert [task.params["departure_date"] for task in planned_focus.graph.tasks] == [
            "2026-12-25",
            "2026-12-26",
        ]
    finally:
        database.dispose()


def test_planner_maps_passenger_seat_train_type_and_time_window_fields(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        parsed = _parse("明天从汉口到上海虹桥的高铁票有哪些，二等座，九点以后")
        extra = parsed.normalized_fields[0].model_copy(
            update={"field": "passenger_count", "value": 2}
        )
        parsed = parsed.model_copy(
            update={"normalized_fields": [*parsed.normalized_fields, extra]}
        )
        planner = DeterministicToolPlanner()
        planned = planner.plan(parsed, _binding(), registry, _context())
        assert len(planned.graph.tasks) == 1
        params = planned.graph.tasks[0].params
        assert params["origin"] == "汉口"
        assert params["destination"] == "上海虹桥"
        assert params["departure_date"] == "2026-12-21"
        assert params["passenger_count"] == 2
        assert params["seat_types"] == ["SECOND_CLASS"]
        assert params["train_types"] == ["G"]
        assert params["departure_after"].startswith("2026-12-21T09:00:00")
    finally:
        database.dispose()


def test_policy_intent_only_dispatches_knowledge_when_registry_available(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        _parsed, planned = _plan("退票规定是什么", registry=registry)
        knowledge = registry.spec("search_railway_knowledge")
        assert knowledge is not None
        if knowledge.available:
            assert [task.tool for task in planned.graph.tasks] == [
                "search_railway_knowledge"
            ]
        else:
            assert planned.graph.tasks == []

        registry.override(
            "search_railway_knowledge",
            available=True,
            handler=lambda payload, _context: registry.spec(  # type: ignore[union-attr]
                "search_railway_knowledge"
            ).output_model.model_validate(
                {
                    "status": "NO_RESULT",
                    "data": None,
                    "error": None,
                    "missing_fields": [],
                    "degraded": True,
                }
            ),
        )
        _parsed2, planned2 = _plan("比较周五周六票价，顺便查退票规定", registry=registry)
        tools = [task.tool for task in planned2.graph.tasks]
        assert tools.count("search_railway_knowledge") == 1
        knowledge_task = next(
            task for task in planned2.graph.tasks if task.tool == "search_railway_knowledge"
        )
        assert knowledge_task.params["original_query"] == "比较周五周六票价，顺便查退票规定"
        assert knowledge_task.params["conditions"] == {"policy_topic": "REFUND"}
    finally:
        database.dispose()
