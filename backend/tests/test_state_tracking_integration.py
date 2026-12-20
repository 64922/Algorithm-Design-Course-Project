from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)
from sqlalchemy import select
from tools_api_support import FIXED_NOW, app_with_tools
from trips_test_support import _draft

from app.agent.execution_store import list_tool_executions
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_schemas import SaveTripData, SaveTripOutput
from app.conversation.display_refs import DisplayItem, create_display_collection
from app.conversation.models import Message
from app.conversation.state import update_conversation_state
from app.conversation.state_tracker import (
    PendingOperation,
    SessionMemory,
    TrackedSlot,
    WorkingMemory,
    parse_working_memory,
)
from app.core.config import Settings
from app.core.time import utc_now
from app.database.session import Database
from app.tool_contract import ToolStatus
from app.trips import service as trips_service
from app.trips.models import Passenger


def _detail_state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _location_city(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("city") or value.get("name") or "")
    return str(value)


def test_short_answer_after_policy_consultation_updates_original_trip_time_only(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已记录行程"], ["充电宝规定查询"], ["已补充出发时间"]])
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "插问后指代保持")
        first = post_message(client, conversation_id, "明天从武汉到上海", client_message_id="m1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _detail_state(client, conversation_id)
        working1 = parse_working_memory(state1["focus"])
        assert _location_city(working1.slots["PLAN"]["origin"].value) == "武汉"
        assert _location_city(working1.slots["PLAN"]["destination"].value) == "上海"
        assert working1.active_focus.get("kind") == "SEARCH"
        slots_before = state1["slots"]
        working_before = working1.model_dump(mode="json")

        policy = post_message(client, conversation_id, "充电宝能带吗", client_message_id="m2")
        assert wait_for_run(client, policy["run_id"])["status"] == "COMPLETED"
        state2 = _detail_state(client, conversation_id)
        working2 = parse_working_memory(state2["focus"])
        assert state2["slots"] == slots_before
        assert working2.model_dump(mode="json") == working_before
        assert "policy_topic" not in working2.slots.get("GLOBAL", {})

        follow = post_message(client, conversation_id, "九点以后", client_message_id="m3")
        assert wait_for_run(client, follow["run_id"])["status"] == "COMPLETED"
        state3 = _detail_state(client, conversation_id)
        working3 = parse_working_memory(state3["focus"])
        assert _location_city(working3.slots["PLAN"]["origin"].value) == "武汉"
        assert _location_city(working3.slots["PLAN"]["destination"].value) == "上海"
        window = working3.slots["PLAN"]["departure_time_window"].value
        assert isinstance(window, dict) and window.get("after") == "09:00"
        assert "policy_topic" not in working3.slots.get("PLAN", {})
        assert _location_city(state3["slots"]["origin"]) == "武汉"
        assert state3["slots"]["departure_time_window"]["after"] == "09:00"


def test_second_train_resolves_candidate_and_expired_candidate_needs_revalidation(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[["第二趟10:30到"], ["候选已过期请重新核验"], ["请确认指代哪组候选"]]
    )
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        fresh_conversation = create_conversation(client, "第二趟几点到")
        fresh_collection = create_display_collection(
            "result-fresh",
            [
                DisplayItem(
                    position=1, stable_id="C1", kind="CANDIDATE",
                    fields={"train_number": "G1001", "arrival_at": "09:00"},
                ),
                DisplayItem(
                    position=2, stable_id="C2", kind="CANDIDATE",
                    fields={"train_number": "G1003", "arrival_at": "10:30"},
                ),
            ],
            queried_at=datetime.now(UTC) - timedelta(minutes=5),
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(fresh_conversation),
                focus={
                    "session_memory": SessionMemory(
                        display_collections=[fresh_collection],
                        active_collection_id="result-fresh",
                    ).model_dump(mode="json")
                },
            )
        posted = post_message(client, fresh_conversation, "第二趟几点到")
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        state = _detail_state(client, fresh_conversation)
        working = parse_working_memory(state["focus"])
        assert working.slots["PLAN"]["options_reference"].value == "C2"
        binding = working.reference_bindings[-1]
        assert binding.stable_id == "C2"
        assert binding.display_version == 1
        assert binding.stale is False
        system = model.calls[0][0].content
        assert "C2" in system
        assert "10:30" in system
        assert "G1003" in system

        expired_conversation = create_conversation(client, "候选过期")
        expired_collection = create_display_collection(
            "result-expired",
            [
                DisplayItem(
                    position=1,
                    stable_id="E1",
                    kind="CANDIDATE",
                    fields={"arrival_at": "08:00"},
                ),
                DisplayItem(
                    position=2,
                    stable_id="E2",
                    kind="CANDIDATE",
                    fields={"arrival_at": "09:30"},
                ),
            ],
            queried_at=datetime.now(UTC) - timedelta(hours=2),
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(expired_conversation),
                focus={
                    "session_memory": SessionMemory(
                        display_collections=[expired_collection],
                        active_collection_id="result-expired",
                    ).model_dump(mode="json")
                },
            )
        expired = post_message(client, expired_conversation, "第二趟几点到")
        assert wait_for_run(client, expired["run_id"])["status"] == "COMPLETED"
        expired_state = _detail_state(client, expired_conversation)
        expired_working = parse_working_memory(expired_state["focus"])
        assert expired_working.revalidation_required
        assert expired_working.revalidation_required[0].stable_id == "E2"
        assert expired_working.revalidation_required[0].requires_revalidation is True
        expired_system = model.calls[1][0].content
        assert "requires_revalidation" in expired_system
        assert "check_availability" in expired_system
        assert "E2" in expired_system

        ambiguous_conversation = create_conversation(client, "无展示先澄清")
        ambiguous = post_message(client, ambiguous_conversation, "第二趟几点到")
        assert wait_for_run(client, ambiguous["run_id"])["status"] == "COMPLETED"
        ambiguous_state = _detail_state(client, ambiguous_conversation)
        ambiguous_working = parse_working_memory(ambiguous_state["focus"])
        assert ambiguous_working.pending_clarifications
        assert ambiguous_working.pending_clarifications[0].code == "REFERENCE_AMBIGUOUS"
        assert "REFERENCE_AMBIGUOUS" in model.calls[2][0].content


def test_new_conversation_does_not_inherit_focus_summary_or_preferences(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["第一会话回答"], ["第二会话回答"]])
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        first_id = create_conversation(client, "旧会话")
        first = post_message(client, first_id, "明天从武汉到上海", client_message_id="a1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"

        second_id = create_conversation(client, "新会话")
        second = post_message(client, second_id, "比较周五周六票价", client_message_id="b1")
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        second_events = read_all_events(client, second["run_id"])
        assert terminal_types(second_events) == ["run.completed"]
        assert not any(
            event["type"] == "task.started"
            and event["payload"].get("tool") == "search_trains"
            for event in second_events
        )
        second_state = _detail_state(client, second_id)
        assert "origin" not in second_state["slots"]
        assert "destination" not in second_state["slots"]
        assert second_state["summary"] is None
        assert parse_working_memory(second_state["focus"]).pending_operation is None
        second_system = model.calls[1][0].content
        assert "武汉" not in second_system
        assert "上海" not in second_system


def test_resume_confirm_cancel_duplicate_and_cancel_do_not_replay_write_tools(
    settings: Settings,
) -> None:
    writes = {"count": 0}
    trip_id = uuid.uuid4()

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)

        def save_handler(payload: Any, _context: Any) -> Any:
            writes["count"] += 1
            return SaveTripOutput(
                status=ToolStatus.SUCCESS,
                data=SaveTripData(trip_id=payload.trip_id, revision=payload.revision),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        registry.override("save_trip", available=True, handler=save_handler)
        return registry

    model = ControlledModel(answers=[["第一轮"], ["第二轮"], ["第三轮"], ["第四轮"]])
    pending = PendingOperation(
        operation_id="op-keep-1",
        operation_type="BOOK_TICKET",
        status="PENDING",
        targets=[{"passenger": "本人", "segment": "OUTBOUND"}],
        quote={"amount_fen": 12300},
        expected_revision=2,
        expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
    )
    with app_with_tools(
        settings, model, registry_factory=registry_factory
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "不重放写操作")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[{"kind": "plan", "id": str(trip_id), "revision": 1}],
                focus={
                    "working_memory": WorkingMemory(
                        turn=1, pending_operation=pending
                    ).model_dump(mode="json")
                },
            )
        for index, text in enumerate(
            ("确认，就按这个办", "继续刚才的查询", "重试刚才的办理", "等等"), start=1
        ):
            posted = post_message(
                client, conversation_id, text, client_message_id=f"np-{index}"
            )
            assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        assert writes["count"] == 0
        state = _detail_state(client, conversation_id)
        working = parse_working_memory(state["focus"])
        assert working.pending_operation is not None
        assert working.pending_operation.confirmed is False
        assert working.pending_operation.status == "PAUSED"
        assert list_tool_executions(database, uuid.UUID(posted["run_id"])) == []
        all_events = read_all_events(client, posted["run_id"])
        assert not any(
            event["type"] in {"task.started", "task.completed"}
            and event["payload"].get("tool") == "save_trip"
            for event in all_events
        )

        # 幂等重复提交同一条客户端消息不会重放执行或写工具。
        calls_before = len(model.calls)
        duplicate = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={"client_message_id": "np-4", "content": "等等", "source": "text"},
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["run_id"] == posted["run_id"]
        assert len(model.calls) == calls_before
        assert writes["count"] == 0

    # 停止正在生成的确认轮不会确认或重放待办写操作。
    gate = threading.Event()
    cancel_model = ControlledModel(chunks=["部分回答", "不应出现"], gate=gate)
    with app_with_tools(
        settings, cancel_model, registry_factory=registry_factory
    ) as (database, _registry, app, client):
        cancel_id = create_conversation(client, "停止不重放")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(cancel_id),
                focus={
                    "working_memory": WorkingMemory(
                        turn=1, pending_operation=pending
                    ).model_dump(mode="json")
                },
            )
        try:
            posted = post_message(client, cancel_id, "确认，就按这个办")
            assert cancel_model.first_sent.wait(timeout=3)
            response = client.post(f"/api/runs/{posted['run_id']}/cancel")
            assert response.status_code == 200
            assert response.json()["status"] == "CANCELLED"
            assert writes["count"] == 0
            cancelled_state = _detail_state(client, cancel_id)
            cancelled_working = parse_working_memory(cancelled_state["focus"])
            assert cancelled_working.pending_operation is not None
            assert cancelled_working.pending_operation.status == "PENDING"
            assert cancelled_working.pending_operation.confirmed is False
            assert list_tool_executions(database, uuid.UUID(posted["run_id"])) == []
        finally:
            gate.set()
            time.sleep(0.05)


def test_over_12_turns_rolls_early_messages_into_persisted_summary(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["收到第14轮"])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "滚动摘要")
        base_time = utc_now() - timedelta(hours=1)
        with database.session() as session:
            for index in range(13):
                for role, content in (
                    ("user", f"之前问题{index + 1}"),
                    ("assistant", f"之前回答{index + 1}"),
                ):
                    session.add(
                        Message(
                            id=uuid.uuid4(),
                            conversation_id=uuid.UUID(conversation_id),
                            client_message_id=f"seed-{index}-{role}",
                            role=role,
                            content=content,
                            citations=[],
                            status="COMPLETED",
                            feedback=None,
                            created_at=base_time
                            + timedelta(seconds=index * 2 + (0 if role == "user" else 1)),
                        )
                    )
        posted = post_message(client, conversation_id, "第14轮新问题")
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        state = _detail_state(client, conversation_id)
        assert state["summary"] is not None
        assert "之前问题1" in state["summary"]
        assert (
            SessionMemory.model_validate(state["focus"]["session_memory"])
            .summarized_message_count
            == 4
        )
        sent = model.calls[0]
        assert "会话滚动摘要" in sent[0].content
        chat_messages = [(item.role, item.content) for item in sent[1:]]
        assert len(chat_messages) == 23
        assert chat_messages[0][1] == "之前问题3"
        assert chat_messages[-1] == ("user", "第14轮新问题")

        follow = post_message(
            client, conversation_id, "第15轮新问题", client_message_id="m15"
        )
        assert wait_for_run(client, follow["run_id"])["status"] == "COMPLETED"
        state15 = _detail_state(client, conversation_id)
        assert state15["summary"] is not None
        assert state15["summary"].count("之前问题1") == 1
        assert state15["summary"].count("之前问题2") == 1
        assert "之前问题3" in state15["summary"]
        assert (
            SessionMemory.model_validate(state15["focus"]["session_memory"])
            .summarized_message_count
            == 6
        )
        sent15 = model.calls[1]
        chat_messages15 = [(item.role, item.content) for item in sent15[1:]]
        assert len(chat_messages15) == 23
        assert chat_messages15[0][1] == "之前问题4"
        assert chat_messages15[-1] == ("user", "第15轮新问题")


def test_bound_saved_plan_populates_trip_source_and_confirms_plan_facts(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["继续行程"])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "绑定已保存计划")
        with database.session() as session:
            passenger_id = session.scalars(
                select(Passenger.id).order_by(Passenger.position)
            ).first()
            assert passenger_id is not None
            plan = trips_service.create_trip(session, _draft(passenger_id))
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[
                    {"kind": "plan", "id": str(plan.id), "revision": plan.revision}
                ],
                focus={
                    "working_memory": WorkingMemory(
                        turn=1,
                        slots={
                            "PLAN": {
                                "origin": TrackedSlot(
                                    field="origin",
                                    value="北京",
                                    source="SESSION_REQUIREMENT",
                                    priority=30,
                                    turn=1,
                                    target="PLAN",
                                )
                            }
                        },
                    ).model_dump(mode="json")
                },
            )
            plan_id = str(plan.id)
        posted = post_message(client, conversation_id, "继续刚才的行程")
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        state = _detail_state(client, conversation_id)
        working = parse_working_memory(state["focus"])
        origin = working.slots["PLAN"]["origin"]
        assert _location_city(origin.value) == "武汉"
        assert origin.source == "CONFIRMED_PLAN"
        system = model.calls[0][0].content
        assert "【上下文来源：TRIP】" in system
        assert plan_id in system
        assert "武汉" in system
        assert "上海" in system
