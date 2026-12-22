from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from w10_ticketing_support import (
    NOW,
    build_ticketing_env,
    create_conversation,
    make_quote,
    online_result_set,
    selected_evaluation,
    table_counts,
)

from app.core.config import Settings
from app.ticketing import booking_confirm as booking_module
from app.ticketing.models import Order, OrderEvent, PendingOperationRecord, Ticket
from app.ticketing.revalidation import OnlineReviewResult
from app.ticketing.service import (
    confirm_booking,
    get_order_details,
    list_order_events,
    list_orders,
    lookup_confirmation,
    prepare_booking,
)
from app.trips import service as trips_service


def _inventory_snapshot(database) -> dict[tuple[str, str], int | None]:  # type: ignore[no-untyped-def]
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }


def _prepare_and_confirm(env, *, now=NOW):  # type: ignore[no-untyped-def]
    quote, conversation_id = make_quote(env, now=now)
    result = confirm_booking(env.database, quote.operation_id, now=now)
    return quote, conversation_id, result


def test_confirm_round_trip_creates_one_order_four_tickets_event_and_deducts_inventory(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        quote, conversation_id, result = _prepare_and_confirm(env)
        assert result.succeeded is True and result.already_succeeded is False
        assert result.status == "SUCCEEDED"
        assert result.order is not None
        order = result.order
        assert order.status == "ISSUED"
        assert order.order_number == f"RM-{quote.operation_id.hex[:12].upper()}"
        assert order.trip_id == env.plan.id
        assert order.created_at == NOW
        assert order.ticket_count == 4
        assert order.total_amount_fen == quote.total_amount_fen
        assert [item.display_name for item in quote.passengers] == order.passenger_names
        assert len(order.tickets) == 4
        assert {item.passenger_name for item in order.tickets} == {"本人", "小王"}
        assert {item.segment_position for item in order.tickets} == {1, 2}
        assert all(
            item.status == "ISSUED" and item.replaces_ticket_id is None
            for item in order.tickets
        )
        assert all(item.issued_at == NOW for item in order.tickets)
        assert all(item.trip_title == env.plan.title for item in order.tickets)
        assert all(item.order_id == order.order_id for item in order.tickets)
        assert len(order.history) == 1
        event = order.history[0]
        assert event.event_type == "BOOKING_ISSUED"
        assert event.operation_id == quote.operation_id
        assert event.amount_fen == quote.total_amount_fen
        assert set(event.ticket_ids) == {item.ticket_id for item in order.tickets}

        after_inventory = _inventory_snapshot(env.database)
        expected_deductions: dict[tuple[str, str], int] = {}
        assert quote.impact is not None
        for deduction in quote.impact.local_inventory_deductions:
            key = (deduction.service_id.hex, deduction.seat_type.value)
            expected_deductions[key] = expected_deductions.get(key, 0) + deduction.passenger_count
        for key, before_value in before_inventory.items():
            if before_value is None:
                assert after_inventory[key] is None
            else:
                assert after_inventory[key] == before_value - expected_deductions.get(key, 0)
        assert sum(expected_deductions.values()) == 4

        with env.database.session() as session:
            pending = session.get(PendingOperationRecord, quote.operation_id)
            assert pending is not None
            assert pending.status == "SUCCEEDED"
            assert pending.order_id == order.order_id
            assert pending.result["status"] == "SUCCEEDED"
            assert pending.result["order_id"] == str(order.order_id)
            assert pending.result["ticket_count"] == 4
            assert pending.result["total_amount_fen"] == quote.total_amount_fen
            assert session.scalar(select(func.count()).select_from(Order)) == 1
            assert session.scalar(select(func.count()).select_from(Ticket)) == 4
            assert session.scalar(select(func.count()).select_from(OrderEvent)) == 1
        assert conversation_id

        # 重复确认同一操作 ID：返回同一成功结果，不重复扣库存或新增订单/票/事件。
        repeated = confirm_booking(env.database, quote.operation_id, now=NOW + timedelta(minutes=1))
        assert repeated.succeeded is True and repeated.already_succeeded is True
        assert repeated.order is not None
        assert repeated.order.order_id == order.order_id
        assert repeated.order.order_number == order.order_number
        assert {item.ticket_id for item in repeated.order.tickets} == {
            item.ticket_id for item in order.tickets
        }
        assert _inventory_snapshot(env.database) == after_inventory
        counts = table_counts(env.database)
        assert counts == {
            "orders": 1,
            "tickets": 4,
            "order_events": 1,
            "pending_operations": 1,
        }

        # 按操作 ID 核对（结果未知/断线恢复路径）。
        looked = lookup_confirmation(env.database, quote.operation_id, now=NOW)
        assert looked is not None and looked.succeeded is True
        assert looked.order is not None and looked.order.order_id == order.order_id
        with env.database.session() as session:
            all_orders = list_orders(session, now=NOW)
            detail = get_order_details(session, order.order_id, now=NOW)
            events = list_order_events(session, order.order_id)
        assert len(all_orders) == 1 and all_orders[0].order_id == order.order_id
        assert detail is not None and len(detail.tickets) == 4
        assert events is not None and len(events) == 1
    finally:
        env.close()


def test_issued_ticket_snapshot_is_immutable_after_plan_and_name_changes(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, _ = make_quote(env)
        renamed_passenger = trips_service.rename_passenger
        with env.database.session() as session:
            first = env.passengers[0]
            renamed_passenger(session, first.id, "办理时姓名")
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        order = result.order
        assert order.tickets[0].passenger_name == "办理时姓名"
        original_snapshot = order.tickets[0].model_dump(mode="json")
        original_order_id = order.order_id
        with env.database.session() as session:
            trips_service.rename_trip(
                session, env.plan.id, expected_revision=1, title="改名后的计划", now=NOW
            )
            renamed_passenger(session, env.passengers[0].id, "后来改名")
        with env.database.session() as session:
            after_rename = get_order_details(session, original_order_id, now=NOW)
        assert after_rename is not None
        assert after_rename.tickets[0].model_dump(mode="json") == original_snapshot
        with env.database.session() as session:
            trips_service.delete_trip(session, env.plan.id, expected_revision=2)
        with env.database.session() as session:
            after_delete = get_order_details(session, original_order_id, now=NOW)
            order_row = session.get(Order, original_order_id)
            tickets = list(session.scalars(select(Ticket)))
            events = list(session.scalars(select(OrderEvent)))
        assert after_delete is not None
        assert after_delete.trip_id is None
        assert order_row is not None and order_row.trip_id is None
        assert after_delete.tickets[0].model_dump(mode="json") == original_snapshot
        assert after_delete.tickets[0].passenger_name == "办理时姓名"
        assert len(tickets) == 1 and len(events) == 1
        with env.database.session() as session:
            assert list_orders(session, trip_id=env.plan.id, now=NOW) == []
    finally:
        env.close()


def test_confirm_subset_and_transfer_ticket_counts_and_deductions(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, _ = make_quote(env)
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        assert len(result.order.tickets) == 1
        assert result.order.tickets[0].passenger_id == env.passengers[0].id
    finally:
        env.close()

    transfer = build_ticketing_env(settings, mode="transfer", passenger_count=2)
    try:
        before = _inventory_snapshot(transfer.database)
        quote, _ = make_quote(transfer)
        result = confirm_booking(transfer.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        assert len(result.order.tickets) == 4
        assert {(item.segment_position, item.leg_position) for item in result.order.tickets} == {
            (1, 1),
            (1, 2),
        }
        assert len(result.order.history) == 1
        after = _inventory_snapshot(transfer.database)
        changed = {key: (before[key], after[key]) for key in before if before[key] != after[key]}
        assert len(changed) == 2
        assert all(old - new == 2 for old, new in changed.values())
    finally:
        transfer.close()


def test_expired_quote_is_marked_expired_without_inventory_or_order(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        quote, _ = make_quote(env)
        expired_at = NOW + timedelta(minutes=10, seconds=1)
        result = confirm_booking(env.database, quote.operation_id, now=expired_at)
        assert result.succeeded is False
        assert result.status == "EXPIRED"
        assert result.reason_code == "QUOTE_EXPIRED"
        assert result.retryable is True
        assert "重新报价" in result.message
        assert table_counts(env.database) == {
            "orders": 0,
            "tickets": 0,
            "order_events": 0,
            "pending_operations": 1,
        }
        assert _inventory_snapshot(env.database) == before_inventory
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "EXPIRED"
            assert row.result["status"] == "EXPIRED"
            assert row.result["reason_code"] == "QUOTE_EXPIRED"
        again = confirm_booking(env.database, quote.operation_id, now=expired_at)
        assert again.status == "EXPIRED" and again.succeeded is False
        assert table_counts(env.database)["pending_operations"] == 1
        assert _inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()


def test_changed_plan_revision_invalidates_quote_without_writes(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        quote, _ = make_quote(env)
        with env.database.session() as session:
            trips_service.rename_trip(
                session, env.plan.id, expected_revision=1, title="已修订计划", now=NOW
            )
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.succeeded is False and result.status == "INVALIDATED"
        assert result.reason_code == "PLAN_CHANGED"
        assert result.already_succeeded is False
        assert "revision" in result.message
        assert _inventory_snapshot(env.database) == before_inventory
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "INVALIDATED"
            assert row.result["reason_code"] == "PLAN_CHANGED"
        assert table_counts(env.database)["orders"] == 0
        assert table_counts(env.database)["tickets"] == 0
        assert table_counts(env.database)["order_events"] == 0
    finally:
        env.close()


def test_changed_local_price_or_remaining_invalidates_quote_without_writes(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        evaluation = selected_evaluation(env)
        leg = evaluation.option.segments[0].legs[0]
        service_id = leg.service_snapshot.candidate_id
        seat_type = leg.seat_type.value
        quote, _ = make_quote(env)
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET price_fen = price_fen + 100 "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {"service_id": service_id.hex, "seat_type": seat_type},
            )
        before_inventory = _inventory_snapshot(env.database)
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.status == "INVALIDATED" and result.succeeded is False
        assert result.reason_code == "PRICE_OR_INVENTORY_CHANGED"
        assert _inventory_snapshot(env.database) == before_inventory

        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET price_fen = price_fen - 100 "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {"service_id": service_id.hex, "seat_type": seat_type},
            )
        quote2, _ = make_quote(env)
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET remaining = 1 "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {"service_id": service_id.hex, "seat_type": seat_type},
            )
        before_inventory = _inventory_snapshot(env.database)
        result2 = confirm_booking(env.database, quote2.operation_id, now=NOW)
        assert result2.status == "INVALIDATED"
        assert result2.reason_code == "PRICE_OR_INVENTORY_CHANGED"
        assert _inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["orders"] == 0
        assert table_counts(env.database)["tickets"] == 0
        assert table_counts(env.database)["order_events"] == 0
    finally:
        env.close()


def test_failure_rolls_back_order_tickets_events_and_inventory_then_marks_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        quote, _ = make_quote(env)
        original_event = booking_module.OrderEvent

        def broken_event(**kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("模拟写入失败")

        monkeypatch.setattr(booking_module, "OrderEvent", broken_event)
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        monkeypatch.setattr(booking_module, "OrderEvent", original_event)
        assert result.succeeded is False and result.status == "FAILED"
        assert result.reason_code == "CONFIRMATION_FAILED"
        assert table_counts(env.database) == {
            "orders": 0,
            "tickets": 0,
            "order_events": 0,
            "pending_operations": 1,
        }
        assert _inventory_snapshot(env.database) == before_inventory
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "FAILED"
            assert row.order_id is None
            assert row.result["status"] == "FAILED"
            assert row.result["reason_code"] == "CONFIRMATION_FAILED"
            assert "回滚" in row.result["message"] or "失败" in row.result["message"]
        repeat = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert repeat.status == "FAILED" and repeat.succeeded is False
        assert table_counts(env.database)["orders"] == 0
        assert _inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()


def test_concurrent_confirm_same_operation_succeeds_exactly_once(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        quote, _ = make_quote(env)
        barrier = threading.Barrier(4)

        def run_confirm() -> object:
            barrier.wait(timeout=5)
            return confirm_booking(env.database, quote.operation_id, now=NOW)

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(lambda _: run_confirm(), range(4)))
        succeeded = [item for item in outcomes if getattr(item, "succeeded", False)]
        fresh = [item for item in succeeded if not getattr(item, "already_succeeded", True)]
        assert len(fresh) == 1, outcomes
        assert len(succeeded) == 4, outcomes
        order_ids = {getattr(item.order, "order_id", None) for item in succeeded}
        assert len(order_ids) == 1
        counts = table_counts(env.database)
        assert counts["orders"] == 1
        assert counts["tickets"] == 2
        assert counts["order_events"] == 1
        after_inventory = _inventory_snapshot(env.database)
        changed = {
            key: before_inventory[key] - (after_inventory[key] or 0)
            for key in before_inventory
            if before_inventory[key] != after_inventory[key]
        }
        assert list(changed.values()) == [2]
    finally:
        env.close()


def test_online_quote_rechecks_read_only_before_short_write_transaction(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        before_inventory = _inventory_snapshot(env.database)
        conversation_id = create_conversation(env.database)
        online_set = online_result_set(env)
        review_calls: list[dict[str, object]] = []

        def prepare_online(now):  # type: ignore[no-untyped-def]
            with env.database.session() as session:
                return prepare_booking(
                    session,
                    env.request(),
                    conversation_id=conversation_id,
                    planning_sets=[online_set],
                    now=now,
                )

        quote = prepare_online(NOW)
        assert quote.sources
        # 没有在线只读复核器：拒绝执行并置 INVALIDATED。
        no_review = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert no_review.status == "INVALIDATED"
        assert no_review.succeeded is False
        assert table_counts(env.database)["orders"] == 0
        assert _inventory_snapshot(env.database) == before_inventory

        quote2 = prepare_online(NOW)

        def online_review(request):  # type: ignore[no-untyped-def]
            review_calls.append(
                {
                    "checked_out": env.database.engine.pool.checkedout(),
                    "orders": table_counts(env.database)["orders"],
                    "pending": None,
                }
            )
            with env.database.session() as session:
                row = session.get(PendingOperationRecord, request.operation_id)
                review_calls[-1]["pending"] = row.status if row else None
            assert request.passenger_count == 2
            assert len(request.legs) == 1
            return OnlineReviewResult(ok=True, message="在线只读复核通过")

        result = confirm_booking(
            env.database, quote2.operation_id, now=NOW, online_review=online_review
        )
        assert result.succeeded is True and result.order is not None
        assert result.order.tickets[0].source.value == "ONLINE_JISU"
        assert result.order.total_amount_fen == quote2.total_amount_fen
        assert review_calls == [
            {"checked_out": 0, "orders": 0, "pending": "PENDING"}
        ]
        assert _inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["orders"] == 1
        assert table_counts(env.database)["order_events"] == 1

        quote3 = prepare_online(NOW)
        rejected = confirm_booking(
            env.database,
            quote3.operation_id,
            now=NOW,
            online_review=lambda _request: OnlineReviewResult(
                ok=False,
                reason_code="ONLINE_CONDITIONS_CHANGED",
                message="在线车次价格或余票已变化，请重新报价并再次确认",
            ),
        )
        assert rejected.status == "INVALIDATED"
        assert rejected.reason_code == "ONLINE_CONDITIONS_CHANGED"
        assert table_counts(env.database)["orders"] == 1
        assert _inventory_snapshot(env.database) == before_inventory
        # 在线复核失败不扣任何本地库存，不修改在线库存，不产生第二订单。
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote3.operation_id)
            assert row is not None and row.status == "INVALIDATED"
    finally:
        env.close()
