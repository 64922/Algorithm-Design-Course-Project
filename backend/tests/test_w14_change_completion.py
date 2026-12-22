from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from run_support import ControlledModel
from w10_ticketing_support import NOW, create_conversation, table_counts
from w12_change_support import build_change_env, order_ticket, pick_replacement

from app.agent.tool_registry import create_tool_registry
from app.core.config import Settings
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.errors import TicketValidationError
from app.ticketing.refund_schemas import EstimateFeeInput, PrepareRefundInput
from app.ticketing.service import (
    confirm_change,
    confirm_refund,
    estimate_fee,
    get_order_details,
    prepare_change,
    prepare_refund,
)


def _order_client(database: Database, settings: Settings, clock: list[datetime]) -> Any:
    registry = create_tool_registry(
        database, clock=lambda: clock[0], settings=settings
    )
    return create_app(
        settings,
        database=database,
        chat_model=ControlledModel(answers=[["订单查询完成"]]),
        semantic_service=SemanticService(local_predictor=None),
        tool_registry=registry,
    )


def test_change_then_refund_then_completion_and_footprint_intervals(
    settings: Settings,
) -> None:
    env = build_change_env(settings, mode="round_trip", passenger_count=2)
    try:
        order_id = env.order.order_id
        order_number = env.order.order_number
        initial_tickets = {
            item.ticket_id: item.model_dump(mode="json")
            for item in env.order.tickets
        }
        assert len(initial_tickets) == 4

        change_target = order_ticket(
            env.order, passenger_name="小王", segment_position=2
        )
        candidate_id, seat_type, _, _ = pick_replacement(
            env.database, change_target
        )
        change_conversation = create_conversation(env.database)
        with env.database.session() as session:
            change_quote = prepare_change(
                session,
                PrepareChangeInput(
                    order_id=order_id,
                    ticket_ids=[change_target],
                    replacements=[
                        TicketReplacement(
                            ticket_id=change_target,
                            candidate_id=candidate_id,
                            seat_type=seat_type,
                        )
                    ],
                ),
                conversation_id=change_conversation,
                now=NOW,
            )
        changed = confirm_change(
            env.database, change_quote.operation_id, now=NOW + timedelta(seconds=30)
        )
        assert changed.succeeded and changed.order is not None
        after_change = changed.order
        old_ticket = next(
            item for item in after_change.tickets if item.ticket_id == change_target
        )
        assert old_ticket.status == "CHANGED"
        replacement = next(
            item
            for item in after_change.tickets
            if item.replaces_ticket_id == change_target
        )
        assert replacement.status == "ISSUED"
        assert replacement.passenger_name == "小王"
        assert replacement.segment_position == 2
        unchanged_after_change = {
            item.ticket_id: item
            for item in after_change.tickets
            if item.ticket_id
            not in {change_target, replacement.ticket_id}
        }
        assert len(unchanged_after_change) == 3
        for ticket_id, before in initial_tickets.items():
            if ticket_id == change_target:
                continue
            current = next(
                item for item in after_change.tickets if item.ticket_id == ticket_id
            )
            assert current.status == "ISSUED"
            assert current.model_dump(mode="json") == before
        assert len(after_change.history) == 2
        assert [event.event_type for event in after_change.history] == [
            "BOOKING_ISSUED",
            "CHANGE_SUCCEEDED",
        ]
        old_rejected_conversation = create_conversation(env.database)
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as rejected:
                prepare_refund(
                    session,
                    PrepareRefundInput(
                        order_id=order_id, ticket_ids=[change_target]
                    ),
                    conversation_id=old_rejected_conversation,
                    now=NOW + timedelta(minutes=1),
                )
            assert rejected.value.code == "TICKET_NOT_REFUNDABLE"
        with env.database.session() as session:
            changed_estimate = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=order_id,
                    ticket_ids=[replacement.ticket_id],
                    action="REFUND",
                ),
                now=NOW + timedelta(minutes=1),
            )
        assert changed_estimate.total_fee_fen is None
        assert changed_estimate.items[0].reason_code == "CONDITIONS_INCOMPLETE"

        refund_target = order_ticket(
            env.order, passenger_name="小王", segment_position=1
        )
        refund_conversation = create_conversation(env.database)
        with env.database.session() as session:
            refund_quote = prepare_refund(
                session,
                PrepareRefundInput(
                    order_id=order_id, ticket_ids=[refund_target]
                ),
                conversation_id=refund_conversation,
                now=NOW + timedelta(minutes=1),
            )
        refunded = confirm_refund(
            env.database,
            refund_quote.operation_id,
            now=NOW + timedelta(minutes=1, seconds=30),
        )
        assert refunded.succeeded and refunded.order is not None
        after_refund = refunded.order
        assert after_refund.status == "PARTIALLY_REFUNDED"
        statuses = {item.ticket_id: item.status for item in after_refund.tickets}
        assert statuses[change_target] == "CHANGED"
        assert statuses[replacement.ticket_id] == "ISSUED"
        assert statuses[refund_target] == "REFUNDED"
        for ticket_id in unchanged_after_change:
            if ticket_id == refund_target:
                continue
            assert statuses[ticket_id] == "ISSUED"
        assert [
            event.event_type for event in after_refund.history
        ] == ["BOOKING_ISSUED", "CHANGE_SUCCEEDED", "REFUND_SUCCEEDED"]
        snapshot_before_completion = after_refund.model_dump(mode="json")
        counts_before = table_counts(env.database)

        active = [
            item
            for item in after_refund.tickets
            if item.status == "ISSUED"
        ]
        assert len(active) == 3
        active_ids = {str(item.ticket_id) for item in active}
        latest_arrival = max(
            item.arrival_at.astimezone(UTC) for item in active
        )
        clock = [latest_arrival - timedelta(microseconds=1)]
        with TestClient(_order_client(env.database, settings, clock)) as client:
            before = client.get(f"/api/orders/{order_id}")
            assert before.status_code == 200, before.text
            before_body = before.json()
            assert before_body["status"] == "PARTIALLY_REFUNDED"
            before_active = {
                item["ticket_id"]: item["status"]
                for item in before_body["tickets"]
                if item["ticket_id"] in active_ids
            }
            assert "ISSUED" in before_active.values()
            assert client.get(
                "/api/orders", params={"status": "COMPLETED"}
            ).json()["items"] == []

            clock[0] = latest_arrival
            completed = client.get(f"/api/orders/{order_id}")
            assert completed.status_code == 200, completed.text
            completed_body = completed.json()
            assert completed_body["status"] == "COMPLETED"
            completed_statuses = {
                item["ticket_id"]: item["status"]
                for item in completed_body["tickets"]
            }
            assert completed_statuses[str(change_target)] == "CHANGED"
            assert completed_statuses[str(refund_target)] == "REFUNDED"
            assert completed_statuses[str(replacement.ticket_id)] == "COMPLETED"
            for item in active:
                assert completed_statuses[str(item.ticket_id)] == "COMPLETED"
            listed = client.get(
                "/api/orders", params={"status": "COMPLETED"}
            ).json()["items"]
            assert [item["order_id"] for item in listed] == [str(order_id)]
            assert listed[0]["order_number"] == order_number
            assert len(completed_body["history"]) == 3

            # 足迹只纳入已完成的有效票区间，改签旧票与已退票不参与。
            completed_tickets = [
                item
                for item in completed_body["tickets"]
                if item["status"] == "COMPLETED"
            ]
            assert len(completed_tickets) == 3
            intervals = {
                (
                    item["train_number"],
                    item["origin_station"]["id"],
                    item["destination_station"]["id"],
                    datetime.fromisoformat(item["departure_at"]).astimezone(UTC),
                )
                for item in completed_tickets
            }
            excluded = [
                item
                for item in completed_body["tickets"]
                if item["ticket_id"] in {str(change_target), str(refund_target)}
            ]
            assert all(item["status"] != "COMPLETED" for item in excluded)
            assert len(intervals) == 3
            cities = {
                city
                for item in completed_tickets
                for city in (
                    item["origin_station"]["city"],
                    item["destination_station"]["city"],
                )
            }
            assert cities == {"武汉", "上海"}
            assert table_counts(env.database) == counts_before
            assert snapshot_before_completion != completed_body
            with env.database.session() as session:
                direct = get_order_details(
                    session, order_id, now=latest_arrival
                )
            assert direct is not None
            assert direct.model_dump(mode="json") == completed_body
    finally:
        env.close()
