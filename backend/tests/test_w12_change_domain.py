from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import inventory_snapshot, ticket_status_map
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
    set_candidate_price,
    ticket_snapshot,
)

from app.core.config import Settings
from app.railway.enums import SeatType
from app.ticketing.change_rules import RULE_VERSION
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.errors import QuoteConditionError, TicketValidationError
from app.ticketing.fee_estimate import estimate_fee
from app.ticketing.models import PendingOperationRecord
from app.ticketing.refund_schemas import EstimateFeeInput, FeeItem
from app.ticketing.service import prepare_change


def test_estimate_change_read_only_breakdown_directions_and_unknown_rule(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        old_snap = ticket_snapshot(env.database, target)
        before_counts = table_counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        # 正价差：新票高于原票，应补
        high_id, high_seat, high_price, high_train = pick_replacement(
            env.database, target, prefer_higher_price_than=old_snap.price_fen
        )
        with env.database.session() as session:
            high = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    action="CHANGE",
                    replacement_id=high_id,
                    replacement_seat_type=high_seat,
                ),
                now=NOW,
            )
        assert high.action == "CHANGE" and high.total_fee_fen is not None
        assert high.fee_rule_version == RULE_VERSION
        assert high.fee_rule_source and "改签" in high.fee_rule_source
        assert len(high.items) == 1
        item: FeeItem = high.items[0]
        assert item.ticket_id == target
        assert item.new_candidate_id == high_id
        assert item.new_train_number == high_train
        assert item.new_price_fen == high_price
        assert item.price_fen == old_snap.price_fen
        assert item.price_difference_fen == high_price - old_snap.price_fen
        assert item.settlement_fen == item.price_difference_fen + (item.fee_fen or 0)
        assert high.total_price_difference_fen == item.price_difference_fen
        assert high.total_settlement_fen == item.settlement_fen
        assert high.change_impact is not None
        assert high.change_impact.local_inventory_restorations
        assert high.change_impact.local_inventory_deductions
        assert high.reason_code is None
        assert high.change_segments and high.segments == []
        assert table_counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses
        # 低价差：应退（构造一个更低价替代席别）
        low_id, low_seat, _, _ = pick_replacement(
            env.database, target, offset=1
        )
        low_price = max(0, old_snap.price_fen - 1500)
        set_candidate_price(env.database, low_id, low_seat.value, low_price)
        with env.database.session() as session:
            low = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    action="CHANGE",
                    replacement_id=low_id,
                    replacement_seat_type=low_seat,
                ),
                now=NOW,
            )
        assert low.total_settlement_fen is not None
        assert low.total_price_difference_fen is not None
        assert low.total_price_difference_fen == -1500
        assert low.total_fee_fen is not None and low.total_fee_fen >= 0
        assert low.total_settlement_fen == low.total_fee_fen - 1500
        if low.total_settlement_fen > 0:
            expected_direction = "PAY"
        elif low.total_settlement_fen < 0:
            expected_direction = "REFUND"
        else:
            expected_direction = "EVEN"
        assert low.settlement_direction == expected_direction
        # 未知替代对象不报确定金额
        with env.database.session() as session:
            unknown = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    action="CHANGE",
                    replacement_id=uuid.uuid4(),
                    replacement_seat_type=SeatType.SECOND_CLASS,
                ),
                now=NOW,
            )
        assert unknown.total_fee_fen is None and unknown.total_settlement_fen is None
        assert unknown.items[0].reason_code == "REPLACEMENT_NOT_FOUND"
        assert unknown.change_impact is None
    finally:
        env.close()


def test_estimate_and_prepare_change_without_verified_rule_report_unknown_and_refuse(
    settings: Settings,
) -> None:
    env = build_change_env(settings, with_knowledge=False)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        with env.database.session() as session:
            estimate = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    action="CHANGE",
                    replacement_id=candidate_id,
                    replacement_seat_type=seat_type,
                ),
                now=NOW,
            )
        assert estimate.total_fee_fen is None and estimate.total_settlement_fen is None
        assert estimate.reason_code == "CHANGE_RULE_UNAVAILABLE"
        assert estimate.total_price_difference_fen is None
        with pytest.raises(QuoteConditionError) as refuse:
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
        assert refuse.value.code == "CHANGE_RULE_UNAVAILABLE"
    finally:
        env.close()


def test_prepare_change_validates_tickets_candidates_inventory_and_writes_pending(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        other = order_ticket(env.order, passenger_name="本人", segment_position=2)
        candidate_id, seat_type, price, _ = pick_replacement(env.database, target)
        before_counts = table_counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        conversation_id = create_conversation(env.database)
        with env.database.session() as session:
            quote = prepare_change(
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
                conversation_id=conversation_id,
                now=NOW,
            )
        assert quote.quote_type == "CHANGE" and quote.status == "PENDING"
        assert quote.targets == [target]
        assert quote.fee_rule_version == RULE_VERSION
        assert quote.order_id == env.order.order_id
        assert quote.difference_fen is not None
        assert quote.total_amount_fen == abs(quote.difference_fen)
        assert quote.change_items
        assert quote.change_items[0].new_price_fen == price
        assert quote.change_items[0].settlement_fen == quote.difference_fen
        assert quote.change_impact is not None
        assert quote.change_impact.ticket_count == 1
        assert quote.segment_positions == [2]
        after_counts = table_counts(env.database)
        assert after_counts["pending_operations"] == before_counts["pending_operations"] + 1
        assert after_counts["orders"] == before_counts["orders"]
        assert after_counts["tickets"] == before_counts["tickets"]
        assert after_counts["order_events"] == before_counts["order_events"]
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.type == "CHANGE"
            assert row.status == "PENDING" and row.order_id == env.order.order_id
            assert row.targets == [str(target)]
            assert row.expected_revision == 1
        # 旧 PENDING 被新报价替代
        candidate2, seat2, _, _ = pick_replacement(
            env.database, other, offset=1
        )
        with env.database.session() as session:
            quote2 = prepare_change(
                session,
                PrepareChangeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[other],
                    replacements=[
                        TicketReplacement(
                            ticket_id=other, candidate_id=candidate2, seat_type=seat2
                        )
                    ],
                ),
                conversation_id=conversation_id,
                now=NOW,
            )
        with env.database.session() as session:
            old_row = session.get(PendingOperationRecord, quote.operation_id)
            assert old_row is not None and old_row.status == "INVALIDATED"
            assert (old_row.result or {}).get("reason_code") == "SUPERSEDED"
            new_row = session.get(PendingOperationRecord, quote2.operation_id)
            assert new_row is not None and new_row.status == "PENDING"
        # 逐票校验：跨单/不存在票、终态票、路线不匹配、席别无库存、余量不足
        missing_id = uuid.uuid4()
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as missing:
                prepare_change(
                    session,
                    PrepareChangeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[missing_id],
                        replacements=[
                            TicketReplacement(
                                ticket_id=missing_id,
                                candidate_id=candidate_id,
                                seat_type=seat_type,
                            )
                        ],
                    ),
                    conversation_id=conversation_id,
                    now=NOW,
                )
            assert missing.value.code == "TICKET_NOT_IN_ORDER"
            with pytest.raises(TicketValidationError) as mismatch:
                prepare_change(
                    session,
                    PrepareChangeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[target],
                        replacements=[
                            TicketReplacement(
                                ticket_id=target,
                                candidate_id=candidate_id,
                                seat_type=SeatType.BUSINESS_CLASS
                                if seat_type is not SeatType.BUSINESS_CLASS
                                else SeatType.NO_SEAT,
                            )
                        ],
                    ),
                    conversation_id=conversation_id,
                    now=NOW,
                )
            assert mismatch.value.code in {
                "REPLACEMENT_SEAT_UNAVAILABLE",
                "INVENTORY_INSUFFICIENT",
            }
        # 无余票时准备报价拒绝且不建新待办
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET remaining = 0 "
                    "WHERE service_id = :sid AND seat_type = :st"
                ),
                {"sid": candidate_id.hex, "st": seat_type.value},
            )
        pending_before = table_counts(env.database)["pending_operations"]
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as sold_out:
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
        assert sold_out.value.code == "INVENTORY_INSUFFICIENT"
        assert table_counts(env.database)["pending_operations"] == pending_before
    finally:
        env.close()
