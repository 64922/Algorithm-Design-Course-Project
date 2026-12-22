from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)
from test_knowledge_qa_api import _app_with_qa
from tools_api_support import (
    FIXED_NOW,
    app_with_tools,
    tool_context_payload,
)
from w09_t25_support import (
    attach_pending,
    detail_state,
    messages,
    registry_factory,
    row_counts,
    write_w09_corpus,
)

from app.agent.execution_store import list_tool_executions
from app.agent.tool_registry import (
    ALL_TOOL_NAMES,
    ToolMode,
    create_tool_registry,
)
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.trips import service as trips_service


def test_readonly_knowledge_tools_registered_and_no_write_or_ticket_tools(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        assert len(ALL_TOOL_NAMES) == 22
        for name in ("search_railway_knowledge", "get_knowledge_source"):
            spec = registry.spec(name)
            assert spec is not None
            assert spec.available is True
            assert spec.handler is not None
            assert spec.mode is ToolMode.READ
            assert spec.unavailable_reason is None
            assert spec.input_model.model_config.get("extra") == "forbid"
            assert spec.output_model.model_config.get("extra") == "forbid"
        change = registry.spec("prepare_change")
        assert change is not None
        assert change.available is True
        assert change.handler is not None
        assert change.mode is ToolMode.WRITE
        assert change.unavailable_reason is None
        refund = registry.spec("prepare_refund")
        assert refund is not None and refund.available is True
        assert refund.handler is not None and refund.mode is ToolMode.WRITE
        estimate = registry.spec("estimate_fee")
        assert estimate is not None and estimate.available is True
        assert estimate.handler is not None and estimate.mode is ToolMode.READ
        for name in ("prepare_booking", "list_orders", "get_order_details"):
            spec = registry.spec(name)
            assert spec is not None
            assert spec.available is True
            assert spec.handler is not None
            assert spec.unavailable_reason is None
        for name in ("save_trip", "rename_trip", "copy_trip", "delete_trip"):
            spec = registry.spec(name)
            assert spec is not None
            assert spec.available is True
            assert spec.handler is not None
            assert spec.unavailable_reason is None
        assert not {
            "book_ticket",
            "submit_order",
            "confirm_order",
            "refund_ticket",
            "submit_transaction",
        } & set(registry.names())
    finally:
        database.dispose()


def test_student_followup_keeps_topic_clears_on_switch_with_provenance(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[
            ["符合条件的学生每学年可购买四次单程学生优惠票 [E1]"],
            ["毕业生凭盖有院校公章的学校书面证明当年可购买1次从学校所在地出发的学生优惠票 [E1]"],
            ["开车前8天（含）以上退票不收取退票费 [E1]"],
        ]
    )
    with _app_with_qa(settings, model) as (database, _registry, client):
        conversation_id = create_conversation(client, "W09 主题延续与切换")
        first = post_message(
            client, conversation_id, "学生优惠票怎么买？", client_message_id="w09-s1"
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        second = post_message(
            client, conversation_id, "那毕业生呢？", client_message_id="w09-s2"
        )
        run2 = wait_for_run(client, second["run_id"])
        assert run2["status"] == "COMPLETED"
        snapshot2 = detail_state(client, conversation_id)["focus"]["last_knowledge_qa"]
        resolution2 = snapshot2["resolution"]
        assert resolution2["original_query"] == "那毕业生呢？"
        assert resolution2["followed_from"] == "学生优惠票怎么买？"
        assert resolution2["topic"] == "STUDENT_TICKET"
        assert resolution2["conditions"] == {"policy_topic": "STUDENT_TICKET"}
        assert resolution2["is_followup"] is True
        assert "毕业生" in resolution2["resolved_query"]
        assert "学生优惠票" in resolution2["resolved_query"]
        items = messages(client, conversation_id)
        follow_citation = items[-1]["citations"][0]
        assert follow_citation["evidence_id"] == "E1"
        assert follow_citation["version"] == "2026-12-20"
        assert "毕业生" in follow_citation["excerpt"]
        reader = client.get(follow_citation["reader_url"])
        assert reader.status_code == 200, reader.text
        assert any(
            "毕业生" in chunk["content"] for chunk in reader.json()["chunks"]
        )
        assert run2["result"]["citations"] == items[-1]["citations"]
        assert "E1" in model.calls[1][0].content

        third = post_message(
            client, conversation_id, "退票费怎么收？", client_message_id="w09-s3"
        )
        assert wait_for_run(client, third["run_id"])["status"] == "COMPLETED"
        snapshot3 = detail_state(client, conversation_id)["focus"]["last_knowledge_qa"]
        resolution3 = snapshot3["resolution"]
        assert resolution3["topic"] == "REFUND"
        assert resolution3["topic_changed"] is True
        assert resolution3["cleared_context"]
        assert resolution3["conditions"] == {"policy_topic": "REFUND"}
        assert "学生" not in resolution3["resolved_query"]
        assert "毕业生" not in resolution3["resolved_query"]
        third_items = messages(client, conversation_id)
        assert third_items[-1]["citations"][0]["title"] == "售票窗口退票"
        assert third_items[-1]["citations"][0]["version"] == "2026-12-20"
        assert row_counts(database)["trips"] == 0
        assert len(model.calls) == 3


def test_compare_two_days_and_policy_parallel_knowledge_failure_still_delivers_prices(
    settings: Settings, monkeypatch: Any
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["周五周六票价已返回，退票政策检索不可用"])
    barrier = threading.Barrier(3, timeout=3.0)
    originals: dict[str, Any] = {}

    def factory(database: Database) -> Any:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        for name in ("search_trains", "search_railway_knowledge"):
            spec = registry.spec(name)
            assert spec is not None and spec.handler is not None
            originals[name] = spec.handler

            def wrapped(payload: Any, context: Any, _name: str = name) -> Any:
                barrier.wait()
                return originals[_name](payload, context)

            registry.override(name, handler=wrapped)
        return registry

    with app_with_tools(settings, model, registry_factory=factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client, "W09 复合查询")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(
            client,
            conversation_id,
            "比较周五周六票价，顺便查退票规定",
            client_message_id="w09-mixed",
        )
        run_id = posted["run_id"]
        assert wait_for_run(client, run_id)["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        tool_starts = [
            event
            for event in events
            if event["type"] == "task.started"
            and event["payload"]["tool"] != "deepseek_chat"
        ]
        assert sorted(event["payload"]["tool"] for event in tool_starts) == [
            "search_railway_knowledge",
            "search_trains",
            "search_trains",
        ]
        first_completed_index = min(
            index
            for index, event in enumerate(events)
            if event["type"] == "task.completed"
            and event["payload"]["tool"] != "deepseek_chat"
        )
        assert all(
            events.index(event) < first_completed_index for event in tool_starts
        )
        completed_searches = [
            event
            for event in events
            if event["type"] == "task.completed"
            and event["payload"]["tool"] == "search_trains"
        ]
        assert len(completed_searches) == 2
        failed = [
            event["payload"]
            for event in events
            if event["type"] == "task.failed"
        ]
        assert len(failed) == 1
        assert failed[0]["tool"] == "search_railway_knowledge"
        assert failed[0]["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
        first_delta_index = next(
            index for index, event in enumerate(events) if event["type"] == "message.delta"
        )
        assert all(
            events.index(event) < first_delta_index for event in completed_searches
        )
        assert len(model.calls) == 1
        tool_payload = tool_context_payload(model.calls[0][0].content)
        search_entries = [
            item for item in tool_payload["tasks"] if item["tool"] == "search_trains"
        ]
        assert len(search_entries) == 2
        assert all(item["status"] == "COMPLETED" for item in search_entries)
        assert sorted(
            item["data"]["data"]["departure_date"] for item in search_entries
        ) == ["2026-12-25", "2026-12-26"]
        assert all(item["data"]["data"]["items"] for item in search_entries)
        knowledge_entry = next(
            item
            for item in tool_payload["tasks"]
            if item["tool"] == "search_railway_knowledge"
        )
        assert knowledge_entry["status"] == "FAILED"
        assert knowledge_entry["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
        assert knowledge_entry.get("data") is None
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert sorted(record.status for record in records) == [
            "COMPLETED",
            "COMPLETED",
            "FAILED",
        ]


def test_fixed_plan_pet_policy_citation_then_relative_return_shift_preserves_state(
    settings: Settings, tmp_path: Path
) -> None:
    corpus = write_w09_corpus(tmp_path / "w09-corpus")
    spy_calls: list[str] = []
    spy_names = (
        "prepare_booking",
        "prepare_refund",
        "prepare_change",
        "save_trip",
        "rename_trip",
        "copy_trip",
        "delete_trip",
    )
    factory = registry_factory(
        settings, corpus, spy_names=spy_names, spy_calls=spy_calls
    )
    model = ControlledModel(
        answers=[
            ["已规划"],
            ["活动物不得随身携带乘车，请勿携带宠物进站 [E1]"],
            ["已把返程推迟一小时"],
        ]
    )
    with app_with_tools(settings, model, registry_factory=factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client, "W09 计划插问宠物后续修改")
        first = post_message(
            client,
            conversation_id,
            "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
            client_message_id="w09-p-plan",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = detail_state(client, conversation_id)
        canvas1 = state1["focus"]["last_canvas"]
        plan_id = uuid.UUID(canvas1["plan_id"])
        outbound_before = canvas1["segments"][0]["legs"][0]
        return_before = canvas1["segments"][1]["legs"][0]
        pending = attach_pending(database, conversation_id, state1)
        before = detail_state(client, conversation_id)
        before_counts = row_counts(database)

        pet = post_message(
            client, conversation_id, "宠物规定是什么", client_message_id="w09-p-pet"
        )
        assert wait_for_run(client, pet["run_id"])["status"] == "COMPLETED"
        pet_events = read_all_events(client, pet["run_id"])
        pet_tools = [
            event["payload"]["tool"]
            for event in pet_events
            if event["type"] == "task.started"
            and event["payload"]["tool"] != "deepseek_chat"
        ]
        assert pet_tools == ["search_railway_knowledge"]
        pet_assistant = messages(client, conversation_id)[-1]
        assert pet_assistant["citations"]
        citation = pet_assistant["citations"][0]
        assert citation["evidence_id"] == "E1"
        assert citation["version"] == "2026-12-20"
        assert "宠物" in citation["excerpt"]
        reader = client.get(citation["reader_url"])
        assert reader.status_code == 200, reader.text
        pet_snapshot = detail_state(client, conversation_id)["focus"]["last_knowledge_qa"]
        assert pet_snapshot["status"] == "ANSWERED"
        assert pet_snapshot["resolution"]["original_query"] == "宠物规定是什么"
        assert pet_snapshot["resolution"]["conditions"] == {"policy_topic": "PET"}
        after_pet = detail_state(client, conversation_id)
        for key in ("last_canvas", "active_plan"):
            assert after_pet["focus"][key] == before["focus"][key]
        assert after_pet["result_refs"] == before["result_refs"]
        assert after_pet["slots"] == before["slots"]
        assert parse_working_memory(after_pet["focus"]).pending_operation == pending
        with database.session() as session:
            saved = trips_service.get_trip(session, plan_id)
        assert saved.revision == 1
        assert saved.segments[0].legs[0].service_snapshot.train_number == (
            outbound_before["train_number"]
        )
        assert saved.segments[1].legs[0].service_snapshot.train_number == (
            return_before["train_number"]
        )
        after_pet_counts = row_counts(database)
        for table in ("trips", "trip_segments", "trip_legs", "orders", "tickets"):
            assert after_pet_counts[table] == before_counts[table], table
        assert spy_calls == []

        follow = post_message(
            client, conversation_id, "晚一小时回来", client_message_id="w09-p-shift"
        )
        assert wait_for_run(client, follow["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, follow["run_id"])
        assert any(
            event["type"] == "task.completed"
            and event["payload"]["tool"] == "modify_trip"
            for event in events
        )
        canvas_events = [event for event in events if event["type"] == "canvas.updated"]
        assert len(canvas_events) == 1
        assert canvas_events[0]["payload"]["revision"] == 2
        state2 = detail_state(client, conversation_id)
        canvas2 = state2["focus"]["last_canvas"]
        assert canvas2["revision"] == 2
        assert state2["focus"]["active_plan"] == {
            "trip_id": str(plan_id),
            "revision": 2,
        }
        trip_revisions = [
            ref["revision"]
            for ref in state2["result_refs"]
            if ref.get("kind") == "trip" and ref.get("id") == str(plan_id)
        ]
        assert trip_revisions[-2:] == [1, 2]
        assert parse_working_memory(state2["focus"]).pending_operation == pending
        assert state2["focus"].get("last_knowledge_qa") is not None
        outbound_after = canvas2["segments"][0]["legs"][0]
        return_after = canvas2["segments"][1]["legs"][0]
        assert outbound_after["candidate_id"] == outbound_before["candidate_id"]
        assert return_after["candidate_id"] != return_before["candidate_id"]
        old_departure = datetime.fromisoformat(
            return_before["departure_at"].replace("Z", "+00:00")
        )
        new_departure = datetime.fromisoformat(
            return_after["departure_at"].replace("Z", "+00:00")
        )
        assert new_departure >= old_departure + timedelta(minutes=60)
        with database.session() as session:
            saved2 = trips_service.get_trip(session, plan_id)
        assert saved2.revision == 2
        assert saved2.segments[1].constraints.departure_after == (
            old_departure + timedelta(minutes=60)
        )
        final_counts = row_counts(database)
        assert final_counts["orders"] == 0
        assert final_counts["tickets"] == 0
        assert final_counts["trips"] == 1
        assert spy_calls == []
