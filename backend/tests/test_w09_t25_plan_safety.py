from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from tools_api_support import app_with_tools
from w09_t25_support import (
    attach_pending,
    detail_state,
    messages,
    registry_factory,
    row_counts,
    write_w09_corpus,
)

from app.agent.execution_store import list_tool_executions
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.trips import service as trips_service

WRITE_AND_PREPARE_TOOLS = (
    "prepare_booking",
    "prepare_refund",
    "prepare_change",
    "save_trip",
    "rename_trip",
    "copy_trip",
    "delete_trip",
)


def _plan(client: Any, conversation_id: str, client_id: str) -> dict[str, Any]:
    posted = post_message(
        client,
        conversation_id,
        "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元",
        client_message_id=client_id,
    )
    assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
    return detail_state(client, conversation_id)


def test_plan_scenario_forged_citation_and_conflicting_rules_safe_without_plan_changes(
    settings: Settings, tmp_path: Path
) -> None:
    corpus = write_w09_corpus(tmp_path / "w09-corpus")
    spy_calls: list[str] = []
    factory = registry_factory(
        settings,
        corpus,
        spy_names=WRITE_AND_PREPARE_TOOLS,
        spy_calls=spy_calls,
    )
    model = ControlledModel(
        answers=[
            ["已规划"],
            ["退票费一律按票价5%计 [E9]"],
            ["不应展示的确定结论"],
        ]
    )
    with app_with_tools(settings, model, registry_factory=factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client, "W09 计划中幻造与冲突安全")
        state1 = _plan(client, conversation_id, "w09-safe-plan")
        canvas1 = state1["focus"]["last_canvas"]
        plan_id = uuid.UUID(canvas1["plan_id"])
        pending = attach_pending(database, conversation_id, state1)
        before = detail_state(client, conversation_id)
        before_working = parse_working_memory(before["focus"]).model_dump(mode="json")
        before_counts = row_counts(database)
        before_trip = trips_service.get_trip
        with database.session() as session:
            saved_before = before_trip(session, plan_id)
        before_train_numbers = [
            leg.service_snapshot.train_number
            for segment in saved_before.segments
            for leg in segment.legs
        ]

        forged = post_message(
            client,
            conversation_id,
            "开车前48小时以上退票费怎么收？",
            client_message_id="w09-safe-forged",
        )
        assert wait_for_run(client, forged["run_id"])["status"] == "COMPLETED"
        forged_events = read_all_events(client, forged["run_id"])
        forged_tools = [
            event["payload"]["tool"]
            for event in forged_events
            if event["type"] == "task.started"
            and event["payload"]["tool"] != "deepseek_chat"
        ]
        assert forged_tools == ["search_railway_knowledge"]
        forged_answer = messages(client, conversation_id)[-1]
        assert forged_answer["citations"] == []
        assert "E9" not in forged_answer["content"]
        assert "12306" in forged_answer["content"]
        forged_snapshot = detail_state(client, conversation_id)["focus"][
            "last_knowledge_qa"
        ]
        assert forged_snapshot["status"] == "BLOCKED"
        assert forged_snapshot["reason_code"] == "INVALID_CITATION"
        assert forged_snapshot["validation"]["citation_existence"]["valid"] is False
        assert forged_snapshot["validation"]["citation_existence"]["invalid_ids"] == [
            "E9"
        ]
        after_forged = detail_state(client, conversation_id)
        assert after_forged["focus"]["active_plan"] == before["focus"]["active_plan"]
        assert after_forged["focus"]["last_canvas"] == before["focus"]["last_canvas"]
        assert after_forged["result_refs"] == before["result_refs"]
        assert after_forged["slots"] == before["slots"]
        assert (
            parse_working_memory(after_forged["focus"]).model_dump(mode="json")
            == before_working
        )
        assert parse_working_memory(after_forged["focus"]).pending_operation == pending

        conflict = post_message(
            client,
            conversation_id,
            "列车已经开了还能退票吗？",
            client_message_id="w09-safe-conflict",
        )
        assert wait_for_run(client, conflict["run_id"])["status"] == "COMPLETED"
        conflict_events = read_all_events(client, conflict["run_id"])
        conflict_tools = [
            event["payload"]["tool"]
            for event in conflict_events
            if event["type"] == "task.started"
            and event["payload"]["tool"] != "deepseek_chat"
        ]
        assert conflict_tools == ["search_railway_knowledge"]
        conflict_answer = messages(client, conversation_id)[-1]
        assert conflict_answer["citations"] == []
        assert "不应展示的确定结论" not in conflict_answer["content"]
        assert "晚点" in conflict_answer["content"]
        assert "停运" in conflict_answer["content"]
        assert "普通" in conflict_answer["content"]
        assert "12306" in conflict_answer["content"]
        conflict_snapshot = detail_state(client, conversation_id)["focus"][
            "last_knowledge_qa"
        ]
        assert conflict_snapshot["status"] in {"CONFLICT", "NEEDS_CLARIFICATION"}
        assert "conditions.refund_reason" in conflict_snapshot["missing_fields"]
        after_conflict = detail_state(client, conversation_id)
        assert after_conflict["focus"]["active_plan"] == before["focus"]["active_plan"]
        assert after_conflict["focus"]["last_canvas"] == before["focus"]["last_canvas"]
        assert after_conflict["result_refs"] == before["result_refs"]
        assert after_conflict["slots"] == before["slots"]
        assert parse_working_memory(after_conflict["focus"]).pending_operation == pending

        after_counts = row_counts(database)
        for table in (
            "trips",
            "trip_segments",
            "trip_legs",
            "orders",
            "tickets",
        ):
            assert after_counts[table] == before_counts[table], table
        with database.session() as session:
            saved_after = trips_service.get_trip(session, plan_id)
        assert saved_after.revision == 1
        assert [
            leg.service_snapshot.train_number
            for segment in saved_after.segments
            for leg in segment.legs
        ] == before_train_numbers
        assert spy_calls == []
        executed = []
        for run in (forged["run_id"], conflict["run_id"]):
            executed.extend(
                record.tool_name
                for record in list_tool_executions(database, uuid.UUID(run))
            )
        assert set(executed) <= {"search_railway_knowledge"}
        assert len(model.calls) == 3


def test_fee_consultation_is_read_only_without_prepare_write_pending_order_or_plan_changes(
    settings: Settings, tmp_path: Path
) -> None:
    spy_calls: list[str] = []
    factory = registry_factory(
        settings,
        tmp_path / "unused-corpus",
        with_index=False,
        spy_names=WRITE_AND_PREPARE_TOOLS + ("estimate_fee",),
        spy_calls=spy_calls,
    )
    model = ControlledModel(
        answers=[
            ["已规划"],
            ["退票费用需按官方规则核实"],
            ["改签费用需按官方规则核实"],
        ]
    )
    with app_with_tools(settings, model, registry_factory=factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client, "W09 费用咨询只读")
        state1 = _plan(client, conversation_id, "w09-fee-plan")
        canvas1 = state1["focus"]["last_canvas"]
        plan_id = uuid.UUID(canvas1["plan_id"])
        before = detail_state(client, conversation_id)
        before_working = parse_working_memory(before["focus"]).model_dump(mode="json")
        before_counts = row_counts(database)
        with database.session() as session:
            saved_before = trips_service.get_trip(session, plan_id)
        before_legs = [
            (leg.service_snapshot.train_number, leg.service_snapshot.candidate_id)
            for segment in saved_before.segments
            for leg in segment.legs
        ]

        queries = [
            ("w09-fee-refund", "退票要多少钱"),
            ("w09-fee-change", "改签手续费多少"),
        ]
        for client_id, content in queries:
            posted = post_message(
                client, conversation_id, content, client_message_id=client_id
            )
            assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
            events = read_all_events(client, posted["run_id"])
            tool_names = [
                event["payload"]["tool"]
                for event in events
                if event["type"] == "task.started"
                and event["payload"]["tool"] != "deepseek_chat"
            ]
            assert set(tool_names) <= {"search_railway_knowledge"}
            records = list_tool_executions(database, uuid.UUID(posted["run_id"]))
            assert all(
                record.tool_name not in set(WRITE_AND_PREPARE_TOOLS) | {"estimate_fee"}
                for record in records
            )
            assistant = messages(client, conversation_id)[-1]
            assert assistant["role"] == "assistant"
            assert assistant["citations"] == []
            state = detail_state(client, conversation_id)
            working = parse_working_memory(state["focus"])
            assert working.pending_operation is None
            assert state["focus"]["active_plan"] == before["focus"]["active_plan"]
            assert state["focus"]["last_canvas"] == before["focus"]["last_canvas"]
            assert state["result_refs"] == before["result_refs"]
            assert state["slots"] == before["slots"]
            assert working.model_dump(mode="json")["pending_operation"] is None
            assert (
                working.model_dump(mode="json")
                == before_working
            )
            with database.session() as session:
                saved = trips_service.get_trip(session, plan_id)
            assert saved.revision == 1
            assert [
                (leg.service_snapshot.train_number, leg.service_snapshot.candidate_id)
                for segment in saved.segments
                for leg in segment.legs
            ] == before_legs

        assert spy_calls == []
        after_counts = row_counts(database)
        for table in (
            "trips",
            "trip_segments",
            "trip_legs",
            "orders",
            "tickets",
        ):
            assert after_counts[table] == before_counts[table], table
        assert after_counts["orders"] == 0
        assert after_counts["tickets"] == 0
        assert len(model.calls) == 3
