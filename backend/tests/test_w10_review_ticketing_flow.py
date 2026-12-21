from __future__ import annotations

import asyncio
import uuid

import pytest
from run_support import (
    ControlledModel,
    capture_railmind_logs,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import select, text
from test_business_semantics import FakeLocalPredictor
from test_w10_ticketing_flow import (
    NOW,
    PLAN_TEXT,
    _counts,
    _inventory,
    _send,
    _state,
    _ticket_app,
    _tools,
)
from w10_ticketing_support import (
    build_ticketing_env,
    make_quote,
    table_counts,
)

from app.agent.confirmation_stage import execute_confirmation_stage
from app.agent.tool_registry import create_tool_registry
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.core.time import SHANGHAI_TZ
from app.nlp.service import SemanticService
from app.ticketing import service as ticketing_service
from app.ticketing.models import Order, PendingOperationRecord


def _pending(client, conversation_id: str):  # type: ignore[no-untyped-def]
    state = _state(client, conversation_id)
    pending = parse_working_memory(state["focus"]).pending_operation
    assert pending is not None
    return pending, state


def test_order_queries_do_not_confirm_and_negative_booking_cancels_pending(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"], ["已查询"], ["已取消"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        from run_support import create_conversation

        conversation_id = create_conversation(client, "订单查询与否定购票")
        _send(client, conversation_id, PLAN_TEXT, "neg-plan")
        prepare = _send(client, conversation_id, "按这个方案买往返车票", "neg-prepare")
        assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
        pending, _ = _pending(client, conversation_id)
        inventory_before = _inventory(database)
        before_counts = _counts(database)

        for index, text_value in enumerate(("确认订单状态", "查看确认订单详情")):
            query = _send(client, conversation_id, text_value, f"neg-query-{index}")
            tools = _tools(read_all_events(client, query["run_id"]))
            assert "confirm_pending_operation" not in tools
            assert "list_orders" in tools
            still = _pending(client, conversation_id)[0]
            assert still.operation_id == pending.operation_id
            assert still.status == "PENDING"
            assert _counts(database) == before_counts
            assert _inventory(database) == inventory_before

        cancelled = _send(client, conversation_id, "先不买票", "neg-cancel-1")
        assert "prepare_booking" not in _tools(read_all_events(client, cancelled["run_id"]))
        state = _state(client, conversation_id)
        assert parse_working_memory(state["focus"]).pending_operation.status == "CANCELLED"
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "CANCELLED"
        assert _counts(database)["orders"] == 0
        assert _inventory(database) == inventory_before

        # 再次否定表达同样不派发购票、不建待办。
        for index, text_value in enumerate(("不要买票", "不买票", "别订票")):
            denied = _send(client, conversation_id, text_value, f"neg-deny-{index}")
            assert "prepare_booking" not in _tools(read_all_events(client, denied["run_id"]))
        assert _counts(database)["pending_operations"] == before_counts["pending_operations"]
        assert _counts(database)["orders"] == 0


def test_passenger_pronouns_subset_and_unknown_passenger_no_dispatch(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (_database, _registry, client, _clock):
        from run_support import create_conversation

        conversation_id = create_conversation(client, "乘车人指代")
        _send(client, conversation_id, PLAN_TEXT, "pax-plan")
        self_only = _send(client, conversation_id, "只给我买票", "pax-self")
        assert "prepare_booking" in _tools(read_all_events(client, self_only["run_id"]))
        pending, _ = _pending(client, conversation_id)
        assert pending.quote["passenger_count"] == 1
        assert pending.quote["ticket_count"] == 2
        with _database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None
            assert [item["passenger_name"] for item in row.quote["tickets"]] == [
                "本人",
                "本人",
            ]

        both = _send(client, conversation_id, "给我和小王买票", "pax-both")
        assert "prepare_booking" in _tools(read_all_events(client, both["run_id"]))
        pending2, _ = _pending(client, conversation_id)
        assert pending2.quote["passenger_count"] == 2
        assert pending2.quote["ticket_count"] == 4
        with _database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending2.operation_id))
            assert row is not None
            names = {item["passenger_name"] for item in row.quote["tickets"]}
            assert names == {"本人", "小王"}

        everyone = _send(client, conversation_id, "所有人的票", "pax-all")
        assert "prepare_booking" in _tools(read_all_events(client, everyone["run_id"]))
        pending3, _ = _pending(client, conversation_id)
        assert pending3.quote["passenger_count"] == 2
        assert pending3.quote["ticket_count"] == 4

        for index, text_value in enumerate(("给小赵买票", "给小王和小李买", "只买小赵的票")):
            refused = _send(client, conversation_id, text_value, f"pax-bad-{index}")
            assert "prepare_booking" not in _tools(
                read_all_events(client, refused["run_id"])
            )
            still = _pending(client, conversation_id)[0]
            assert still.operation_id == pending3.operation_id
        with _database.session() as session:
            rows = list(session.scalars(select(PendingOperationRecord)))
            assert len(rows) == 3


def test_segment_selection_flow_confirm_only_selected_segment(settings: Settings) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        from run_support import create_conversation

        conversation_id = create_conversation(client, "指定行程段购票")
        _send(client, conversation_id, PLAN_TEXT, "seg-plan")
        state = _state(client, conversation_id)
        plan_id = state["focus"]["active_plan"]["trip_id"]
        response = client.get(f"/api/trips/{plan_id}")
        canvas = response.json()["canvas"]
        segment_keys = {
            segment["position"]: [
                (leg["candidate_id"].replace("-", "").lower(), leg["seat_type"])
                for leg in segment["legs"]
            ]
            for segment in canvas["segments"]
        }
        inventory_before = _inventory(database)

        outbound = _send(client, conversation_id, "只买去程的票", "seg-outbound")
        assert "prepare_booking" in _tools(read_all_events(client, outbound["run_id"]))
        pending, _ = _pending(client, conversation_id)
        assert pending.quote["ticket_count"] == 2
        assert "segment_positions" in pending.quote
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None
            assert row.quote["segment_positions"] == [1]
            assert len(row.quote["tickets"]) == 2
            assert {item["segment_position"] for item in row.quote["tickets"]} == {1}
            quote_total = row.quote["total_amount_fen"]
            selected_candidate = row.quote["tickets"][0]["candidate_id"]
            assert str(selected_candidate).replace("-", "").lower() in {
                key[0] for key in segment_keys[1]
            }
        assert _inventory(database) == inventory_before

        confirm = _send(client, conversation_id, "确认模拟购票", "seg-confirm")
        assert "confirm_pending_operation" in _tools(read_all_events(client, confirm["run_id"]))
        orders = client.get("/api/orders").json()["items"]
        assert len(orders) == 1 and orders[0]["ticket_count"] == 2
        assert orders[0]["total_amount_fen"] == quote_total
        detail = client.get(f"/api/orders/{orders[0]['order_id']}").json()
        assert {item["segment_position"] for item in detail["tickets"]} == {1}
        assert len(detail["tickets"]) == 2
        after = _inventory(database)
        changed = {key for key in inventory_before if inventory_before[key] != after[key]}
        assert changed
        assert changed <= set(segment_keys[1])
        assert not (changed & set(segment_keys[2]))
        assert all(
            before == after[key] or after[key] == (before or 0) - 2
            for key, before in inventory_before.items()
        )

        for key, text_value, expected_segments, expected_tickets in (
            ("seg-return", "只买返程", [2], 2),
            ("seg-second", "只买第2段的票", [2], 2),
            ("seg-sh-to-wh", "只买上海到武汉的票", [2], 2),
            ("seg-wh-to-sh", "只买武汉到上海的票", [1], 2),
        ):
            posted = _send(client, conversation_id, text_value, key)
            assert "prepare_booking" in _tools(read_all_events(client, posted["run_id"]))
            current, _ = _pending(client, conversation_id)
            assert current.quote["ticket_count"] == expected_tickets
            with database.session() as session:
                row = session.get(PendingOperationRecord, uuid.UUID(current.operation_id))
                assert row is not None
                assert row.quote["segment_positions"] == expected_segments

        before_ambiguous_id = _pending(client, conversation_id)[0].operation_id
        for index, text_value in enumerate(("只买中间那段", "只买北京到广州的票")):
            ambiguous = _send(client, conversation_id, text_value, f"seg-bad-{index}")
            assert "prepare_booking" not in _tools(
                read_all_events(client, ambiguous["run_id"])
            )
            assert _pending(client, conversation_id)[0].operation_id == before_ambiguous_id


def test_confirmation_stage_exception_logs_redacted_without_fake_success(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        from run_support import create_conversation

        conversation_id = create_conversation(client, "确认异常")
        _send(client, conversation_id, PLAN_TEXT, "exc-plan")
        prepare = _send(client, conversation_id, "按这个方案买往返车票", "exc-prepare")
        assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
        pending, _ = _pending(client, conversation_id)
        inventory_before = _inventory(database)

        def broken(*_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("sensitive-detail")

        monkeypatch.setattr(ticketing_service, "confirm_booking", broken)
        with capture_railmind_logs() as logs:
            confirm = _send(client, conversation_id, "确认模拟购票", "exc-confirm")
        events = read_all_events(client, confirm["run_id"])
        failed = [
            event
            for event in events
            if event["type"] == "task.failed"
            and event["payload"].get("tool") == "confirm_pending_operation"
        ]
        assert len(failed) == 1
        assert failed[0]["payload"]["error"]["code"] == "CONFIRMATION_FAILED"
        assert _counts(database)["orders"] == 0
        assert _inventory(database) == inventory_before
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "PENDING"
        assert any(
            str(pending.operation_id) in item and "RuntimeError" in item
            for item in logs
        )
        assert all("sensitive-detail" not in item for item in logs)
        assert all("Traceback" not in item for item in logs)


def test_cancel_after_commit_syncs_state_and_duplicate_confirm_dedupes_refs(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        from run_support import create_conversation

        conversation_id = create_conversation(client, "取消竞态")
        _send(client, conversation_id, PLAN_TEXT, "race-plan")
        prepare = _send(client, conversation_id, "按这个方案买往返车票", "race-prepare")
        assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
        pending, _ = _pending(client, conversation_id)
        inventory_before = _inventory(database)

        real = ticketing_service.confirm_booking

        def commit_then_cancel(*args, **kwargs):  # type: ignore[no-untyped-def]
            outcome = real(*args, **kwargs)
            manager = client.app.state.run_manager  # type: ignore[union-attr]
            for state in list(manager._states.values()):
                if not state.done and state.task is not None:
                    state.cancel_event.set()
            return outcome

        monkeypatch.setattr(ticketing_service, "confirm_booking", commit_then_cancel)
        posted = post_message(
            client, conversation_id, "确认模拟购票", client_message_id="race-confirm"
        )
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "CANCELLED", run
        events = read_all_events(client, posted["run_id"])
        assert any(event["type"] == "run.cancelled" for event in events)
        assert "confirm_pending_operation" in _tools(events)

        counts = _counts(database)
        assert counts["orders"] == 1 and counts["tickets"] == 4
        with database.session() as session:
            order_id_row = session.scalar(select(Order.id))
            assert order_id_row is not None
            order_id = str(order_id_row)
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "SUCCEEDED"
        state = _state(client, conversation_id)
        working = parse_working_memory(state["focus"]).pending_operation
        assert working is not None and working.status == "SUCCEEDED"
        assert working.confirmed is True
        order_refs = [ref for ref in state["result_refs"] if ref.get("kind") == "order"]
        assert [ref["id"] for ref in order_refs] == [order_id]
        after_cancel_inventory = _inventory(database)
        assert after_cancel_inventory != inventory_before

        monkeypatch.setattr(ticketing_service, "confirm_booking", real)
        repeat = _send(client, conversation_id, "确认模拟购票", "race-repeat")
        assert "confirm_pending_operation" in _tools(read_all_events(client, repeat["run_id"]))
        repeat_state = _state(client, conversation_id)
        repeat_refs = [
            ref for ref in repeat_state["result_refs"] if ref.get("kind") == "order"
        ]
        assert [ref["id"] for ref in repeat_refs] == [order_id]
        assert _counts(database)["orders"] == 1
        assert _inventory(database) == after_cancel_inventory


def test_confirmation_stage_does_not_execute_when_cancelled_before_start(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, conversation_id = make_quote(env)
        inventory_before = _inventory_all(env.database)
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        semantic = SemanticService(local_predictor=FakeLocalPredictor())
        parsed = asyncio.run(
            semantic.parse(
                "确认模拟购票",
                session_time=NOW.astimezone(SHANGHAI_TZ),
                revision=1,
            )
        )
        assert parsed.applied and not parsed.conflicts
        cancel_event = asyncio.Event()
        cancel_event.set()
        outcome = asyncio.run(
            execute_confirmation_stage(
                database=env.database,
                registry=registry,
                run_id=uuid.uuid4(),
                conversation_id=conversation_id,
                parse_result=parsed,
                binding_focus={
                    "working_memory": {
                        "pending_operation": {
                            "operation_id": str(quote.operation_id)
                        }
                    }
                },
                allow_write_tools=True,
                emit=lambda *_args: None,
                cancel_event=cancel_event,
            )
        )
        assert outcome.cancelled is True
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "PENDING"
        assert table_counts(env.database)["orders"] == 0
        assert table_counts(env.database)["tickets"] == 0
        assert _inventory_all(env.database) == inventory_before
    finally:
        env.close()


def _inventory_all(database) -> dict[tuple[str, str], int | None]:  # type: ignore[no-untyped-def]
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }
