from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import func, select, text
from test_business_semantics import FakeLocalPredictor

from app.agent.execution_store import list_tool_executions
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.conversation.models import ConversationState
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.core.time import SHANGHAI_TZ
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.railway.seed import seed_simulated_railway
from app.ticketing.models import Order, OrderEvent, PendingOperationRecord, Ticket
from app.trips.seed import seed_passengers

NOW = datetime.now(UTC).replace(microsecond=0)
TODAY = NOW.astimezone(SHANGHAI_TZ).date()
DEPART = TODAY + timedelta(days=3)
RETURN = TODAY + timedelta(days=4)
PLAN_TEXT = (
    f"帮我规划两个人从武汉到上海往返，{DEPART.isoformat()}出发，"
    f"{RETURN.isoformat()}返程，总预算2000元"
)


@contextmanager
def _ticket_app(
    settings: Settings, model: ControlledModel
) -> Iterator[tuple[Database, ToolRegistry, TestClient, list[datetime]]]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_passengers(session)
        seed_simulated_railway(
            session, start_date=TODAY - timedelta(days=1), end_date=TODAY + timedelta(days=8)
        )
    clock_now = [datetime.now(UTC)]

    def clock() -> datetime:
        return clock_now[0]

    registry = create_tool_registry(database, clock=clock, settings=settings)
    semantic = SemanticService(local_predictor=FakeLocalPredictor())
    app = create_app(
        settings,
        database=database,
        chat_model=model,
        semantic_service=semantic,
        tool_registry=registry,
    )
    with TestClient(app) as client:
        yield database, registry, client, clock_now


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _tools(events: list[dict[str, Any]]) -> list[str]:
    return [
        str(event["payload"].get("tool"))
        for event in events
        if event["type"].startswith("task.")
        and isinstance(event.get("payload"), dict)
    ]


def _inventory(database: Database) -> dict[tuple[str, str], int | None]:
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }


def _counts(database: Database) -> dict[str, int]:
    with database.session() as session:
        return {
            name: int(session.scalar(select(func.count()).select_from(model)) or 0)
            for name, model in (
                ("orders", Order),
                ("tickets", Ticket),
                ("order_events", OrderEvent),
                ("pending_operations", PendingOperationRecord),
            )
        }


def _send(
    client: Any, conversation_id: str, text_value: str, key: str, **extra: Any
) -> dict[str, Any]:
    if extra:
        response = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": key,
                "content": text_value,
                "source": "text",
                **extra,
            },
        )
        assert response.status_code == 202, response.text
        posted = dict(response.json())
    else:
        posted = post_message(client, conversation_id, text_value, client_message_id=key)
    run = wait_for_run(client, posted["run_id"])
    assert run["status"] == "COMPLETED", run
    return posted


def test_dialogue_two_turn_booking_confirm_query_idempotent_cancel_and_invalidation(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        conversation_id = create_conversation(client, "模拟购票两轮确认")
        plan_post = _send(client, conversation_id, PLAN_TEXT, "plan-1")
        assert "plan_trip" in _tools(read_all_events(client, plan_post["run_id"]))
        plan_state = _state(client, conversation_id)
        assert plan_state["focus"]["active_plan"]["revision"] == 1
        before_inventory = _inventory(database)
        before_counts = _counts(database)

        prepare_post = _send(
            client, conversation_id, "按这个方案买往返车票", "book-prepare-1"
        )
        prepare_events = read_all_events(client, prepare_post["run_id"])
        assert "prepare_booking" in _tools(prepare_events)
        system_after_prepare = model.calls[-1][0].content
        assert "prepare_booking" in system_after_prepare
        assert "local_inventory_deductions" in system_after_prepare
        state1 = _state(client, conversation_id)
        working1 = parse_working_memory(state1["focus"])
        assert working1.pending_operation is not None
        pending1 = working1.pending_operation
        assert pending1.status == "PENDING" and pending1.confirmed is False
        assert pending1.expected_revision == 1
        assert len(pending1.targets) == 2
        assert pending1.quote["ticket_count"] == 4
        assert pending1.quote["plan_id"] == state1["focus"]["active_plan"]["trip_id"]
        with database.session() as session:
            row1 = session.get(PendingOperationRecord, uuid.UUID(pending1.operation_id))
            assert row1 is not None and row1.status == "PENDING"
            assert row1.conversation_id == uuid.UUID(conversation_id)
            assert row1.expected_revision == 1
        assert _counts(database) == {
            **before_counts,
            "pending_operations": before_counts["pending_operations"] + 1,
        }
        assert _inventory(database) == before_inventory

        confirm_post = _send(client, conversation_id, "确认模拟购票", "book-confirm-1")
        confirm_events = read_all_events(client, confirm_post["run_id"])
        assert "confirm_pending_operation" in _tools(confirm_events)
        assert any(
            event["type"] == "task.completed"
            and event["payload"].get("tool") == "confirm_pending_operation"
            for event in confirm_events
        )
        confirm_system = model.calls[-1][0].content
        assert "confirm_pending_operation" in confirm_system
        assert "RM-" in confirm_system and "模拟购票成功" in confirm_system
        state2 = _state(client, conversation_id)
        working2 = parse_working_memory(state2["focus"])
        assert working2.pending_operation is not None
        assert working2.pending_operation.status == "SUCCEEDED"
        assert working2.pending_operation.confirmed is True
        assert working2.pending_operation.operation_id == pending1.operation_id
        order_refs = [
            ref for ref in state2["result_refs"] if ref.get("kind") == "order"
        ]
        assert order_refs and order_refs[-1]["id"]
        with database.session() as session:
            order_rows = list(session.scalars(select(Order)))
            ticket_rows = list(session.scalars(select(Ticket)))
            event_rows = list(session.scalars(select(OrderEvent)))
            pending_row = session.get(PendingOperationRecord, uuid.UUID(pending1.operation_id))
            assert len(order_rows) == 1 and len(ticket_rows) == 4 and len(event_rows) == 1
            assert pending_row is not None and pending_row.status == "SUCCEEDED"
            assert pending_row.result["status"] == "SUCCEEDED"
            assert pending_row.result["order_id"] == str(order_rows[0].id)
            order_id = order_rows[0].id
            order_number = order_rows[0].order_number
        after_confirm_inventory = _inventory(database)
        deductions = sum(
            1 for key in before_inventory if before_inventory[key] != after_confirm_inventory[key]
        )
        assert deductions == 2
        assert any(
            value is not None and after_confirm_inventory[key] == value - 2
            for key, value in before_inventory.items()
            if value is not None
        )

        # 重复确认幂等：同订单/票，不新增记录、不重复扣库存。
        repeat_post = _send(client, conversation_id, "确认模拟购票", "book-confirm-2")
        repeat_events = read_all_events(client, repeat_post["run_id"])
        assert "confirm_pending_operation" in _tools(repeat_events)
        assert _counts(database) == {
            "orders": 1,
            "tickets": 4,
            "order_events": 1,
            "pending_operations": 1,
        }
        assert _inventory(database) == after_confirm_inventory
        repeat_state = _state(client, conversation_id)
        assert parse_working_memory(repeat_state["focus"]).pending_operation.status == "SUCCEEDED"
        assert "already_succeeded" in model.calls[-1][0].content
        detail_api = client.get(f"/api/orders/{order_id}")
        assert detail_api.status_code == 200 and detail_api.json()["order_number"] == order_number

        # 查询订单：列表与按订单号详情进入回答上下文。
        list_post = _send(client, conversation_id, "查看我的订单", "book-query-1")
        assert "list_orders" in _tools(read_all_events(client, list_post["run_id"]))
        assert order_number in model.calls[-1][0].content
        detail_post = _send(
            client, conversation_id, f"查看订单号 {order_number} 详情", "book-query-2"
        )
        assert "get_order_details" in _tools(read_all_events(client, detail_post["run_id"]))
        detail_system = model.calls[-1][0].content
        assert order_number in detail_system and "BOOKING_ISSUED" in detail_system
        status_post = _send(client, conversation_id, "查看已退票的订单", "book-query-3")
        assert "list_orders" in _tools(read_all_events(client, status_post["run_id"]))
        assert "NO_RESULT" in model.calls[-1][0].content

        # 取消待办：不扣库存、不生成订单。
        prepare2 = _send(client, conversation_id, "按这个方案买往返车票", "book-prepare-2")
        assert "prepare_booking" in _tools(read_all_events(client, prepare2["run_id"]))
        pending2 = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending2 is not None and pending2.operation_id != pending1.operation_id
        pending2_id = pending2.operation_id
        cancel_post = _send(client, conversation_id, "取消当前待办", "book-cancel-1")
        cancel_tools = _tools(read_all_events(client, cancel_post["run_id"]))
        assert "confirm_pending_operation" not in cancel_tools
        cancel_state = _state(client, conversation_id)
        cancelled = parse_working_memory(cancel_state["focus"]).pending_operation
        assert cancelled.operation_id == pending2_id
        assert cancelled.status == "CANCELLED" and cancelled.confirmed is False
        with database.session() as session:
            pending2 = session.get(PendingOperationRecord, uuid.UUID(pending2_id))
            assert pending2 is not None and pending2.status == "CANCELLED"
        assert _inventory(database) == after_confirm_inventory
        assert _counts(database)["orders"] == 1

        # 暂停（等等）同样置 CANCELLED，不扣库存。
        prepare_pause = _send(client, conversation_id, "按这个方案买往返车票", "book-prepare-pause")
        assert "prepare_booking" in _tools(read_all_events(client, prepare_pause["run_id"]))
        pause_pending = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert pause_pending is not None and pause_pending.status == "PENDING"
        _send(client, conversation_id, "等等", "book-pause-1")
        paused = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert paused is not None and paused.status == "CANCELLED"
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pause_pending.operation_id))
            assert row is not None and row.status == "CANCELLED"
        assert _inventory(database) == after_confirm_inventory
        assert _counts(database)["orders"] == 1

        # 关键知识/询价文本不授权确认。
        prepare3 = _send(client, conversation_id, "按这个方案买往返车票", "book-prepare-3")
        assert "prepare_booking" in _tools(read_all_events(client, prepare3["run_id"]))
        inquire = _send(client, conversation_id, "高铁上能带充电宝吗", "book-inquire-1")
        assert "confirm_pending_operation" not in _tools(read_all_events(client, inquire["run_id"]))
        with database.session() as session:
            pending_rows = list(
                session.scalars(
                    select(PendingOperationRecord).where(
                        PendingOperationRecord.status == "PENDING"
                    )
                )
            )
            assert len(pending_rows) == 1
            pending3_id = pending_rows[0].id
        assert _counts(database)["orders"] == 1
        assert _inventory(database) == after_confirm_inventory

        # 确认轮带修改：原 PENDING 置 INVALIDATED，不执行原待办。
        modified = _send(client, conversation_id, "确认，不过换成周一", "book-modify-confirm")
        modified_events = read_all_events(client, modified["run_id"])
        assert "confirm_pending_operation" not in _tools(modified_events)
        with database.session() as session:
            pending3 = session.get(PendingOperationRecord, pending3_id)
            assert pending3 is not None and pending3.status == "INVALIDATED"
            assert pending3.result["reason_code"] in {"CONFIRMATION_MODIFIED", "PLAN_CHANGED"}
        assert _counts(database)["orders"] == 1
        assert _inventory(database) == after_confirm_inventory
        working3 = parse_working_memory(_state(client, conversation_id)["focus"])
        assert working3.pending_operation is not None
        assert working3.pending_operation.status == "INVALIDATED"


def test_dialogue_write_guard_and_old_branch_confirm_replay_are_blocked(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"], ["已查看"], ["已处理"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        conversation_id = create_conversation(client, "确认写保护")
        _send(client, conversation_id, PLAN_TEXT, "guard-plan")
        prepare = _send(client, conversation_id, "按这个方案买往返车票", "guard-prepare")
        assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
        pending = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending is not None
        pending_id = pending.operation_id
        before_inventory = _inventory(database)
        before_counts = _counts(database)

        guarded = _send(
            client, conversation_id, "确认模拟购票", "guard-confirm", write_guard=True
        )
        guarded_events = read_all_events(client, guarded["run_id"])
        assert "confirm_pending_operation" not in _tools(guarded_events)
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        assert list_tool_executions(database, uuid.UUID(guarded["run_id"])) == []
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending_id))
            assert row is not None and row.status == "PENDING"
        assert _counts(database) == before_counts
        assert _inventory(database) == before_inventory

        harmless = _send(client, conversation_id, "看看当前方案", "guard-harmless")
        edit = client.post(
            f"/api/conversations/{conversation_id}/messages/{harmless['message_id']}/versions",
            json={
                "client_message_id": "guard-edit-confirm",
                "action": "EDIT",
                "content": "确认模拟购票",
                "source": "text",
            },
        )
        assert edit.status_code == 202, edit.text
        edited_run = wait_for_run(client, edit.json()["run_id"])
        assert edited_run["status"] == "COMPLETED"
        edited_events = read_all_events(client, edit.json()["run_id"])
        assert "confirm_pending_operation" not in _tools(edited_events)
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        assert list_tool_executions(database, uuid.UUID(edit.json()["run_id"])) == []
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending_id))
            assert row is not None and row.status == "PENDING"
        assert _counts(database) == before_counts
        assert _inventory(database) == before_inventory

        # 旧分支被拒绝不消耗待办；正常轮仍可确认一次。
        confirmed = _send(client, conversation_id, "确认模拟购票", "guard-confirm-ok")
        assert "confirm_pending_operation" in _tools(read_all_events(client, confirmed["run_id"]))
        assert _counts(database)["orders"] == 1
        assert _counts(database)["tickets"] == 4
        assert _inventory(database) != before_inventory
        state = _state(client, conversation_id)
        assert parse_working_memory(state["focus"]).pending_operation.status == "SUCCEEDED"
        assert state["focus"]["active_plan"]["revision"] == 1
        with database.session() as session:
            conv_state = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == uuid.UUID(conversation_id)
                )
            )
            assert conv_state is not None
            focus = dict(conv_state.focus or {})
            assert "last_canvas" in focus and "planning_result_sets" in focus


def test_dialogue_subset_ambiguous_selection_and_expired_confirm(settings: Settings) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, clock_now):
        conversation_id = create_conversation(client, "子集与过期确认")
        plan_post = _send(client, conversation_id, PLAN_TEXT, "sub-plan")
        assert "plan_trip" in _tools(read_all_events(client, plan_post["run_id"]))
        ambiguous = _send(client, conversation_id, "买一个人的票", "sub-ambiguous")
        assert "prepare_booking" not in _tools(read_all_events(client, ambiguous["run_id"]))
        assert _counts(database)["pending_operations"] == 0

        subset = _send(client, conversation_id, "只给小王买票", "sub-xiaowang")
        assert "prepare_booking" in _tools(read_all_events(client, subset["run_id"]))
        state = _state(client, conversation_id)
        pending = parse_working_memory(state["focus"]).pending_operation
        assert pending is not None and pending.status == "PENDING"
        assert len(pending.targets) == 1
        assert pending.quote["passenger_count"] == 1
        assert pending.quote["ticket_count"] == 2
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None
            quote_tickets = row.quote["tickets"]
            assert len(quote_tickets) == 2
            assert {item["passenger_name"] for item in quote_tickets} == {"小王"}
            before_inventory = {
                (str(r[0]).replace("-", "").lower(), str(r[1])): r[2]
                for r in session.execute(
                    text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
                ).all()
            }
        requote = _send(client, conversation_id, "只给小王买票", "sub-xiaowang-2")
        assert "prepare_booking" in _tools(read_all_events(client, requote["run_id"]))
        refreshed = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert refreshed is not None and refreshed.operation_id != pending.operation_id
        with database.session() as session:
            old_row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            new_row = session.get(PendingOperationRecord, uuid.UUID(refreshed.operation_id))
            assert old_row is not None and old_row.status == "INVALIDATED"
            assert new_row is not None and new_row.status == "PENDING"
        pending = refreshed
        clock_now[0] += timedelta(minutes=11)
        expired_post = _send(client, conversation_id, "确认模拟购票", "sub-expired")
        expired_events = read_all_events(client, expired_post["run_id"])
        assert "confirm_pending_operation" in _tools(expired_events)
        failed = [
            event
            for event in expired_events
            if event["type"] == "task.failed"
            and event["payload"].get("tool") == "confirm_pending_operation"
        ]
        assert len(failed) == 1
        assert failed[0]["payload"]["error"]["code"] == "QUOTE_EXPIRED"
        assert _counts(database)["orders"] == 0
        assert _counts(database)["tickets"] == 0
        expired_state = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert expired_state is not None and expired_state.status == "EXPIRED"
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "EXPIRED"
            after_inventory = {
                (str(r[0]).replace("-", "").lower(), str(r[1])): r[2]
                for r in session.execute(
                    text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
                ).all()
            }
        assert after_inventory == before_inventory
