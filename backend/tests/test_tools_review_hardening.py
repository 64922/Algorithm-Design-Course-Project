from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from planning_support import city_location, make_leg, make_passengers, make_plan, make_segment
from pydantic import ValidationError
from run_support import ControlledModel, capture_railmind_logs
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent.execution_store import list_tool_executions
from app.agent.manager import RunManager
from app.agent.repository import RunContext
from app.agent.state_stage import (
    ConversationBinding,
    load_conversation_binding,
)
from app.agent.task_graph import (
    TaskDefinition,
    TaskGraph,
    TaskGraphError,
    extract_produced_ids,
    validate_scope_for_params,
    validate_task_graph,
)
from app.agent.tool_planner import PlannedExecution
from app.agent.tool_registry import (
    AgentContext,
    ToolRegistry,
    create_tool_registry,
)
from app.agent.tool_scheduler import ToolScheduler
from app.agent.tool_schemas import (
    GetTripOutput,
    PlanTripInput,
)
from app.agent.tool_stage import build_agent_context, execute_tool_stage
from app.conversation import service as conversation_service
from app.conversation.models import ConversationState
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.tool_contract import ToolStatus

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


def _database(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    return Database(settings)


def _plan_context(
    *,
    plan: Any,
    state_revision: int = 9,
    trip_revisions: dict[uuid.UUID, int] | None = None,
    allowed_trip: bool = True,
) -> AgentContext:
    candidate_ids = frozenset(
        leg.service_snapshot.candidate_id
        for segment in plan.segments
        for leg in segment.legs
    )
    passenger_ids = frozenset(passenger.id for passenger in plan.passengers)
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        state_revision=state_revision,
        allowed_trip_ids=frozenset({plan.id}) if allowed_trip else frozenset(),
        allowed_candidate_ids=candidate_ids,
        allowed_passenger_ids=passenger_ids,
        trip_revisions=trip_revisions if trip_revisions is not None else {},
    )


def _sample_plan(revision: int = 2) -> Any:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                legs=[
                    make_leg(
                        "WHN",
                        "SHH",
                        datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
                        datetime(2026, 12, 25, 5, 0, tzinfo=UTC),
                    )
                ],
            )
        ],
        passengers=make_passengers(1),
    )
    return plan.model_copy(update={"revision": revision})


def test_state_stage_validates_boundary_and_degrades_corrupted_rows_safely(
    settings: Settings,
) -> None:
    database = _database(settings)
    try:
        with database.session() as session:
            conversation = conversation_service.create_conversation(
                session, title="损坏状态"
            )
            conversation_id = conversation.id
        trip_id = uuid.uuid4()
        with database.session() as session:
            row = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == conversation_id
                )
            )
            assert row is not None
            row.slots = ["not", "an", "object"]  # type: ignore[assignment]
            row.focus = "not-an-object"  # type: ignore[assignment]
            row.result_refs = [  # type: ignore[assignment]
                {"kind": "plan", "id": str(trip_id), "revision": 2},
                {"kind": "plan", "id": "not-a-uuid", "revision": 0},
                "not-an-object",
            ]
            row.revision = 0
        with capture_railmind_logs() as messages:
            binding = load_conversation_binding(
                database, conversation_id, fallback_revision=7
            )
        assert binding.revision == 7
        assert binding.slots == {}
        assert binding.focus == {}
        assert [(ref.kind, ref.id, ref.revision) for ref in binding.result_refs] == [
            ("plan", str(trip_id), 2)
        ]
        assert any("degraded" in message for message in messages)
        context = build_agent_context(uuid.uuid4(), conversation_id, binding)
        assert context.draft_trip_id is not None
        assert context.allowed_trip_ids == frozenset({trip_id, context.draft_trip_id})
        assert context.trip_revisions == {trip_id: 2, context.draft_trip_id: 1}

        missing = load_conversation_binding(
            database, uuid.uuid4(), fallback_revision=3
        )
        assert missing.revision == 3
        assert missing.slots == {} and missing.focus == {} and missing.result_refs == []

        with pytest.raises(ValidationError):
            ConversationBinding.model_validate({"slots": ["bad"]})
    finally:
        database.dispose()


def test_build_agent_context_ignores_invalid_refs_and_conflicting_revisions() -> None:
    trip_id = uuid.uuid4()
    binding = ConversationBinding.model_validate(
        {
            "revision": 4,
            "result_refs": [
                {"kind": "plan", "id": str(trip_id), "revision": 2},
                {"kind": "plan", "id": "not-a-uuid", "revision": 2},
                {"kind": "unknown", "id": str(uuid.uuid4()), "revision": 1},
                {"kind": "trip", "id": str(trip_id), "revision": 3},
            ],
        }
    )
    context = build_agent_context(uuid.uuid4(), uuid.uuid4(), binding)
    assert context.draft_trip_id is not None
    assert context.allowed_trip_ids == frozenset({trip_id, context.draft_trip_id})
    # 未由 focus.active_plan 明确确认当前版本时，冲突 revision 不绑定，保留伪造拒绝语义。
    assert trip_id not in context.trip_revisions
    assert context.trip_revisions == {context.draft_trip_id: 1}


def test_build_agent_context_binds_appended_history_only_when_active_plan_confirms_latest() -> None:
    trip_id = uuid.uuid4()
    binding = ConversationBinding.model_validate(
        {
            "revision": 4,
            "focus": {
                "active_plan": {"trip_id": str(trip_id), "revision": 3},
            },
            "result_refs": [
                {"kind": "trip", "id": str(trip_id), "revision": 2},
                {"kind": "trip", "id": str(trip_id), "revision": 3},
            ],
        }
    )
    context = build_agent_context(uuid.uuid4(), uuid.uuid4(), binding)
    assert context.draft_trip_id is not None
    assert context.trip_revisions == {trip_id: 3, context.draft_trip_id: 1}

    stale_active = ConversationBinding.model_validate(
        {
            "revision": 4,
            "focus": {
                "active_plan": {"trip_id": str(trip_id), "revision": 2},
            },
            "result_refs": [
                {"kind": "trip", "id": str(trip_id), "revision": 2},
                {"kind": "trip", "id": str(trip_id), "revision": 3},
            ],
        }
    )
    stale_context = build_agent_context(uuid.uuid4(), uuid.uuid4(), stale_active)
    assert trip_id not in stale_context.trip_revisions


def test_nested_plan_revision_requires_bound_current_version_and_rejects_stale_or_unbound(
    settings: Settings,
) -> None:
    database = _database(settings)
    try:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        plan = _sample_plan(revision=2)
        task = TaskDefinition(
            task_id="plan",
            tool="plan_trip",
            params=PlanTripInput(plan=plan).model_dump(mode="json"),
        )
        matched = _plan_context(plan=plan, trip_revisions={plan.id: 2})
        ordered = validate_task_graph(TaskGraph(tasks=[task]), registry, matched)
        assert [item.task_id for item in ordered] == ["plan"]

        stale = _plan_context(plan=plan, trip_revisions={plan.id: 1})
        with pytest.raises(TaskGraphError) as stale_error:
            validate_task_graph(TaskGraph(tasks=[task]), registry, stale)
        assert stale_error.value.code == "REVISION_CONFLICT"

        # 无绑定上下文时不得用 state_revision 兜底接受相同数字的伪造版本。
        unbound = _plan_context(plan=plan, state_revision=2, trip_revisions={})
        with pytest.raises(TaskGraphError) as unbound_error:
            validate_task_graph(TaskGraph(tasks=[task]), registry, unbound)
        assert unbound_error.value.code == "REVISION_CONFLICT"

        unauthorized = _plan_context(
            plan=plan, trip_revisions={plan.id: 2}, allowed_trip=False
        )
        with pytest.raises(TaskGraphError) as unauthorized_error:
            validate_task_graph(TaskGraph(tasks=[task]), registry, unauthorized)
        assert unauthorized_error.value.code == "UNAUTHORIZED_OBJECT"

        registry.override("save_trip", available=True, handler=lambda *_: None)
        save_task = TaskDefinition(
            task_id="save",
            tool="save_trip",
            params={"trip_id": str(plan.id), "revision": 2, "title": "标题"},
        )
        allowed = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            state_revision=2,
            allowed_trip_ids=frozenset({plan.id}),
            trip_revisions={plan.id: 2},
        )
        assert validate_task_graph(TaskGraph(tasks=[save_task]), registry, allowed)
        no_binding = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            state_revision=2,
            allowed_trip_ids=frozenset({plan.id}),
        )
        with pytest.raises(TaskGraphError) as no_binding_error:
            validate_task_graph(TaskGraph(tasks=[save_task]), registry, no_binding)
        assert no_binding_error.value.code == "REVISION_CONFLICT"

        nested_changes = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({plan.id}),
        )
        with pytest.raises(TaskGraphError) as nested_error:
            validate_scope_for_params(
                {
                    "changes": {
                        "plan": {
                            "id": str(uuid.uuid4()),
                            "revision": 1,
                        }
                    }
                },
                context=nested_changes,
                task_id="nested",
            )
        assert nested_error.value.code == "UNAUTHORIZED_OBJECT"
    finally:
        database.dispose()


def test_upstream_produced_ids_are_typed_and_cross_type_injection_is_rejected() -> None:
    plan = _sample_plan()
    output = GetTripOutput(
        status=ToolStatus.SUCCESS,
        data=plan,
        error=None,
        missing_fields=[],
        degraded=False,
    )
    produced = extract_produced_ids(output)
    candidate_id = plan.segments[0].legs[0].service_snapshot.candidate_id
    passenger_id = plan.passengers[0].id
    assert plan.id in produced["trip"]
    assert candidate_id in produced["candidate"]
    assert passenger_id in produced["passenger"]
    assert plan.id not in produced["candidate"]
    assert candidate_id not in produced["trip"]

    context = AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_trip_ids=frozenset({plan.id}),
        allowed_candidate_ids=frozenset({candidate_id}),
    )
    validate_scope_for_params(
        {"trip_id": str(plan.id)}, context=context, produced=produced, task_id="ok"
    )
    validate_scope_for_params(
        {"candidate_id": str(candidate_id)},
        context=context,
        produced=produced,
        task_id="ok",
    )
    for params in (
        {"candidate_id": str(plan.id)},
        {"trip_id": str(candidate_id)},
        {"ticket_ids": [str(plan.id)]},
        {"option_id": str(plan.id)},
        {"passenger_ids": [str(candidate_id)]},
    ):
        with pytest.raises(TaskGraphError) as cross_error:
            validate_scope_for_params(
                params, context=context, produced=produced, task_id="bad"
            )
        assert cross_error.value.code == "UNAUTHORIZED_OBJECT"


class _RaisingPlanner:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def plan(
        self, parse_result: Any, binding: Any, registry: Any, context: Any
    ) -> PlannedExecution:
        raise self._error


class _StaticPlanner:
    def __init__(self, task: TaskDefinition) -> None:
        self._task = task

    def plan(
        self, parse_result: Any, binding: Any, registry: Any, context: Any
    ) -> PlannedExecution:
        return PlannedExecution(graph=TaskGraph(tasks=[self._task]))


class _RaisingScheduler:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise self._error


def test_tool_stage_distinguishes_dependency_failures_from_plan_rejections(
    settings: Settings,
) -> None:
    database = _database(settings)
    try:
        ctx = RunContext(
            conversation_id=uuid.uuid4(),
            message_id=uuid.uuid4(),
            messages=(),
            created_at=FIXED_NOW,
            state_revision=1,
        )
        task = TaskDefinition(
            task_id="resolve",
            tool="resolve_station",
            params={"name": "武汉"},
        )

        def run_stage(
            planner: Any, scheduler: Any
        ) -> tuple[str, list[str]]:
            with capture_railmind_logs() as messages:
                outcome = asyncio.run(
                    execute_tool_stage(
                        database=database,
                        registry=ToolRegistry(),
                        planner=planner,
                        scheduler=scheduler,
                        run_id=uuid.uuid4(),
                        context=ctx,
                        parse_result=object(),
                        emit=lambda *_args: None,
                        cancel_event=asyncio.Event(),
                    )
                )
            return outcome.context_text, messages

        secret = "C:\\private\\database.db secret-token"
        text, logs = run_stage(
            _RaisingPlanner(SQLAlchemyError(secret)),
            ToolScheduler(database, ToolRegistry()),
        )
        assert "TOOL_DEPENDENCY_UNAVAILABLE" in text
        assert "TOOL_PLAN_REJECTED" not in text
        assert "SQLAlchemyError" in " ".join(logs)
        assert secret not in text and all(secret not in item for item in logs)

        text, logs = run_stage(
            _RaisingPlanner(RuntimeError(secret)),
            ToolScheduler(database, ToolRegistry()),
        )
        assert "TOOL_EXECUTION_FAILED" in text
        assert "TOOL_PLAN_REJECTED" not in text
        assert "RuntimeError" in " ".join(logs)
        assert secret not in text and all(secret not in item for item in logs)

        text, logs = run_stage(
            _RaisingPlanner(TaskGraphError("UNAUTHORIZED_OBJECT")),
            ToolScheduler(database, ToolRegistry()),
        )
        assert "UNAUTHORIZED_OBJECT" in text

        text, logs = run_stage(
            _StaticPlanner(task),
            _RaisingScheduler(SQLAlchemyError(secret)),
        )
        assert "TOOL_DEPENDENCY_UNAVAILABLE" in text
        assert "TOOL_PLAN_REJECTED" not in text
        assert secret not in text and all(secret not in item for item in logs)

        text, logs = run_stage(
            _StaticPlanner(task),
            _RaisingScheduler(RuntimeError(secret)),
        )
        assert "TOOL_EXECUTION_FAILED" in text
        assert "TOOL_PLAN_REJECTED" not in text
        assert secret not in text and all(secret not in item for item in logs)

        text, logs = run_stage(
            _StaticPlanner(task),
            _RaisingScheduler(TaskGraphError("REVISION_CONFLICT", task_id="resolve")),
        )
        assert "REVISION_CONFLICT" in text
        assert list_tool_executions(database, uuid.uuid4()) == []
    finally:
        database.dispose()


def test_set_tool_registry_preserves_configured_read_concurrency(
    settings: Settings,
) -> None:
    database = _database(settings)
    try:
        first = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        manager = RunManager(
            database,
            ControlledModel(),
            tool_registry=first,
            max_read_concurrency=2,
        )
        assert manager._tool_scheduler._max_read_concurrency == 2
        replacement = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        manager.set_tool_registry(replacement)
        assert manager._tool_scheduler._max_read_concurrency == 2
        assert manager._tool_registry is replacement
    finally:
        database.dispose()
