from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from test_business_semantics import FakeLocalPredictor

from app.agent.state_stage import ConversationBinding
from app.agent.tool_planner import DeterministicToolPlanner
from app.agent.tool_registry import AgentContext, create_tool_registry
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService
from app.trips.enums import BudgetScope, TripType

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=ZoneInfo("UTC"))
SESSION_TIME = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _parse(text: str) -> ParseResult:
    service = SemanticService(local_predictor=FakeLocalPredictor())
    return asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=1))


def _binding(**overrides: object) -> ConversationBinding:
    values: dict[str, object] = {
        "revision": 1,
        "slots": {},
        "focus": {},
        "result_refs": [],
    }
    values.update(overrides)
    return ConversationBinding(**values)


def _context(draft_trip_id: uuid.UUID | None = None) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        draft_trip_id=draft_trip_id,
    )


def _registry(settings: Settings) -> tuple[Database, object]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    return database, create_tool_registry(
        database, clock=lambda: FIXED_NOW, settings=settings
    )


def _plan(text: str, binding: ConversationBinding | None = None, registry: object = None):
    parsed = _parse(text)
    planned = DeterministicToolPlanner().plan(
        parsed, binding or _binding(), registry, _context()
    )
    return parsed, planned


def test_plan_trip_round_trip_fields_budget_seat_and_default_return(settings: Settings) -> None:
    database, registry = _registry(settings)
    try:
        parsed, planned = _plan(
            "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，一等座，总预算1500元",
            registry=registry,
        )
        assert "PLAN_TRIP" in [intent.value for intent in parsed.business_intents]
        assert [task.tool for task in planned.graph.tasks] == ["plan_trip"]
        params = planned.graph.tasks[0].params
        plan = params["plan"]
        assert plan["trip_type"] == "ROUND_TRIP"
        assert len(plan["segments"]) == 2
        assert plan["segments"][0]["origin"]["city"] == "武汉"
        assert plan["segments"][0]["destination"]["city"] == "上海"
        assert plan["segments"][1]["origin"]["city"] == "上海"
        assert plan["segments"][1]["destination"]["city"] == "武汉"
        assert plan["segments"][0]["constraints"]["departure_date"] == "2026-12-25"
        assert plan["segments"][1]["constraints"]["departure_date"] == "2026-12-26"
        assert plan["segments"][0]["constraints"]["seat_types"] == ["FIRST_CLASS"]
        assert len(plan["passengers"]) == 2
        assert plan["hard_budget"]["amount_fen"] == 150000
        assert plan["hard_budget"]["scope"] == BudgetScope.TRIP_TOTAL.value
        assert plan["revision"] == 1

        _parsed, planned_default = _plan(
            "帮我规划周末从武汉去上海，一个人，往返预算1500元",
            registry=registry,
        )
        default_plan = planned_default.graph.tasks[0].params["plan"]
        assert default_plan["segments"][0]["constraints"]["departure_date"] == "2026-12-26"
        assert default_plan["segments"][1]["constraints"]["departure_date"] == "2026-12-27"
    finally:
        database.dispose()


def test_plan_trip_one_way_time_window_and_missing_fields_not_dispatched(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        _parsed, planned = _plan(
            "规划明天从武汉去上海，一个人，二等座，九点以后出发",
            registry=registry,
        )
        assert [task.tool for task in planned.graph.tasks] == ["plan_trip"]
        plan = planned.graph.tasks[0].params["plan"]
        assert plan["trip_type"] == TripType.ONE_WAY.value
        assert len(plan["segments"]) == 1
        assert plan["segments"][0]["constraints"]["departure_date"] == "2026-12-21"
        assert plan["segments"][0]["constraints"]["seat_types"] == ["SECOND_CLASS"]
        assert plan["segments"][0]["constraints"]["departure_after"].startswith(
            "2026-12-21T01:00:00"
        )
        assert plan["hard_budget"] is None

        for text in ("规划武汉到上海的行程", "帮我规划一次周末旅行", "从武汉到武汉规划明天行程"):
            _parsed_missing, planned_missing = _plan(text, registry=registry)
            assert not any(
                task.tool == "plan_trip" for task in planned_missing.graph.tasks
            )
    finally:
        database.dispose()


def test_modify_trip_planner_maps_changes_and_requires_active_plan(settings: Settings) -> None:
    database, registry = _registry(settings)
    try:
        trip_id = uuid.uuid4()
        binding = _binding(
            result_refs=[{"kind": "trip", "id": str(trip_id), "revision": 2}],
            focus={
                "active_plan": {"trip_id": str(trip_id), "revision": 2},
                "last_canvas": {
                    "plan_id": str(trip_id),
                    "revision": 2,
                    "segments": [
                        {"position": 1, "departure_date": "2026-12-25"},
                        {"position": 2, "departure_date": "2026-12-26"},
                    ],
                },
            },
        )

        def changes_for(text: str) -> dict[str, object] | None:
            _parsed, planned = _plan(text, binding=binding, registry=registry)
            tasks = [task for task in planned.graph.tasks if task.tool == "modify_trip"]
            if not tasks:
                return None
            task = tasks[0]
            assert task.params["trip_id"] == str(trip_id)
            assert task.params["revision"] == 2
            return task.params["changes"]

        assert changes_for("改成三个人") == {"passenger_count": 3}
        assert changes_for("换成一等座") == {"seat_type": "FIRST_CLASS"}
        assert changes_for("把预算改成2000元") == {
            "budget": {"amount_fen": 200000, "scope": "TRIP_TOTAL"}
        }
        assert changes_for("把返程改到12月27日") == {
            "dates": ["2026-12-25", "2026-12-27"]
        }
        assert changes_for("改成明天出发") == {
            "dates": ["2026-12-21", "2026-12-26"]
        }
        assert changes_for("在南京多停留一天，其他安排尽量保持不变") == {
            "stay_extension": {"city": "南京", "extra_days": 1}
        }

        _parsed, without_plan = _plan("改成三个人", registry=registry)
        assert not any(
            task.tool == "modify_trip" for task in without_plan.graph.tasks
        )
    finally:
        database.dispose()
