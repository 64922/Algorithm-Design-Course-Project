from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from test_business_semantics import FakeLocalPredictor

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import (
    TaskDefinition,
    TaskGraph,
    TaskGraphError,
    validate_task_graph,
)
from app.agent.tool_planner import DeterministicToolPlanner
from app.agent.tool_registry import AgentContext, create_tool_registry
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


def _binding(
    trip_id: uuid.UUID, revision: int = 2, *, bound: bool = True
) -> ConversationBinding:
    if not bound:
        return ConversationBinding(revision=2, slots={}, focus={}, result_refs=[])
    return ConversationBinding(
        revision=2,
        slots={},
        focus={"active_plan": {"trip_id": str(trip_id), "revision": revision}},
        result_refs=[{"kind": "trip", "id": str(trip_id), "revision": revision}],
    )


def _context(trip_id: uuid.UUID, revision: int = 2) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        allowed_trip_ids=frozenset({trip_id}),
        trip_revisions={trip_id: revision},
    )


def test_planner_dispatches_trip_management_intents_only_for_bound_plan(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        trip_id = uuid.uuid4()
        context = _context(trip_id, 2)
        planner = DeterministicToolPlanner()
        cases = [
            ("保存当前计划", "save_trip", {"trip_id": str(trip_id), "revision": 2}),
            (
                "把计划重命名为周末游",
                "rename_trip",
                {"trip_id": str(trip_id), "revision": 2, "title": "周末游"},
            ),
            ("复制这个计划", "copy_trip", {"trip_id": str(trip_id), "revision": 2}),
            ("删除这个计划", "delete_trip", {"trip_id": str(trip_id), "revision": 2}),
        ]
        for text, tool, expected in cases:
            parsed = _parse(text)
            planned = planner.plan(parsed, _binding(trip_id), registry, context)
            assert [task.tool for task in planned.graph.tasks] == [tool], (text, parsed)
            params = {
                k: v for k, v in planned.graph.tasks[0].params.items() if k != "task_id"
            }
            assert params == expected

        listed = planner.plan(
            _parse("查看我的已保存计划"), _binding(trip_id), registry, context
        )
        assert [task.tool for task in listed.graph.tasks] == ["list_trips"]

        for text, tool in (
            ("保存当前计划", "save_trip"),
            ("复制这个计划", "copy_trip"),
            ("删除这个计划", "delete_trip"),
            ("把计划重命名为周末游", "rename_trip"),
            ("打开第二个计划看看详情", "get_trip"),
        ):
            planned = planner.plan(
                _parse(text), _binding(trip_id, bound=False), registry, context
            )
            assert tool not in [task.tool for task in planned.graph.tasks], text
    finally:
        database.dispose()


def test_task_graph_rejects_new_write_tools_when_write_guard_active(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        trip_id = uuid.uuid4()
        guarded = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({trip_id}),
            trip_revisions={trip_id: 2},
            allow_write_tools=False,
        )
        tasks = [
            TaskDefinition(
                task_id="save",
                tool="save_trip",
                params={"trip_id": str(trip_id), "revision": 2},
            ),
            TaskDefinition(
                task_id="rename",
                tool="rename_trip",
                params={"trip_id": str(trip_id), "revision": 2, "title": "标题"},
            ),
            TaskDefinition(
                task_id="copy",
                tool="copy_trip",
                params={"trip_id": str(trip_id), "revision": 2},
            ),
            TaskDefinition(
                task_id="delete",
                tool="delete_trip",
                params={"trip_id": str(trip_id), "revision": 2},
            ),
        ]
        for task in tasks:
            with pytest.raises(TaskGraphError) as exc:
                validate_task_graph(TaskGraph(tasks=[task]), registry, guarded)
            assert exc.value.code == "WRITE_REPLAY_FORBIDDEN"
        allowed = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            allowed_trip_ids=frozenset({trip_id}),
            trip_revisions={trip_id: 2},
        )
        assert validate_task_graph(TaskGraph(tasks=[tasks[0]]), registry, allowed)
    finally:
        database.dispose()
