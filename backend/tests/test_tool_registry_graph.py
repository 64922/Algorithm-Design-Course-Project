from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.agent.task_graph import TaskDefinition, TaskGraph, TaskGraphError, validate_task_graph
from app.agent.tool_registry import (
    ALL_TOOL_NAMES,
    AgentContext,
    ToolMode,
    ToolRegistry,
    create_tool_registry,
)
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)

EXPECTED_TOOLS = {
    "resolve_station",
    "search_trains",
    "get_train_details",
    "check_availability",
    "plan_trip",
    "modify_trip",
    "compare_trips",
    "recommend_trips",
    "list_trips",
    "get_trip",
    "save_trip",
    "rename_trip",
    "copy_trip",
    "delete_trip",
    "list_orders",
    "get_order_details",
    "estimate_fee",
    "prepare_booking",
    "prepare_refund",
    "prepare_change",
    "search_railway_knowledge",
    "get_knowledge_source",
}


def _registry(settings: Settings) -> tuple[Database, ToolRegistry]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    return database, create_tool_registry(
        database, clock=lambda: FIXED_NOW, settings=settings
    )


def _context(**overrides: object) -> AgentContext:
    values: dict[str, object] = {
        "run_id": uuid.uuid4(),
        "conversation_id": uuid.uuid4(),
        "state_revision": 1,
    }
    values.update(overrides)
    return AgentContext(**values)  # type: ignore[arg-type]


def _graph(*tasks: TaskDefinition) -> TaskGraph:
    return TaskGraph(tasks=list(tasks))


def test_registry_exposes_exactly_22_whitelisted_tools_with_independent_strict_types(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        assert set(ALL_TOOL_NAMES) == EXPECTED_TOOLS
        assert len(ALL_TOOL_NAMES) == 22
        assert set(registry.names()) == EXPECTED_TOOLS
        assert not {
            "book_ticket",
            "submit_order",
            "confirm_order",
            "refund_ticket",
            "submit_transaction",
        } & set(registry.names())

        input_types: set[type[object]] = set()
        output_types: set[type[object]] = set()
        for name in ALL_TOOL_NAMES:
            spec = registry.spec(name)
            assert spec is not None
            assert spec.name == name
            assert spec.input_model.model_config.get("extra") == "forbid"
            assert spec.output_model.model_config.get("extra") == "forbid"
            input_types.add(spec.input_model)
            output_types.add(spec.output_model)
            assert spec.display_text
        assert len(input_types) == 22
        assert len(output_types) == 22
    finally:
        database.dispose()


def test_registry_marks_only_delivered_capabilities_available_and_never_fakes_success(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        for name in (
            "resolve_station",
            "search_trains",
            "get_train_details",
            "check_availability",
            "plan_trip",
            "modify_trip",
            "get_trip",
            "compare_trips",
            "recommend_trips",
            "list_trips",
            "save_trip",
            "rename_trip",
            "copy_trip",
            "delete_trip",
            "list_orders",
            "get_order_details",
            "estimate_fee",
            "prepare_booking",
            "prepare_refund",
        ):
            spec = registry.spec(name)
            assert spec is not None
            assert spec.available is True
            assert spec.handler is not None
            assert spec.unavailable_reason is None

        assert registry.spec("prepare_booking").mode is ToolMode.WRITE
        assert registry.spec("prepare_refund").mode is ToolMode.WRITE
        assert registry.spec("estimate_fee").mode is ToolMode.READ

        for name in (
            "prepare_change",
        ):
            spec = registry.spec(name)
            assert spec is not None
            assert spec.available is False
            assert spec.handler is None
            assert spec.unavailable_reason
            assert any("\u4e00" <= char <= "\u9fff" for char in spec.unavailable_reason)

        knowledge = registry.spec("search_railway_knowledge")
        source = registry.spec("get_knowledge_source")
        assert knowledge is not None and source is not None
        assert knowledge.input_model.model_config.get("extra") == "forbid"
        assert source.output_model.model_config.get("extra") == "forbid"
        assert knowledge.available is True
        assert source.available is True
        assert knowledge.handler is not None
        assert source.handler is not None
        assert knowledge.unavailable_reason is None
        assert source.unavailable_reason is None

        report = registry.availability_report()
        assert {item.name for item in report} == EXPECTED_TOOLS
        for item in report:
            assert item.available == registry.is_available(item.name)
            if not item.available:
                assert item.reason
    finally:
        database.dispose()


def test_tool_inputs_reject_unknown_fields_and_server_context_injection(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        for name in ALL_TOOL_NAMES:
            spec = registry.spec(name)
            assert spec is not None
            for payload in (
                {"unknown_field": "x"},
                {"conversation_id": str(uuid.uuid4())},
                {"run_id": str(uuid.uuid4())},
                {"user_id": "u-1"},
                {"authorized": True},
                {"confirmation": {"confirmed": True}},
            ):
                with pytest.raises(ValidationError):
                    spec.input_model.model_validate(payload)
    finally:
        database.dispose()


def test_graph_validation_rejects_unknown_fields_tools_unavailable_duplicates_deps_and_cycles(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    context = _context()
    try:
        search_params = {
            "origin": "武汉",
            "destination": "上海",
            "departure_date": "2026-12-25",
            "passenger_count": 1,
        }

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="search_trains",
                        params={**search_params, "bogus": 1},
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "INVALID_PARAMS"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="search_trains",
                        params={**search_params, "conversation_id": str(uuid.uuid4())},
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "FORBIDDEN_CONTEXT_PARAMETER"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(TaskDefinition(task_id="t1", tool="not_a_tool", params={})),
                registry,
                context,
            )
        assert exc.value.code == "UNKNOWN_TOOL"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="prepare_change",
                        params={},
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "TOOL_NOT_AVAILABLE"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(task_id="t1", tool="search_trains", params=search_params),
                    TaskDefinition(task_id="t1", tool="search_trains", params=search_params),
                ),
                registry,
                context,
            )
        assert exc.value.code == "DUPLICATE_TASK_ID"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t2",
                        tool="search_trains",
                        params=search_params,
                        depends_on=["missing"],
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "MISSING_DEPENDENCY"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="a",
                        tool="search_trains",
                        params=search_params,
                        depends_on=["b"],
                    ),
                    TaskDefinition(
                        task_id="b",
                        tool="search_trains",
                        params=search_params,
                        depends_on=["a"],
                    ),
                ),
                registry,
                context,
            )
        assert exc.value.code == "DEPENDENCY_CYCLE"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="search_trains",
                        params=search_params,
                    ),
                    TaskDefinition(
                        task_id="t2",
                        tool="check_availability",
                        params={
                            "candidate_id": "${outputs.t1.data.items.0.candidate_id}",
                            "seat_type": "SECOND_CLASS",
                            "passenger_count": 1,
                        },
                    ),
                ),
                registry,
                context,
            )
        assert exc.value.code == "UNDECLARED_DEPENDENCY"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="search_trains",
                        params=search_params,
                        depends_on=["t1"],
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "DEPENDENCY_CYCLE"

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="search_trains",
                        params=search_params,
                    ),
                    TaskDefinition(
                        task_id="t2",
                        tool="check_availability",
                        params={
                            "candidate_id": "${outputs.t1.bad..path}",
                            "seat_type": "SECOND_CLASS",
                            "passenger_count": 1,
                        },
                        depends_on=["t1"],
                    ),
                ),
                registry,
                context,
            )
        assert exc.value.code == "INVALID_REFERENCE"
    finally:
        database.dispose()


def test_graph_validation_rejects_unauthorized_objects_and_stale_revisions(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        trip_id = uuid.uuid4()
        context = _context(
            state_revision=3,
            allowed_trip_ids=frozenset({trip_id}),
            trip_revisions={trip_id: 2},
        )
        valid = TaskDefinition(
            task_id="t1",
            tool="get_trip",
            params={"trip_id": str(trip_id)},
        )
        ordered = validate_task_graph(_graph(valid), registry, context)
        assert [task.task_id for task in ordered] == ["t1"]

        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="get_trip",
                        params={"trip_id": str(uuid.uuid4())},
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "UNAUTHORIZED_OBJECT"

        # 注入可用写工具，验证通用调度上下文对失效版本仍拒绝。
        def _noop_handler(payload: object, _context: object) -> object:
            spec = registry.spec("save_trip")
            assert spec is not None
            return spec.output_model.model_validate(
                {
                    "status": "SUCCESS",
                    "data": None,
                    "error": None,
                    "missing_fields": [],
                    "degraded": False,
                }
            )

        registry.override("save_trip", available=True, handler=_noop_handler)
        with pytest.raises(TaskGraphError) as exc:
            validate_task_graph(
                _graph(
                    TaskDefinition(
                        task_id="t1",
                        tool="save_trip",
                        params={
                            "trip_id": str(trip_id),
                            "revision": 1,
                            "title": "新标题",
                        },
                    )
                ),
                registry,
                context,
            )
        assert exc.value.code == "REVISION_CONFLICT"
    finally:
        database.dispose()
