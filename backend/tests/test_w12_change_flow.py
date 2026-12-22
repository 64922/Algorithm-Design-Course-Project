from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from run_support import ControlledModel, create_conversation, read_all_events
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


def _buy_round_trip(client: Any, conversation_id: str) -> dict[str, Any]:
    _send(client, conversation_id, PLAN_TEXT, "ch-plan-1")
    prepare = _send(client, conversation_id, "按这个方案买往返车票", "ch-buy-1")
    assert "prepare_booking" in _tools(read_all_events(client, prepare["run_id"]))
    confirm = _send(client, conversation_id, "确认模拟购票", "ch-buy-2")
    assert "confirm_pending_operation" in _tools(read_all_events(client, confirm["run_id"]))
    orders = client.get("/api/orders").json()["items"]
    assert len(orders) == 1 and orders[0]["ticket_count"] == 4
    return client.get(f"/api/orders/{orders[0]['order_id']}").json()


def _pick_candidate(client: Any, order_id: str, target: dict[str, Any]) -> dict[str, Any]:
    response = client.get(
        f"/api/orders/{order_id}/change-candidates",
        params={"ticket_id": target["ticket_id"]},
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items
    old_departure = datetime.fromisoformat(target["departure_at"])
    later = [
        item
        for item in items
        if datetime.fromisoformat(item["departure_at"]) > old_departure
        and item["candidate_id"] != target["candidate_id"]
    ]
    assert later
    return later[0]


def test_dialogue_change_estimate_prepare_confirm_cancel_repeat_and_write_guard(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        seed_knowledge(database)
        conversation_id = create_conversation(client, "模拟改签对话")
        order_detail = _buy_round_trip(client, conversation_id)
        order_id = order_detail["order_id"]
        order_number = order_detail["order_number"]
        target = next(
            item
            for item in order_detail["tickets"]
            if item["passenger_name"] == "小王" and item["segment_position"] == 2
        )
        candidate = _pick_candidate(client, order_id, target)
        other_ids = {
            item["ticket_id"]
            for item in order_detail["tickets"]
            if item["ticket_id"] != target["ticket_id"]
        }
        before_counts = _counts(database)
        before_inventory = _inventory(database)
        before_statuses = {
            item["ticket_id"]: item["status"] for item in order_detail["tickets"]
        }
        explicit = (
            f"申请改签 订单号 {order_number} 车票 {target['ticket_id']} "
            f"替代 {candidate['candidate_id']} 席别 {candidate['seat_type']}"
        )
        # 只读试算：不建待办、不改票/库存。
        estimate_post = _send(
            client, conversation_id, f"{explicit} 要多少钱", "ch-estimate-1"
        )
        estimate_events = read_all_events(client, estimate_post["run_id"])
        assert "estimate_fee" in _tools(estimate_events)
        assert "prepare_change" not in _tools(estimate_events)
        estimate_system = model.calls[-1][0].content
        assert "estimate_fee" in estimate_system
        assert target["ticket_id"] in estimate_system
        assert "12306-window-endorse@2026-12-20#qa-9" in estimate_system
        assert _counts(database) == before_counts
        assert _inventory(database) == before_inventory
        assert client.get(f"/api/orders/{order_id}").json() == order_detail

        # 准备改签：写 PENDING CHANGE 待办，仍不改票/库存。
        prepare_post = _send(client, conversation_id, explicit, "ch-prepare-1")
        prepare_events = read_all_events(client, prepare_post["run_id"])
        assert "prepare_change" in _tools(prepare_events)
        prepare_system = model.calls[-1][0].content
        assert "prepare_change" in prepare_system and "CHANGE" in prepare_system
        state_pending = _state(client, conversation_id)
        pending = parse_working_memory(state_pending["focus"]).pending_operation
        assert pending is not None
        assert pending.operation_type == "CHANGE"
        assert pending.status == "PENDING" and pending.confirmed is False
        assert pending.targets == [target["ticket_id"]]
        assert pending.quote["quote_type"] == "CHANGE"
        assert pending.quote["order_id"] == order_id
        assert pending.quote["order_number"] == order_number
        assert pending.quote["fee_rule_version"] == "12306-window-endorse@2026-12-20#qa-9"
        assert pending.quote["fee_rule_source"] and "改签" in pending.quote["fee_rule_source"]
        assert pending.quote["impact_summary"]
        assert pending.quote["difference_fen"] is not None
        assert pending.quote["total_amount_fen"] == abs(pending.quote["difference_fen"])
        assert set(pending.quote) == {
            "quote_type", "fee_fen", "total_amount_fen", "difference_fen", "status",
            "plan_id", "revision", "option_id", "ticket_count", "passenger_count",
            "sources", "segment_positions", "impact_summary", "order_id",
            "order_number", "fee_rule_version", "fee_rule_source",
            "change_fee_fen", "difference_refund_fee_fen",
            "difference_fee_rule_version", "difference_fee_rule_source",
        }
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None
            assert row.type == "CHANGE" and row.status == "PENDING"
            assert row.targets == [target["ticket_id"]]
        assert _counts(database)["tickets"] == 4
        assert _counts(database)["order_events"] == 1
        assert _inventory(database) == before_inventory
        assert client.get(f"/api/orders/{order_id}").json() == order_detail

        # 写保护开启时确认被拒绝，不消耗待办。
        guarded = _send(
            client, conversation_id, "确认改签", "ch-guard-1", write_guard=True
        )
        guarded_events = read_all_events(client, guarded["run_id"])
        assert "confirm_pending_operation" not in _tools(guarded_events)
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[-1][0].content
        still = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert still is not None and still.status == "PENDING"

        # 明确文字确认：同一确认处理器执行改签。
        confirm_post = _send(client, conversation_id, "确认改签", "ch-confirm-1")
        confirm_events = read_all_events(client, confirm_post["run_id"])
        assert "confirm_pending_operation" in _tools(confirm_events)
        started = _task_event(confirm_events, "task.started")
        assert started and started[0]["payload"]["display_text"] == "确认模拟改签"
        completed = _task_event(confirm_events, "task.completed")
        assert len(completed) == 1
        confirm_system = model.calls[-1][0].content
        assert "模拟改签成功" in confirm_system
        assert "手续费" in confirm_system and "价差" in confirm_system
        state_done = _state(client, conversation_id)
        done = parse_working_memory(state_done["focus"]).pending_operation
        assert done is not None and done.status == "SUCCEEDED" and done.confirmed is True
        assert done.operation_type == "CHANGE"
        assert any(
            ref.get("kind") == "order" and ref.get("id") == order_id
            for ref in state_done["result_refs"]
        )
        detail = client.get(f"/api/orders/{order_id}").json()
        assert detail["status"] == "ISSUED" and detail["ticket_count"] == 4
        statuses = {item["ticket_id"]: item["status"] for item in detail["tickets"]}
        for ticket_id_value, status in before_statuses.items():
            if ticket_id_value == target["ticket_id"]:
                assert statuses[ticket_id_value] == "CHANGED"
            else:
                assert statuses[ticket_id_value] == status == "ISSUED"
        new_ticket = next(
            item
            for item in detail["tickets"]
            if item["replaces_ticket_id"] == target["ticket_id"]
        )
        assert new_ticket["status"] == "ISSUED"
        assert new_ticket["candidate_id"] == candidate["candidate_id"]
        assert new_ticket["train_number"] == candidate["train_number"]
        assert new_ticket["seat_type"] == candidate["seat_type"]
        assert new_ticket["price_fen"] == candidate["price_fen"]
        assert [event["event_type"] for event in detail["history"]] == [
            "BOOKING_ISSUED",
            "CHANGE_SUCCEEDED",
        ]
        assert set(detail["history"][-1]["ticket_ids"]) == {
            target["ticket_id"], new_ticket["ticket_id"],
        }
        after_inventory = _inventory(database)
        old_key = (target["candidate_id"].replace("-", "").lower(), target["seat_type"])
        new_key = (
            candidate["candidate_id"].replace("-", "").lower(),
            candidate["seat_type"],
        )
        assert after_inventory[old_key] == (before_inventory[old_key] or 0) + 1
        assert after_inventory[new_key] == (before_inventory[new_key] or 0) - 1

        # 重复确认幂等：不生成第二张新票、不重复增减库存或事件。
        repeat_post = _send(client, conversation_id, "确认改签", "ch-confirm-2")
        repeat_events = read_all_events(client, repeat_post["run_id"])
        assert "confirm_pending_operation" in _tools(repeat_events)
        detail_repeat = client.get(f"/api/orders/{order_id}").json()
        assert len(detail_repeat["tickets"]) == len(detail["tickets"])
        assert detail_repeat["history"] == detail["history"]
        assert _inventory(database) == after_inventory

        # 取消待确认：不改票/库存，不重放已提交交易。
        target2 = next(
            item
            for item in detail["tickets"]
            if item["ticket_id"] in other_ids and item["segment_position"] == 2
        )
        candidate2 = _pick_candidate(client, order_id, target2)
        explicit2 = (
            f"申请改签 订单号 {order_number} 车票 {target2['ticket_id']} "
            f"替代 {candidate2['candidate_id']} 席别 {candidate2['seat_type']}"
        )
        statuses_before_cancel = {
            item["ticket_id"]: item["status"] for item in detail_repeat["tickets"]
        }
        inventory_before_cancel = _inventory(database)
        events_before_cancel = _counts(database)["order_events"]
        prep2 = _send(client, conversation_id, explicit2, "ch-prepare-2")
        assert "prepare_change" in _tools(read_all_events(client, prep2["run_id"]))
        _send(client, conversation_id, "确认改签，不过换成周一", "ch-invalid-1")
        pending_after_invalid = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert pending_after_invalid is not None
        assert pending_after_invalid.status == "INVALIDATED"
        statuses_after_invalid = {
            item["ticket_id"]: item["status"]
            for item in client.get(f"/api/orders/{order_id}").json()["tickets"]
        }
        assert statuses_after_invalid == statuses_before_cancel
        assert _inventory(database) == inventory_before_cancel
        assert _counts(database)["order_events"] == events_before_cancel

        # 取消意图走确认处理器取消
        prep3 = _send(client, conversation_id, explicit2, "ch-prepare-3")
        assert "prepare_change" in _tools(read_all_events(client, prep3["run_id"]))
        _send(client, conversation_id, "取消", "ch-cancel-1")
        pending_cancelled = parse_working_memory(
            _state(client, conversation_id)["focus"]
        ).pending_operation
        assert pending_cancelled is not None
        assert pending_cancelled.status == "CANCELLED"
        statuses_after_cancel = {
            item["ticket_id"]: item["status"]
            for item in client.get(f"/api/orders/{order_id}").json()["tickets"]
        }
        assert statuses_after_cancel == statuses_before_cancel
        assert _inventory(database) == inventory_before_cancel
        assert _counts(database)["order_events"] == events_before_cancel
