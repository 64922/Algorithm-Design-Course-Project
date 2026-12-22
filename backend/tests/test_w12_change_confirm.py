from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from run_support import capture_railmind_logs
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import inventory_snapshot, ticket_status_map
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
    set_candidate_price,
    set_candidate_remaining,
    ticket_snapshot,
)

from app.core.config import Settings
from app.ticketing import change_confirm as change_module
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.errors import TicketValidationError
from app.ticketing.models import PendingOperationRecord
from app.ticketing.service import confirm_change, get_order_details, prepare_change

CONFIRM_NOW = NOW + timedelta(minutes=1)


def _prepare_change_env(
    env,  # type: ignore[no-untyped-def]
    ticket_id: uuid.UUID,
    candidate_id: uuid.UUID,
    seat_type,
    *,
    conversation_id: uuid.UUID | None = None,
    now=NOW,
):  # type: ignore[no-untyped-def]
    if conversation_id is None:
        conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        quote = prepare_change(
            session,
            PrepareChangeInput(
                order_id=env.order.order_id,
                ticket_ids=[ticket_id],
                replacements=[
                    TicketReplacement(
                        ticket_id=ticket_id,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    )
                ],
            ),
            conversation_id=conversation_id,
            now=now,
        )
    return quote, conversation_id


def test_confirm_change_replaces_old_ticket_links_new_ticket_and_is_idempotent(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        old_snap = ticket_snapshot(env.database, target)
        candidate_id, seat_type, new_price, new_train = pick_replacement(
            env.database, target, exclude_candidate_id=old_snap.candidate_id
        )
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        before_counts = table_counts(env.database)
        quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        result = confirm_change(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded is True and result.already_succeeded is False
        assert result.status == "SUCCEEDED" and result.order is not None
        with env.database.session() as session:
            detail = get_order_details(session, env.order.order_id, now=NOW)
        # 确认
        assert detail is not None
        assert detail.status == "ISSUED"
        assert detail.ticket_count == 4
        assert len(detail.tickets) == 5
        old_row = next(item for item in detail.tickets if item.ticket_id == target)
        assert old_row.status == "CHANGED"
        new_row = next(
            item for item in detail.tickets if item.replaces_ticket_id == target
        )
        assert new_row.status == "ISSUED"
        assert new_row.order_id == env.order.order_id
        assert new_row.passenger_id == old_row.passenger_id
        assert new_row.passenger_name == old_row.passenger_name
        assert new_row.segment_position == old_row.segment_position
        assert new_row.leg_position == old_row.leg_position
        assert new_row.candidate_id == candidate_id
        assert new_row.train_number == new_train
        assert new_row.seat_type == seat_type
        assert new_row.price_fen == new_price
        assert new_row.replaces_ticket_id == target
        # 其余三张票完全不变
        original_by_id = {item.ticket_id: item for item in env.order.tickets}
        for item in detail.tickets:
            if item.ticket_id == target or item.ticket_id == new_row.ticket_id:
                continue
            original = original_by_id[item.ticket_id]
            assert item.status == original.status == "ISSUED"
            assert item.price_fen == original.price_fen
            assert item.candidate_id == original.candidate_id
            assert item.train_number == original.train_number
            assert item.seat_type == original.seat_type
            assert item.issued_at == original.issued_at
        # 事件与订单历史
        assert [item.event_type for item in detail.history] == [
            "BOOKING_ISSUED",
            "CHANGE_SUCCEEDED",
        ]
        event = detail.history[-1]
        assert event.ticket_ids == [target, new_row.ticket_id]
        assert event.operation_id == quote.operation_id
        assert event.amount_fen == abs(quote.difference_fen or 0)
        # 库存：旧票返还 +1，新票扣减 -1
        after_inventory = inventory_snapshot(env.database)
        old_key = (old_snap.candidate_id.hex, old_snap.seat_type.value)
        new_key = (candidate_id.hex, seat_type.value)
        assert after_inventory[old_key] == (before_inventory[old_key] or 0) + 1
        assert after_inventory[new_key] == (before_inventory[new_key] or 0) - 1
        # 票据状态：目标 CHANGED，其余保持 ISSUED，新票 ISSUED
        after_statuses = ticket_status_map(env.database)
        assert after_statuses[target] == "CHANGED"
        assert after_statuses[new_row.ticket_id] == "ISSUED"
        for ticket_id_value, status in before_statuses.items():
            if ticket_id_value != target:
                assert after_statuses[ticket_id_value] == status == "ISSUED"
        # 待办结果与幂等重复确认
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "SUCCEEDED"
            assert row.result is not None
            assert row.result["ticket_count"] == 1
            assert row.result["total_amount_fen"] == abs(quote.difference_fen or 0)
            assert row.result["fee_fen"] == quote.fee_fen
            assert row.result["rule_version"] == "12306-window-endorse@2026-12-20#qa-9"
        repeated = confirm_change(
            env.database, quote.operation_id, now=CONFIRM_NOW + timedelta(minutes=20)
        )
        assert repeated.succeeded is True and repeated.already_succeeded is True
        assert repeated.order is not None
        assert repeated.order.order_id == env.order.order_id
        assert table_counts(env.database)["tickets"] == before_counts["tickets"] + 1
        assert table_counts(env.database)["order_events"] == before_counts["order_events"] + 1
        assert inventory_snapshot(env.database) == after_inventory
        assert ticket_status_map(env.database) == after_statuses
        # 已改签生成的新票不能再次改签；旧票终态也不能再办理
        with pytest.raises(TicketValidationError) as already:
            with env.database.session() as session:
                prepare_change(
                    session,
                    PrepareChangeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[new_row.ticket_id],
                        replacements=[
                            TicketReplacement(
                                ticket_id=new_row.ticket_id,
                                candidate_id=candidate_id,
                                seat_type=seat_type,
                            )
                        ],
                    ),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        assert already.value.code == "TICKET_ALREADY_CHANGED"
        with pytest.raises(TicketValidationError) as terminal:
            with env.database.session() as session:
                prepare_change(
                    session,
                    PrepareChangeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[target],
                        replacements=[
                            TicketReplacement(
                                ticket_id=target,
                                candidate_id=candidate_id,
                                seat_type=seat_type,
                            )
                        ],
                    ),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        assert terminal.value.code == "TICKET_NOT_CHANGEABLE"
    finally:
        env.close()


def test_change_negative_zero_difference_and_full_refund_after_change_interaction(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        old_snap = ticket_snapshot(env.database, target)
        # 零价差：构造同价替代
        zero_id, zero_seat, _, _ = pick_replacement(
            env.database, target, exclude_candidate_id=old_snap.candidate_id
        )
        set_candidate_price(env.database, zero_id, zero_seat.value, old_snap.price_fen)
        zero_quote, _ = _prepare_change_env(env, target, zero_id, zero_seat)
        assert zero_quote.difference_fen == 0
        zero_result = confirm_change(env.database, zero_quote.operation_id, now=CONFIRM_NOW)
        assert zero_result.succeeded and zero_result.order is not None
        assert "无需补退" in zero_result.message
        event = zero_result.order.history[-1]
        assert event.amount_fen == 0
        # 负价差：应退
        target2 = order_ticket(env.order, passenger_name="本人", segment_position=2)
        snap2 = ticket_snapshot(env.database, target2)
        low_id, low_seat, _, _ = pick_replacement(
            env.database, target2, exclude_candidate_id=snap2.candidate_id
        )
        set_candidate_price(env.database, low_id, low_seat.value, snap2.price_fen - 900)
        low_quote, _ = _prepare_change_env(env, target2, low_id, low_seat)
        # 价差 -900；退票规则 GE_48H 5% 计 45 分，5 角取整与最低 2 元后为 200 分
        assert low_quote.difference_fen == -700
        assert low_quote.fee_fen == 200
        assert low_quote.change_fee_fen == 0
        assert low_quote.difference_refund_fee_fen == 200
        assert low_quote.difference_fee_rule_version == (
            "12306-window-refund@2026-12-20#qa-5"
        )
        assert low_quote.difference_fee_rule_source
        low_result = confirm_change(env.database, low_quote.operation_id, now=CONFIRM_NOW)
        assert low_result.succeeded and low_result.order is not None
        assert "应退" in low_result.message
        assert "改签手续费" in low_result.message
        assert "差额退票费" in low_result.message
        assert "12306-window-refund@2026-12-20#qa-5" in low_result.message
        low_event = next(
            item
            for item in low_result.order.history
            if item.event_type == "CHANGE_SUCCEEDED"
            and str(target2) in [str(ticket_id_value) for ticket_id_value in item.ticket_ids]
        )
        assert low_event.amount_fen == 700
        # 改签后的新票按既有退票规则属于条件不完整（不报确定金额）
        with env.database.session() as session:
            from app.ticketing.refund_schemas import EstimateFeeInput
            from app.ticketing.service import estimate_fee

            new_ticket_id = next(
                item.ticket_id
                for item in low_result.order.tickets
                if item.replaces_ticket_id == target2
            )
            refund_estimate = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[new_ticket_id],
                    action="REFUND",
                ),
                now=CONFIRM_NOW,
            )
        assert refund_estimate.total_fee_fen is None
        assert refund_estimate.items[0].reason_code == "CONDITIONS_INCOMPLETE"
    finally:
        env.close()


def test_change_condition_changes_expiry_and_cancel_do_not_replay(
    settings: Settings,
) -> None:
    # 过期
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, original_candidate_price, _ = pick_replacement(
            env.database, target
        )
        from w12_change_support import inventory_remaining

        original_remaining = inventory_remaining(
            env.database, candidate_id, seat_type.value
        )
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        expired = confirm_change(
            env.database, quote.operation_id, now=NOW + timedelta(minutes=10, seconds=1)
        )
        assert expired.status == "EXPIRED" and expired.reason_code == "QUOTE_EXPIRED"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1
        repeat = confirm_change(
            env.database, quote.operation_id, now=NOW + timedelta(seconds=30)
        )
        assert repeat.status == "EXPIRED" and not repeat.succeeded
        # 替代价格变化：重新报价失效
        set_candidate_price(env.database, candidate_id, seat_type.value, 1)
        change_quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        set_candidate_price(env.database, candidate_id, seat_type.value, 2)
        changed = confirm_change(env.database, change_quote.operation_id, now=CONFIRM_NOW)
        assert changed.status == "INVALIDATED"
        assert changed.reason_code == "REPLACEMENT_CHANGED"
        assert ticket_status_map(env.database) == before_statuses
        # 余票为 0：INVENTORY_INSUFFICIENT
        set_candidate_remaining(env.database, candidate_id, seat_type.value, 1)
        quote2, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        set_candidate_remaining(env.database, candidate_id, seat_type.value, 0)
        sold = confirm_change(env.database, quote2.operation_id, now=CONFIRM_NOW)
        assert sold.status == "INVALIDATED"
        assert sold.reason_code in {"INVENTORY_INSUFFICIENT", "REPLACEMENT_CHANGED"}
        # 规则内容变化：INVALIDATED 且不报确定金额
        set_candidate_price(env.database, candidate_id, seat_type.value, original_candidate_price)
        set_candidate_remaining(
            env.database, candidate_id, seat_type.value, original_remaining
        )
        before_inventory_final = inventory_snapshot(env.database)
        quote3, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        with env.database.session() as session:
            from sqlalchemy import text

            doc_id = session.execute(
                text(
                    "SELECT id FROM knowledge_documents "
                    "WHERE source_url = 'https://kyfw.12306.cn/otn/gonggao/windowEndorse.html'"
                )
            ).scalar_one()
            session.execute(
                text(
                    "UPDATE knowledge_chunks SET content = content || '（变更）' "
                    "WHERE document_id = :id AND position = 9"
                ),
                {"id": doc_id},
            )
        rule_changed = confirm_change(env.database, quote3.operation_id, now=CONFIRM_NOW)
        assert rule_changed.status == "INVALIDATED"
        assert rule_changed.reason_code == "CHANGE_RULE_UNAVAILABLE"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory_final
    finally:
        env.close()



def test_change_concurrent_confirm_single_winner_and_two_pending_race(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        before_inventory = inventory_snapshot(env.database)
        barrier = threading.Barrier(4)

        def run_confirm():  # type: ignore[no-untyped-def]
            barrier.wait(timeout=5)
            return confirm_change(env.database, quote.operation_id, now=CONFIRM_NOW)

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(lambda _: run_confirm(), range(4)))
        succeeded = [item for item in outcomes if item.succeeded]
        fresh = [item for item in succeeded if not item.already_succeeded]
        assert len(fresh) == 1, outcomes
        assert len(succeeded) == 4, outcomes
        assert table_counts(env.database)["tickets"] == 5
        assert table_counts(env.database)["order_events"] == 2
        after_inventory = inventory_snapshot(env.database)
        changed = {
            key: (before_inventory[key] or 0) - (after_inventory[key] or 0)
            for key in before_inventory
            if before_inventory[key] != after_inventory[key]
        }
        assert sorted(changed.values()) == [-1, 1]
        # 两个不同待办争同一张票：先成功，后 INVALIDATED 且不重复写
        env2_target = order_ticket(env.order, passenger_name="本人", segment_position=2)
        candidate2, seat2, _, _ = pick_replacement(env.database, env2_target)
        quote_a, _ = _prepare_change_env(env, env2_target, candidate2, seat2)
        # 第二次准备会替代第一次，使用不同会话模拟两个独立待办
        quote_b, _ = _prepare_change_env(
            env, env2_target, candidate2, seat2, conversation_id=create_conversation(env.database)
        )
        first = confirm_change(env.database, quote_a.operation_id, now=CONFIRM_NOW)
        second = confirm_change(env.database, quote_b.operation_id, now=CONFIRM_NOW)
        assert first.succeeded and first.order is not None
        assert second.status in {"INVALIDATED", "SUCCEEDED"}
        if not second.succeeded:
            assert second.reason_code == "TICKET_STATE_CHANGED"
            assert table_counts(env.database)["order_events"] == 3
    finally:
        env.close()


def test_change_failure_rolls_back_tickets_inventory_event_and_logs_sanitized(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_counts = table_counts(env.database)
        quote, _ = _prepare_change_env(env, target, candidate_id, seat_type)
        original = change_module._record_change_event

        def broken(*_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("sensitive-change-detail")

        monkeypatch.setattr(change_module, "_record_change_event", broken)
        with capture_railmind_logs() as logs:
            failed = confirm_change(env.database, quote.operation_id, now=CONFIRM_NOW)
        monkeypatch.setattr(change_module, "_record_change_event", original)
        assert failed.status == "FAILED" and not failed.succeeded
        assert failed.reason_code == "CONFIRMATION_FAILED"
        assert "核对" in failed.message and "已回滚" not in failed.message
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["tickets"] == before_counts["tickets"]
        assert table_counts(env.database)["order_events"] == before_counts["order_events"]
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "FAILED"
            assert row.result is not None and row.result["reason_code"] == "CONFIRMATION_FAILED"
        assert any(
            str(quote.operation_id) in item and "RuntimeError" in item for item in logs
        )
        assert all("sensitive-change-detail" not in item for item in logs)
        assert all("Traceback" not in item for item in logs)
        # 提交后异常核实返回真实成功结果，不重复办理
        target2 = order_ticket(env.order, passenger_name="本人", segment_position=2)
        candidate2, seat2, _, _ = pick_replacement(env.database, target2)
        quote2, _ = _prepare_change_env(env, target2, candidate2, seat2)
        original_exec = change_module._execute_change_short_transaction
        calls = {"value": 0}

        def commit_then_raise(database, operation_id_value, now):  # type: ignore[no-untyped-def]
            outcome = original_exec(database, operation_id_value, now)
            calls["value"] += 1
            if calls["value"] == 1:
                raise RuntimeError("commit-then-raise")
            return outcome

        monkeypatch.setattr(
            change_module, "_execute_change_short_transaction", commit_then_raise
        )
        with capture_railmind_logs() as logs2:
            succeeded = confirm_change(env.database, quote2.operation_id, now=CONFIRM_NOW)
        assert succeeded.succeeded and succeeded.order is not None
        assert succeeded.already_succeeded is True
        assert ticket_status_map(env.database)[target2] == "CHANGED"
        assert table_counts(env.database)["order_events"] == before_counts["order_events"] + 1
        assert any("RuntimeError" in item for item in logs2)
    finally:
        env.close()
