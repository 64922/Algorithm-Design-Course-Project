from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import text
from test_business_semantics import FakeLocalPredictor
from tools_api_support import FIXED_NOW, app_with_tools

from app.agent.state_stage import ConversationBinding
from app.agent.tool_planner import DeterministicToolPlanner
from app.agent.tool_registry import AgentContext, create_tool_registry
from app.conversation.state import update_conversation_state
from app.conversation.state_models import PendingOperation, parse_working_memory
from app.conversation.state_tracker import evolve_conversation_state
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.nlp.labels import BusinessIntent
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService
from app.trips import service as trips_service

SESSION_TIME = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _parse(text: str) -> ParseResult:
    service = SemanticService(local_predictor=FakeLocalPredictor())
    return asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=1))


def _field_map(result: ParseResult) -> dict[str, Any]:
    return {update.field: update.value for update in result.state_updates}


def _binding(canvas: dict[str, Any] | None) -> ConversationBinding:
    trip_id = uuid.uuid4()
    focus: dict[str, Any] = {
        "active_plan": {"trip_id": str(trip_id), "revision": 1},
    }
    if canvas is not None:
        focus["last_canvas"] = canvas
    return ConversationBinding(
        revision=1,
        slots={},
        focus=focus,
        result_refs=[{"kind": "trip", "id": str(trip_id), "revision": 1}],
    )


def _registry(settings: Settings) -> tuple[Database, Any]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    return database, create_tool_registry(
        database, clock=lambda: FIXED_NOW, settings=settings
    )


def _canvases() -> dict[str, Any]:
    return {
        "plan_id": str(uuid.uuid4()),
        "revision": 1,
        "segments": [
            {
                "position": 1,
                "departure_date": "2026-12-25",
                "constraints": {"departure_date": "2026-12-25"},
                "legs": [
                    {
                        "position": 1,
                        "departure_at": "2026-12-25T01:00:00Z",
                        "arrival_at": "2026-12-25T05:45:00Z",
                    }
                ],
            },
            {
                "position": 2,
                "departure_date": "2026-12-26",
                "constraints": {"departure_date": "2026-12-26"},
                "legs": [
                    {
                        "position": 1,
                        "departure_at": "2026-12-26T06:30:00Z",
                        "arrival_at": "2026-12-26T12:00:00Z",
                    }
                ],
            },
        ],
    }


def test_relative_time_shift_parsing_variants_and_policy_not_misclassified() -> None:
    cases = [
        ("晚一小时回来", "LATER", 60, "RETURN"),
        ("晚1小时回来", "LATER", 60, "RETURN"),
        ("推迟半小时", "LATER", 30, "SEGMENTS"),
        ("晚半个小时回来", "LATER", 30, "RETURN"),
        ("晚30分钟回来", "LATER", 30, "RETURN"),
        ("晚一刻钟", "LATER", 15, "SEGMENTS"),
        ("早半小时", "EARLIER", 30, "SEGMENTS"),
        ("提前1小时", "EARLIER", 60, "SEGMENTS"),
        ("去程提前半小时", "EARLIER", 30, "OUTBOUND"),
        ("把返程推迟一小时", "LATER", 60, "RETURN"),
        ("晚一个半小时回来", "LATER", 90, "RETURN"),
    ]
    for phrase, direction, minutes, target in cases:
        parsed = _parse(phrase)
        fields = _field_map(parsed)
        assert "relative_time_shift" in fields, phrase
        assert fields["relative_time_shift"] == {
            "direction": direction,
            "minutes": minutes,
            "target_segment": target,
        }, phrase
        assert BusinessIntent.MODIFY_TRIP in parsed.business_intents, phrase
        assert "change" not in parsed.missing_fields, phrase
        assert "departure_time_window" not in fields, phrase
        assert "arrival_time_window" not in fields, phrase
    assert _field_map(_parse("晚一小时回来"))["target_segment"] == "RETURN"

    # 模糊相对时间不产生相对时间字段，也不伪造成 01:00 时间窗或自动修改意图。
    for phrase in (
        "晚一点回来",
        "早一点回来",
        "晚点",
        "不要太晚",
        "推荐晚一点的方案",
    ):
        parsed = _parse(phrase)
        fields = _field_map(parsed)
        assert "relative_time_shift" not in fields, phrase
        assert "departure_time_window" not in fields, phrase
        assert "arrival_time_window" not in fields, phrase
        assert BusinessIntent.MODIFY_TRIP not in parsed.business_intents, phrase
        assert BusinessIntent.QUERY_POLICY not in parsed.business_intents, phrase

    delayed = _parse("列车晚点半小时还能退票吗")
    assert "relative_time_shift" not in _field_map(delayed)
    assert BusinessIntent.QUERY_POLICY in delayed.business_intents
    assert BusinessIntent.MODIFY_TRIP not in delayed.business_intents

    fee = _parse("退票规定是什么，提前一小时退票费怎么收")
    assert "relative_time_shift" not in _field_map(fee)
    assert BusinessIntent.MODIFY_TRIP not in fee.business_intents or "change" in fee.missing_fields


def test_build_modify_trip_task_relative_shift_from_canvas_and_fallbacks(
    settings: Settings,
) -> None:
    database, registry = _registry(settings)
    try:
        parsed = _parse("晚一小时回来")
        planned = DeterministicToolPlanner().plan(
            parsed,
            _binding(_canvases()),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        tasks = [task for task in planned.graph.tasks if task.tool == "modify_trip"]
        assert len(tasks) == 1
        changes = tasks[0].params["changes"]
        segments = changes["segments"]
        assert [item["position"] for item in segments] == [2]
        assert datetime.fromisoformat(
            segments[0]["departure_after"].replace("Z", "+00:00")
        ) == datetime(2026, 12, 26, 7, 30, tzinfo=UTC)
        assert "arrival_before" not in segments[0]

        parsed_early = _parse("去程提前半小时")
        planned_early = DeterministicToolPlanner().plan(
            parsed_early,
            _binding(_canvases()),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        early_changes = planned_early.graph.tasks[0].params["changes"]
        early_segment = early_changes["segments"][0]
        assert early_segment["position"] == 1
        assert datetime.fromisoformat(
            early_segment["arrival_before"].replace("Z", "+00:00")
        ) == datetime(2026, 12, 25, 5, 15, tzinfo=UTC)

        explicit = DeterministicToolPlanner().plan(
            _parse("晚一小时回来，返程18点以后出发"),
            _binding(_canvases()),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        explicit_segment = explicit.graph.tasks[0].params["changes"]["segments"][0]
        assert explicit_segment["position"] == 2
        assert datetime.fromisoformat(
            explicit_segment["departure_after"].replace("Z", "+00:00")
        ) == datetime(2026, 12, 26, 10, 0, tzinfo=UTC)

        # 无去返目标且当前为往返计划：不派发修改，交给回答澄清。
        ambiguous = DeterministicToolPlanner().plan(
            _parse("晚一小时"),
            _binding(_canvases()),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        assert not any(task.tool == "modify_trip" for task in ambiguous.graph.tasks)

        # 模糊时间短语不派发自动修改，交由回答/对比路径澄清。
        for phrase in ("晚一点回来", "早一点回来", "不要太晚"):
            fuzzy_plan = DeterministicToolPlanner().plan(
                _parse(phrase),
                _binding(_canvases()),
                registry,
                AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
            )
            assert not any(
                task.tool == "modify_trip" for task in fuzzy_plan.graph.tasks
            ), phrase

        # 无 legs 时沿用已有约束平移；单段计划可定位到该段。
        canvas = _canvases()
        canvas["segments"] = [
            {
                "position": 1,
                "departure_date": "2026-12-25",
                "constraints": {
                    "departure_date": "2026-12-25",
                    "departure_after": "2026-12-25T01:00:00Z",
                    "arrival_before": "2026-12-25T05:45:00Z",
                },
                "legs": [],
            }
        ]
        fallback = DeterministicToolPlanner().plan(
            _parse("晚30分钟"),
            _binding(canvas),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        fallback_change = fallback.graph.tasks[0].params["changes"]["segments"][0]
        assert fallback_change["position"] == 1
        assert datetime.fromisoformat(
            fallback_change["departure_after"].replace("Z", "+00:00")
        ) == datetime(2026, 12, 25, 1, 30, tzinfo=UTC)

        canvas["segments"][0]["legs"] = []
        canvas["segments"][0]["constraints"] = {"departure_date": "2026-12-25"}
        missing = DeterministicToolPlanner().plan(
            _parse("晚30分钟"),
            _binding(canvas),
            registry,
            AgentContext(run_id=uuid.uuid4(), conversation_id=uuid.uuid4()),
        )
        assert not any(task.tool == "modify_trip" for task in missing.graph.tasks)
    finally:
        database.dispose()


def test_relative_time_shift_excluded_from_working_memory_slots() -> None:
    parsed = _parse("晚一小时回来")
    evolution = evolve_conversation_state(
        focus={"working_memory": {"turn": 1, "active_focus": {"kind": "PLAN"}}},
        slots={},
        summary=None,
        result_refs=[],
        parse_result=parsed,
        now=FIXED_NOW,
    )
    working = evolution.outcome.working_memory
    for bucket in working.slots.values():
        assert "relative_time_shift" not in bucket
    assert "relative_time_shift" not in evolution.slots
    assert evolution.outcome.consultation_only is False


def _detail_state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _messages(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _row_counts(database: Database, tables: tuple[str, ...]) -> dict[str, int]:
    with database.session() as session:
        names = {
            str(row[0])
            for row in session.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).all()
        }
        return {
            name: int(
                session.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar_one()
            )
            if name in names
            else 0
            for name in tables
        }


def test_plan_pet_policy_missing_index_then_relative_return_shift_only_touches_return(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[["已规划"], ["不应展示的宠物结论"], ["已把返程推迟一小时"]]
    )
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "插问后晚一小时回来")
        first = post_message(
            client,
            conversation_id,
            "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="w09-plan",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _detail_state(client, conversation_id)
        canvas1 = state1["focus"]["last_canvas"]
        plan_id = uuid.UUID(canvas1["plan_id"])
        outbound_before = canvas1["segments"][0]["legs"][0]
        return_before = canvas1["segments"][1]["legs"][0]

        pending = PendingOperation(
            operation_id="op-w09-keep",
            operation_type="BOOK_TICKET",
            status="PENDING",
            targets=[{"passenger": "本人", "segment": "RETURN"}],
            quote={"amount_fen": 12300},
            expires_at=(datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
        )
        working = parse_working_memory(state1["focus"])
        working = working.model_copy(update={"pending_operation": pending})
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                focus={
                    **state1["focus"],
                    "working_memory": working.model_dump(mode="json"),
                },
            )
        before_state = _detail_state(client, conversation_id)
        before_tables = _row_counts(
            database, ("trips", "trip_legs", "orders", "tickets", "tool_executions")
        )

        policy = post_message(
            client, conversation_id, "宠物规定是什么", client_message_id="w09-pet"
        )
        assert wait_for_run(client, policy["run_id"])["status"] == "COMPLETED"
        policy_events = read_all_events(client, policy["run_id"])
        failed = [
            event["payload"]
            for event in policy_events
            if event["type"] == "task.failed"
            and event["payload"]["tool"] == "search_railway_knowledge"
        ]
        assert len(failed) == 1
        assert failed[0]["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
        assistant = _messages(client, conversation_id)[-1]
        assert assistant["role"] == "assistant"
        assert assistant["citations"] == []
        assert "不应展示的宠物结论" not in assistant["content"]
        assert "12306" in assistant["content"]
        after_policy = _detail_state(client, conversation_id)
        assert after_policy["focus"].get("last_knowledge_qa", {}).get("status") == "UNAVAILABLE"
        for key in ("last_canvas", "active_plan"):
            assert after_policy["focus"][key] == before_state["focus"][key]
        assert after_policy["result_refs"] == before_state["result_refs"]
        assert after_policy["slots"] == before_state["slots"]
        assert parse_working_memory(after_policy["focus"]).pending_operation == pending
        after_tables = _row_counts(
            database, ("trips", "trip_legs", "orders", "tickets", "tool_executions")
        )
        for table in ("trips", "trip_legs", "orders", "tickets"):
            assert after_tables[table] == before_tables[table], table

        follow = post_message(
            client, conversation_id, "晚一小时回来", client_message_id="w09-shift"
        )
        assert wait_for_run(client, follow["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, follow["run_id"])
        completed = [
            event["payload"]["tool"]
            for event in events
            if event["type"] == "task.completed"
        ]
        assert "modify_trip" in completed
        canvas_events = [event for event in events if event["type"] == "canvas.updated"]
        assert len(canvas_events) == 1
        assert canvas_events[0]["payload"]["revision"] == 2
        state2 = _detail_state(client, conversation_id)
        assert state2["focus"]["last_canvas"]["revision"] == 2
        assert state2["focus"]["active_plan"] == {
            "trip_id": str(plan_id),
            "revision": 2,
        }
        trip_refs = [
            ref
            for ref in state2["result_refs"]
            if ref.get("kind") == "trip" and ref.get("id") == str(plan_id)
        ]
        assert [ref["revision"] for ref in trip_refs[-2:]] == [1, 2]
        assert parse_working_memory(state2["focus"]).pending_operation == pending
        assert _row_counts(database, ("orders", "tickets")) == {
            "orders": 0,
            "tickets": 0,
        }

        canvas2 = state2["focus"]["last_canvas"]
        outbound_after = canvas2["segments"][0]["legs"][0]
        return_after = canvas2["segments"][1]["legs"][0]
        assert outbound_after["candidate_id"] == outbound_before["candidate_id"]
        assert outbound_after["train_number"] == outbound_before["train_number"]
        assert outbound_after["departure_at"] == outbound_before["departure_at"]
        assert return_after["candidate_id"] != return_before["candidate_id"]
        old_departure = datetime.fromisoformat(
            return_before["departure_at"].replace("Z", "+00:00")
        )
        new_departure = datetime.fromisoformat(
            return_after["departure_at"].replace("Z", "+00:00")
        )
        assert new_departure >= old_departure + timedelta(minutes=60)
        assert new_departure > old_departure
        with database.session() as session:
            saved = trips_service.get_trip(session, plan_id)
        assert saved.revision == 2
        return_segment = saved.segments[1]
        assert return_segment.constraints.departure_after == old_departure + timedelta(
            minutes=60
        )
        assert saved.segments[0].legs[0].service_snapshot.train_number == (
            outbound_before["train_number"]
        )
