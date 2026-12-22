from __future__ import annotations

import uuid
from typing import Any

from run_support import ControlledModel, create_conversation, read_all_events
from sqlalchemy import select
from test_w10_ticketing_flow import (
    PLAN_TEXT,
    _counts,
    _inventory,
    _send,
    _state,
    _ticket_app,
    _tools,
)
from w11_refund_support import seed_knowledge

from app.agent.models import ToolExecution
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.ticketing.models import PendingOperationRecord


def _task_event(events: list[dict[str, Any]], event_type: str) -> list[dict[str, Any]]:
    return [
        event
        for event in events
        if event["type"] == event_type
        and event["payload"].get("tool") == "confirm_pending_operation"
    ]


def _buy_round_trip(client: Any, conversation_id: str, inventory: dict) -> dict[str, Any]:
    del inventory
    _send(client, conversation_id, PLAN_TEXT, "refund-plan-1")
    prepare = _send(client, conversation_id, "按这个方案买往返车票", "refund-buy-1")
    assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
    confirm = _send(client, conversation_id, "确认模拟购票", "refund-buy-2")
    assert "confirm_pending_operation" in _tools(read_all_events(client, confirm["run_id"]))
    orders = client.get("/api/orders").json()["items"]
    assert len(orders) == 1 and orders[0]["ticket_count"] == 4
    return client.get(f"/api/orders/{orders[0]['order_id']}").json()


def test_dialogue_refund_estimate_prepare_confirm_cancel_repeat_and_write_guard(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        seed_knowledge(database)
        conversation_id = create_conversation(client, "模拟退票对话")
        _send(client, conversation_id, PLAN_TEXT, "rf-plan")
        state0 = _state(client, conversation_id)
        plan_id = state0["focus"]["active_plan"]["trip_id"]
        prepare = _send(client, conversation_id, "按这个方案买往返车票", "rf-buy-1")
        assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
        booking_pending_before = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert booking_pending_before is not None
        assert booking_pending_before.operation_type == "BOOKING"
        booking_quote_keys = set(booking_pending_before.quote)
        assert {
            "plan_id", "revision", "option_id", "segment_positions",
            "impact_summary", "sources", "order_id", "fee_rule_version",
        } <= booking_quote_keys
        confirm = _send(client, conversation_id, "确认模拟购票", "rf-buy-2")
        confirm_events = read_all_events(client, confirm["run_id"])
        assert "confirm_pending_operation" in _tools(confirm_events)
        booking_pending_after = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert booking_pending_after is not None
        assert booking_pending_after.status == "SUCCEEDED"
        assert set(booking_pending_after.quote) == booking_quote_keys
        booking_completed = _task_event(confirm_events, "task.completed")
        assert booking_completed
        assert booking_completed[0]["payload"]["display_text"] == "确认模拟购票"
        booking_trace = client.get(
            f"/api/lab/conversations/{conversation_id}/trace",
            params={"run_id": confirm["run_id"]},
        ).json()
        booking_trace_task = next(
            item
            for item in booking_trace["run"]["tasks"]
            if item["tool"] == "confirm_pending_operation"
        )
        assert booking_trace_task["display_text"] == "确认模拟购票"
        # 旧数据未持久化 display_text 时回退到历史购票确认文案。
        with database.session() as session:
            execution = session.scalar(
                select(ToolExecution).where(
                    ToolExecution.run_id == uuid.UUID(confirm["run_id"]),
                    ToolExecution.tool_name == "confirm_pending_operation",
                )
            )
            assert execution is not None
            legacy_summary = dict(execution.redacted_summary or {})
            legacy_summary.pop("display_text", None)
            execution.redacted_summary = legacy_summary
        legacy_trace = client.get(
            f"/api/lab/conversations/{conversation_id}/trace",
            params={"run_id": confirm["run_id"]},
        ).json()
        assert next(
            item
            for item in legacy_trace["run"]["tasks"]
            if item["tool"] == "confirm_pending_operation"
        )["display_text"] == "确认模拟购票"
        orders = client.get("/api/orders").json()["items"]
        assert len(orders) == 1 and orders[0]["ticket_count"] == 4
        order_id = orders[0]["order_id"]
        order_detail = client.get(f"/api/orders/{order_id}").json()
        xiaowang_return = next(
            item
            for item in order_detail["tickets"]
            if item["passenger_name"] == "小王" and item["segment_position"] == 2
        )
        before_counts = _counts(database)
        before_inventory = _inventory(database)
        before_statuses = {
            item["ticket_id"]: item["status"] for item in order_detail["tickets"]
        }

        # 只询价：estimate_fee 只读，不建待办、不改票/库存。
        estimate_post = _send(
            client, conversation_id, "只退小王的返程要多少钱", "rf-estimate-1"
        )
        estimate_events = read_all_events(client, estimate_post["run_id"])
        assert "estimate_fee" in _tools(estimate_events)
        assert "prepare_refund" not in _tools(estimate_events)
        estimate_system = model.calls[-1][0].content
        assert "estimate_fee" in estimate_system
        assert xiaowang_return["ticket_id"] in estimate_system
        assert "2026-12-20" in estimate_system
        state_after_estimate = _state(client, conversation_id)
        working_est = parse_working_memory(state_after_estimate["focus"]).pending_operation
        assert working_est is not None and working_est.operation_type == "BOOKING"
        assert working_est.status == "SUCCEEDED"
        assert _counts(database) == before_counts
        assert _inventory(database) == before_inventory
        assert client.get(f"/api/orders/{order_id}").json()["status"] == "ISSUED"

        # 准备退票：写 PENDING REFUND 待办，仍不改票/库存。
        prepare_refund_post = _send(
            client, conversation_id, "退小王的返程票", "rf-prepare-1"
        )
        prepare_events = read_all_events(client, prepare_refund_post["run_id"])
        assert "prepare_refund" in _tools(prepare_events)
        prepare_system = model.calls[-1][0].content
        assert "prepare_refund" in prepare_system
        assert "REFUND" in prepare_system
        state_pending = _state(client, conversation_id)
        pending = parse_working_memory(state_pending["focus"]).pending_operation
        assert pending is not None
        assert pending.operation_type == "REFUND"
        assert pending.status == "PENDING" and pending.confirmed is False
        assert pending.targets == [xiaowang_return["ticket_id"]]
        assert pending.quote["quote_type"] == "REFUND"
        assert pending.quote["order_id"] == order_id
        assert pending.quote["ticket_count"] == 1
        assert pending.quote["fee_rule_version"] == "12306-window-refund@2026-12-20#qa-5"
        assert pending.quote["impact_summary"]
        refund_quote_keys = set(pending.quote)
        assert {
            "order_id", "order_number", "fee_rule_version", "fee_rule_source",
            "segment_positions", "impact_summary", "sources", "plan_id",
            "revision", "option_id",
        } <= refund_quote_keys
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None
            assert row.type == "REFUND" and row.status == "PENDING"
            assert row.targets == [xiaowang_return["ticket_id"]]
        assert _counts(database)["orders"] == 1
        assert _counts(database)["tickets"] == 4
        assert _counts(database)["order_events"] == 1
        assert _inventory(database) == before_inventory

        # 写保护开启时确认被拒绝，不消耗待办。
        guarded = _send(
            client, conversation_id, "确认退票", "rf-guard-1", write_guard=True
        )
        guarded_events = read_all_events(client, guarded["run_id"])
        assert "confirm_pending_operation" not in _tools(guarded_events)
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        still = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert still is not None and still.status == "PENDING"
        assert _counts(database)["order_events"] == 1

        # 明确文字确认：确认处理器执行退票，返回 SSE 与状态同步。
        confirm_post = _send(client, conversation_id, "确认退票", "rf-confirm-1")
        confirm_events = read_all_events(client, confirm_post["run_id"])
        assert "confirm_pending_operation" in _tools(confirm_events)
        started = _task_event(confirm_events, "task.started")
        assert started and started[0]["payload"]["display_text"] == "确认模拟退票"
        completed = _task_event(confirm_events, "task.completed")
        assert len(completed) == 1
        confirm_system = model.calls[-1][0].content
        assert "模拟退票成功" in confirm_system
        assert "手续费" in confirm_system and "应退" in confirm_system
        state_done = _state(client, conversation_id)
        done = parse_working_memory(state_done["focus"]).pending_operation
        assert done is not None and done.status == "SUCCEEDED" and done.confirmed is True
        assert done.operation_type == "REFUND"
        assert set(done.quote) == refund_quote_keys
        assert done.quote["order_id"] == pending.quote["order_id"]
        assert done.quote["order_number"] == pending.quote["order_number"]
        assert done.quote["fee_rule_version"] == pending.quote["fee_rule_version"]
        assert done.quote["fee_rule_source"] == pending.quote["fee_rule_source"]
        assert done.quote["segment_positions"] == pending.quote["segment_positions"]
        assert done.quote["impact_summary"] == pending.quote["impact_summary"]
        assert done.quote["sources"] == pending.quote["sources"]
        refund_trace = client.get(
            f"/api/lab/conversations/{conversation_id}/trace",
            params={"run_id": confirm_post["run_id"]},
        ).json()
        refund_trace_task = next(
            item
            for item in refund_trace["run"]["tasks"]
            if item["tool"] == "confirm_pending_operation"
        )
        assert refund_trace_task["display_text"] == "确认模拟退票"
        assert refund_trace_task["display_text"] == completed[0]["payload"]["display_text"]
        assert any(
            ref.get("kind") == "order" and ref.get("id") == order_id
            for ref in state_done["result_refs"]
        )
        detail = client.get(f"/api/orders/{order_id}").json()
        assert detail["status"] == "PARTIALLY_REFUNDED"
        statuses = {item["ticket_id"]: item["status"] for item in detail["tickets"]}
        for ticket_id_value, status in before_statuses.items():
            if ticket_id_value == xiaowang_return["ticket_id"]:
                assert statuses[ticket_id_value] == "REFUNDED"
            else:
                assert statuses[ticket_id_value] == status == "ISSUED"
        assert [event["event_type"] for event in detail["history"]] == [
            "BOOKING_ISSUED",
            "REFUND_SUCCEEDED",
        ]
        refund_event = detail["history"][-1]
        assert refund_event["ticket_ids"] == [xiaowang_return["ticket_id"]]
        assert refund_event["operation_id"] == done.operation_id
        assert refund_event["amount_fen"] == done.quote["total_amount_fen"]
        after_refund_inventory = _inventory(database)
        changed = {
            key
            for key in before_inventory
            if before_inventory[key] != after_refund_inventory[key]
        }
        assert len(changed) == 1
        assert after_refund_inventory[next(iter(changed))] == (
            before_inventory[next(iter(changed))] or 0
        ) + 1

        # 重复确认同一操作幂等：不重复退票/返库存/写事件。
        repeat_post = _send(client, conversation_id, "确认退票", "rf-confirm-2")
        repeat_events = read_all_events(client, repeat_post["run_id"])
        assert "confirm_pending_operation" in _tools(repeat_events)
        assert "already_succeeded" in model.calls[-1][0].content
        repeat_detail = client.get(f"/api/orders/{order_id}").json()
        assert repeat_detail["status"] == "PARTIALLY_REFUNDED"
        assert len(repeat_detail["history"]) == 2
        assert _inventory(database) == after_refund_inventory

        # 准备退另一张票 → 取消：只置 CANCELLED，不改票/库存。
        prepare2 = _send(client, conversation_id, "退本人的去程票", "rf-prepare-2")
        assert "prepare_refund" in _tools(read_all_events(client, prepare2["run_id"]))
        pending2 = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending2 is not None and pending2.status == "PENDING"
        cancel_post = _send(client, conversation_id, "取消当前待办", "rf-cancel-1")
        cancel_events = read_all_events(client, cancel_post["run_id"])
        assert "confirm_pending_operation" not in _tools(cancel_events)
        cancelled = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert cancelled is not None
        assert cancelled.operation_id == pending2.operation_id
        assert cancelled.status == "CANCELLED"
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending2.operation_id))
            assert row is not None and row.status == "CANCELLED"
            assert row.result["message"].count("退票") >= 1
        assert client.get(f"/api/orders/{order_id}").json()["status"] == "PARTIALLY_REFUNDED"
        assert _inventory(database) == after_refund_inventory

        # 准备退另一张票 → 带修改确认：原退票待办 INVALIDATED，不执行。
        prepare3 = _send(client, conversation_id, "退本人的去程票", "rf-prepare-3")
        assert "prepare_refund" in _tools(read_all_events(client, prepare3["run_id"]))
        pending3 = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending3 is not None and pending3.status == "PENDING"
        modified = _send(client, conversation_id, "确认退票，不过换成周一", "rf-modified")
        modified_events = read_all_events(client, modified["run_id"])
        assert "confirm_pending_operation" not in _tools(modified_events)
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending3.operation_id))
            assert row is not None and row.status == "INVALIDATED"
            assert row.result["reason_code"] == "CONFIRMATION_MODIFIED"
        invalidated_state = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert invalidated_state is not None
        assert invalidated_state.status == "INVALIDATED"
        assert client.get(f"/api/orders/{order_id}").json()["status"] == "PARTIALLY_REFUNDED"
        assert _inventory(database) == after_refund_inventory

        # 修改原计划不影响退票待办；删除原计划也不抹去退款历史。
        prepare4 = _send(client, conversation_id, "退本人的去程票", "rf-prepare-4")
        assert "prepare_refund" in _tools(read_all_events(client, prepare4["run_id"]))
        pending4 = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending4 is not None and pending4.status == "PENDING"
        renamed = client.patch(
            f"/api/trips/{plan_id}",
            json={"expected_revision": 1, "title": "退票前改名的计划"},
        )
        assert renamed.status_code == 200, renamed.text
        still_pending = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert still_pending is not None
        assert still_pending.operation_id == pending4.operation_id
        assert still_pending.status == "PENDING"
        confirm4 = _send(client, conversation_id, "确认模拟退票", "rf-confirm-4")
        confirm4_events = read_all_events(client, confirm4["run_id"])
        assert "confirm_pending_operation" in _tools(confirm4_events)
        detail4 = client.get(f"/api/orders/{order_id}").json()
        assert detail4["status"] == "PARTIALLY_REFUNDED"
        assert [event["event_type"] for event in detail4["history"]] == [
            "BOOKING_ISSUED",
            "REFUND_SUCCEEDED",
            "REFUND_SUCCEEDED",
        ]
        plan_revision = renamed.json()["revision"]
        deleted = client.delete(
            f"/api/trips/{plan_id}", params={"expected_revision": plan_revision}
        )
        assert deleted.status_code == 204, deleted.text
        after_delete = client.get(f"/api/orders/{order_id}").json()
        assert after_delete["trip_id"] is None
        assert after_delete["status"] == "PARTIALLY_REFUNDED"
        assert [event["event_type"] for event in after_delete["history"]] == [
            "BOOKING_ISSUED",
            "REFUND_SUCCEEDED",
            "REFUND_SUCCEEDED",
        ]
        with database.session() as session:
            rows = list(
                session.scalars(
                    select(PendingOperationRecord).where(
                        PendingOperationRecord.order_id == uuid.UUID(order_id)
                    )
                )
            )
            assert len([row for row in rows if row.type == "REFUND"]) == 4
    assert _task_event([], "task.started") == []
