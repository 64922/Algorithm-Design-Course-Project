from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from run_support import capture_railmind_logs
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import (
    build_refund_env,
    inventory_snapshot,
    ticket_id,
    ticket_status_map,
)

from app.core.config import Settings
from app.ticketing import refund_confirm as refund_module
from app.ticketing.errors import TicketValidationError
from app.ticketing.models import PendingOperationRecord
from app.ticketing.refund_schemas import EstimateFeeInput, PrepareRefundInput
from app.ticketing.service import (
    confirm_refund,
    estimate_fee,
    get_order_details,
    lookup_confirmation,
    prepare_refund,
)

CONFIRM_NOW = NOW + timedelta(minutes=1)


def _prepare_refund(
    env,  # type: ignore[no-untyped-def]
    ticket_ids: list[uuid.UUID],
    *,
    conversation_id: uuid.UUID | None = None,
    now=NOW,
):  # type: ignore[no-untyped-def]
    if conversation_id is None:
        conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        quote = prepare_refund(
            session,
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=ticket_ids),
            conversation_id=conversation_id,
            now=now,
        )
    return quote, conversation_id


def _expected_inventory_delta(
    env, ticket_ids: list[uuid.UUID]
) -> dict[tuple[str, str], int]:  # type: ignore[no-untyped-def]
    delivery: dict[tuple[str, str], int] = {}
    by_id = {item.ticket_id: item for item in env.order.tickets}
    for target in ticket_ids:
        ticket = by_id[target]
        if ticket.source != "LOCAL_SIMULATED":
            continue
        key = (ticket.candidate_id.hex, ticket.seat_type)
        delivery[key] = delivery.get(key, 0) + 1
    return delivery


def test_confirm_single_ticket_partial_refund_inventory_event_history_and_idempotent(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        before_counts = table_counts(env.database)
        quote, conversation_id = _prepare_refund(env, [target])
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded is True and result.already_succeeded is False
        assert result.status == "SUCCEEDED"
        assert result.order is not None
        order = result.order
        assert order.status == "PARTIALLY_REFUNDED"
        statuses = ticket_status_map(env.database)
        for ticket_id_value, status in statuses.items():
            if ticket_id_value == target:
                assert status == "REFUNDED"
            else:
                assert status == before_statuses[ticket_id_value] == "ISSUED"
        assert {item.status for item in order.tickets} == {"ISSUED", "REFUNDED"}
        refunded = next(item for item in order.tickets if item.ticket_id == target)
        assert refunded.status == "REFUNDED"
        assert len(order.history) == 2
        booking_event, refund_event = order.history
        assert booking_event.event_type == "BOOKING_ISSUED"
        assert refund_event.event_type == "REFUND_SUCCEEDED"
        assert refund_event.operation_id == quote.operation_id
        assert refund_event.ticket_ids == [target]
        assert refund_event.amount_fen == quote.total_amount_fen
        assert refund_event.created_at == CONFIRM_NOW
        after_inventory = inventory_snapshot(env.database)
        expected_delta = _expected_inventory_delta(env, [target])
        assert len(expected_delta) == 1
        changed_keys = {
            key for key in before_inventory if before_inventory[key] != after_inventory[key]
        }
        assert changed_keys == set(expected_delta)
        for key, count in expected_delta.items():
            before_value = before_inventory.get(key)
            after_value = after_inventory.get(key)
            assert before_value is not None and after_value == before_value + count
        changed_key = next(iter(changed_keys))
        assert changed_key[1] == refunded.seat_type
        assert after_inventory[changed_key] == (before_inventory[changed_key] or 0) + 1
        counts = table_counts(env.database)
        assert counts["orders"] == before_counts["orders"] == 1
        assert counts["tickets"] == before_counts["tickets"] == 4
        assert counts["order_events"] == 2
        assert counts["pending_operations"] == before_counts["pending_operations"] + 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            assert row.status == "SUCCEEDED"
            assert row.type == "REFUND"
            assert row.order_id == env.order.order_id
            assert row.result["status"] == "SUCCEEDED"
            assert row.result["order_id"] == str(env.order.order_id)
            assert row.result["ticket_count"] == 1
            assert row.result["fee_fen"] == quote.fee_fen
            assert row.result["total_amount_fen"] == quote.total_amount_fen
            assert row.result["rule_version"] == quote.fee_rule_version
            assert "模拟退票成功" in row.result["message"]
            assert "手续费" in row.result["message"]
            assert "应退" in row.result["message"]
        # 重复确认幂等：同结果、不重复返还库存、不新增事件。
        repeat = confirm_refund(env.database, quote.operation_id, now=NOW + timedelta(minutes=1))
        assert repeat.succeeded is True and repeat.already_succeeded is True
        assert repeat.order is not None and repeat.order.status == "PARTIALLY_REFUNDED"
        assert table_counts(env.database) == counts
        assert inventory_snapshot(env.database) == after_inventory
        looked = lookup_confirmation(env.database, quote.operation_id, now=NOW)
        assert looked is not None and looked.succeeded is True
        assert looked.order is not None and looked.order.status == "PARTIALLY_REFUNDED"
        assert conversation_id
    finally:
        env.close()


def test_full_refund_order_refunded_and_terminal_ticket_rejected(settings: Settings) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        target = ticket_id(env.order, passenger_name="本人", segment_position=1)
        before_inventory = inventory_snapshot(env.database)
        quote, _ = _prepare_refund(env, [target])
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded and result.order is not None
        assert result.order.status == "REFUNDED"
        assert result.order.history[-1].event_type == "REFUND_SUCCEEDED"
        assert result.order.history[-1].amount_fen == quote.total_amount_fen
        assert ticket_status_map(env.database)[target] == "REFUNDED"
        after_inventory = inventory_snapshot(env.database)
        changed = {
            key for key in before_inventory if before_inventory[key] != after_inventory[key]
        }
        assert len(changed) == 1
        changed_key = next(iter(changed))
        assert after_inventory[changed_key] == (before_inventory[changed_key] or 0) + 1
        # 终态票不能再次报价、试算或确认退款。
        conversation_id = create_conversation(env.database)
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as terminal:
                prepare_refund(
                    session,
                    PrepareRefundInput(
                        order_id=env.order.order_id, ticket_ids=[target]
                    ),
                    conversation_id=conversation_id,
                    now=NOW,
                )
            assert terminal.value.code == "TICKET_NOT_REFUNDABLE"
            estimate = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    action="REFUND",
                ),
                now=NOW,
            )
        assert estimate.items[0].fee_fen is None
        assert estimate.items[0].reason_code == "TICKET_NOT_REFUNDABLE"
        assert estimate.total_fee_fen is None
        assert inventory_snapshot(env.database) == after_inventory
        assert table_counts(env.database)["order_events"] == 2
    finally:
        env.close()


def test_partial_then_full_refund_restores_all_inventory_and_updates_status(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        first = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_inventory = inventory_snapshot(env.database)
        quote1, conversation_id = _prepare_refund(env, [first])
        result1 = confirm_refund(env.database, quote1.operation_id, now=CONFIRM_NOW)
        assert result1.succeeded and result1.order is not None
        assert result1.order.status == "PARTIALLY_REFUNDED"
        remaining = [
            item.ticket_id for item in env.order.tickets if item.ticket_id != first
        ]
        quote2, _ = _prepare_refund(
            env, remaining, conversation_id=conversation_id
        )
        assert quote2.refund_impact is not None
        assert quote2.refund_impact.order_status_before == "PARTIALLY_REFUNDED"
        assert quote2.refund_impact.order_status_after == "REFUNDED"
        result2 = confirm_refund(
            env.database,
            quote2.operation_id,
            now=CONFIRM_NOW + timedelta(minutes=1),
        )
        assert result2.succeeded and result2.order is not None
        assert result2.order.status == "REFUNDED"
        assert all(item.status == "REFUNDED" for item in result2.order.tickets)
        history = result2.order.history
        assert [event.event_type for event in history] == [
            "BOOKING_ISSUED",
            "REFUND_SUCCEEDED",
            "REFUND_SUCCEEDED",
        ]
        assert history[1].ticket_ids == [first]
        assert history[2].ticket_ids == remaining
        assert history[2].amount_fen == quote2.total_amount_fen
        after_inventory = inventory_snapshot(env.database)
        expected_total = _expected_inventory_delta(env, [first, *remaining])
        with env.database.session() as session:
            detail = get_order_details(session, env.order.order_id, now=NOW)
        assert detail is not None and detail.status == "REFUNDED"
        for key, count in expected_total.items():
            before_value = before_inventory.get(key)
            after_value = after_inventory.get(key)
            if before_value is not None:
                assert after_value == before_value + count
        # 所有票都已退，任何票据都不能再次办理。
        with env.database.session() as session:
            with pytest.raises(TicketValidationError):
                prepare_refund(
                    session,
                    PrepareRefundInput(
                        order_id=env.order.order_id, ticket_ids=remaining[:1]
                    ),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
    finally:
        env.close()


def test_expiry_cancel_stale_terminal_operation_and_concurrent_same_ticket_race(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        # 过期：不改变票据/库存，不写退款事件。
        expired_quote, _ = _prepare_refund(env, [target])
        expired = confirm_refund(
            env.database,
            expired_quote.operation_id,
            now=NOW + timedelta(minutes=10, seconds=1),
        )
        assert expired.succeeded is False and expired.status == "EXPIRED"
        assert expired.reason_code == "QUOTE_EXPIRED" and expired.retryable is True
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1

        # 取消：调用者取消后确认只返回取消状态。
        cancel_quote, cancel_conv = _prepare_refund(env, [target])
        from app.ticketing.service import mark_pending_terminal

        cancelled = mark_pending_terminal(
            env.database,
            cancel_conv,
            cancel_quote.operation_id,
            status="CANCELLED",
            reason_code="USER_CANCELLED",
            message="已取消当前待确认退票操作",
            now=NOW,
        )
        assert cancelled is not None and cancelled.status == "CANCELLED"
        cancelled_result = confirm_refund(
            env.database, cancel_quote.operation_id, now=NOW
        )
        assert cancelled_result.succeeded is False
        assert cancelled_result.status == "CANCELLED"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory

        # 两个不同待办针对同一张票：先确认者成功，后确认者因票态终态 INVALIDATED。
        quote_a, _ = _prepare_refund(env, [target])
        quote_b, _ = _prepare_refund(env, [target])
        first = confirm_refund(env.database, quote_a.operation_id, now=CONFIRM_NOW)
        assert first.succeeded and first.order is not None
        assert first.order.status == "PARTIALLY_REFUNDED"
        inventory_after_first = inventory_snapshot(env.database)
        second = confirm_refund(env.database, quote_b.operation_id, now=CONFIRM_NOW)
        assert second.succeeded is False and second.status == "INVALIDATED"
        assert second.reason_code == "TICKET_STATE_CHANGED"
        assert inventory_snapshot(env.database) == inventory_after_first
        assert table_counts(env.database)["order_events"] == 2
        with env.database.session() as session:
            row_b = session.get(PendingOperationRecord, quote_b.operation_id)
            assert row_b is not None and row_b.status == "INVALIDATED"
        # 重复确认已成功待办仍幂等。
        once_more = confirm_refund(
            env.database, quote_a.operation_id, now=NOW + timedelta(seconds=5)
        )
        assert once_more.succeeded is True and once_more.already_succeeded is True
        assert inventory_snapshot(env.database) == inventory_after_first
    finally:
        env.close()


def test_concurrent_confirm_same_operation_succeeds_exactly_once(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        quote, _ = _prepare_refund(env, [target])
        before_inventory = inventory_snapshot(env.database)
        barrier = threading.Barrier(4)

        def run_confirm():  # type: ignore[no-untyped-def]
            barrier.wait(timeout=5)
            return confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(lambda _: run_confirm(), range(4)))
        succeeded = [item for item in outcomes if item.succeeded]
        fresh = [item for item in succeeded if not item.already_succeeded]
        assert len(fresh) == 1, outcomes
        assert len(succeeded) == 4, outcomes
        assert {item.order.order_id for item in succeeded if item.order} == {
            env.order.order_id
        }
        after_inventory = inventory_snapshot(env.database)
        changed = {
            key: (before_inventory[key] or 0) - (after_inventory[key] or 0)
            for key in before_inventory
            if before_inventory[key] != after_inventory[key]
        }
        assert list(changed.values()) == [-1]
        assert table_counts(env.database)["order_events"] == 2
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "SUCCEEDED"
            assert row.result["ticket_count"] == 1
    finally:
        env.close()


def test_failure_rolls_back_ticket_inventory_and_event_then_marks_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        quote, _ = _prepare_refund(env, [target])
        original = refund_module._record_refund_event

        def broken(*_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("sensitive-refund-detail")

        monkeypatch.setattr(refund_module, "_record_refund_event", broken)
        with capture_railmind_logs() as logs:
            failed = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        monkeypatch.setattr(refund_module, "_record_refund_event", original)
        assert failed.succeeded is False and failed.status == "FAILED"
        assert failed.reason_code == "CONFIRMATION_FAILED"
        assert "核对" in failed.message and "已回滚" not in failed.message
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "FAILED"
            assert row.result["reason_code"] == "CONFIRMATION_FAILED"
            assert "已回滚" not in row.result["message"]
        assert any(
            str(quote.operation_id) in item and "RuntimeError" in item for item in logs
        )
        assert all("sensitive-refund-detail" not in item for item in logs)
        assert all("Traceback" not in item for item in logs)
        repeat = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert repeat.status == "FAILED" and repeat.succeeded is False
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory

        # 提交后抛异常：核实实际状态并返回真实成功结果，不重复办理。
        target2 = ticket_id(env.order, passenger_name="本人", segment_position=2)
        quote2, _ = _prepare_refund(env, [target2])
        original_exec = refund_module._execute_refund_short_transaction
        calls = {"value": 0}

        def commit_then_raise(database, operation_id_value, now):  # type: ignore[no-untyped-def]
            outcome = original_exec(database, operation_id_value, now)
            calls["value"] += 1
            if calls["value"] == 1:
                raise RuntimeError("commit-then-raise")
            return outcome

        monkeypatch.setattr(
            refund_module, "_execute_refund_short_transaction", commit_then_raise
        )
        with capture_railmind_logs() as logs2:
            succeeded = confirm_refund(env.database, quote2.operation_id, now=CONFIRM_NOW)
        assert succeeded.succeeded is True and succeeded.order is not None
        assert succeeded.already_succeeded is True
        assert ticket_status_map(env.database)[target2] == "REFUNDED"
        assert table_counts(env.database)["order_events"] == 2
        assert any("RuntimeError" in item for item in logs2)
    finally:
        env.close()
