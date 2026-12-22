from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from w10_ticketing_support import (
    NOW,
    create_conversation,
    make_quote,
)
from w11_refund_support import (
    build_refund_env,
    counts,
    inventory_snapshot,
    ticket_id,
    ticket_ids_for,
    ticket_status_map,
)

from app.core.config import Settings
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.ticketing.errors import (
    OrderNotFoundError,
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.models import PendingOperationRecord, Ticket
from app.ticketing.refund_rules import (
    RULE_VERSION,
    RefundFeeRule,
    assess_refund_fee,
    load_verified_refund_rule,
)
from app.ticketing.refund_schemas import (
    EstimateFeeInput,
    PrepareRefundInput,
    RefundQuote,
)
from app.ticketing.service import (
    confirm_booking,
    estimate_fee,
    prepare_refund,
)


def test_verified_refund_rule_binding_tiers_rounding_minimum_and_boundaries(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        with env.database.session() as session:
            resolution = load_verified_refund_rule(session, NOW)
        assert resolution.rule is not None
        rule: RefundFeeRule = resolution.rule
        assert rule.version == RULE_VERSION
        assert rule.version == "12306-window-refund@2026-12-20#qa-5"
        assert "售票窗口退票" in rule.source_label
        assert "2026-12-20" in rule.source_label
        assert "问答 5" in rule.source_label

        cases = [
            (timedelta(days=9), 37100, 0, 37100, "FREE"),
            (timedelta(days=8), 37100, 0, 37100, "FREE"),
            (timedelta(days=6), 37100, 1850, 35250, "GE_48H"),
            (timedelta(hours=48), 37100, 1850, 35250, "GE_48H"),
            (timedelta(hours=30), 37100, 3700, 33400, "GE_24H"),
            (timedelta(hours=24), 37100, 3700, 33400, "GE_24H"),
            (timedelta(hours=10), 37100, 7400, 29700, "LT_24H"),
            (timedelta(days=6), 12345, 600, 11745, "GE_48H"),
            (timedelta(hours=30), 12345, 1250, 11095, "GE_24H"),
            (timedelta(hours=10), 12345, 2450, 9895, "LT_24H"),
            (timedelta(hours=10), 500, 200, 300, "LT_24H"),
        ]
        for delta, price, expected_fee, expected_refund, tier in cases:
            assessed = assess_refund_fee(
                price_fen=price,
                departure_at=NOW + delta,
                now=NOW,
                rule=rule,
            )
            assert assessed.eligible is True, (delta, price)
            assert assessed.fee_fen == expected_fee, (delta, price)
            assert assessed.refund_amount_fen == expected_refund, (delta, price)
            assert assessed.rule_version == RULE_VERSION
            assert assessed.tier_key == tier

        departed = assess_refund_fee(
            price_fen=37100, departure_at=NOW, now=NOW, rule=rule
        )
        assert departed.eligible is False
        assert departed.fee_fen is None and departed.refund_amount_fen is None
        assert departed.reason_code == "AFTER_DEPARTURE"

        replaced = assess_refund_fee(
            price_fen=37100,
            departure_at=NOW + timedelta(days=6),
            now=NOW,
            rule=rule,
            replaced=True,
        )
        assert replaced.eligible is False
        assert replaced.fee_fen is None and replaced.refund_amount_fen is None
        assert replaced.reason_code == "CONDITIONS_INCOMPLETE"
    finally:
        env.close()


def test_estimate_fee_read_only_breakdown_and_impact(settings: Settings) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        before_counts = counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        one_ticket = ticket_id(
            env.order, passenger_name="小王", segment_position=2
        )
        with env.database.session() as session:
            data = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[one_ticket],
                    action="REFUND",
                ),
                now=NOW,
            )
        assert data.action == "REFUND"
        assert data.order_id == env.order.order_id
        assert len(data.items) == 1
        item = data.items[0]
        assert item.ticket_id == one_ticket
        assert item.fee_fen is not None and item.refund_amount_fen is not None
        assert item.fee_fen + item.refund_amount_fen == item.price_fen
        assert item.rule_version == RULE_VERSION
        assert data.total_fee_fen == item.fee_fen
        assert data.total_refund_fen == item.refund_amount_fen
        assert data.fee_rule_version == RULE_VERSION
        assert data.fee_rule_source and "2026-12-20" in data.fee_rule_source
        assert data.reason_code is None
        assert len(data.segments) == 1
        assert data.segments[0].segment_position == 2
        assert data.segments[0].ticket_count == 1
        assert data.segments[0].total_fee_fen == item.fee_fen
        assert data.impact is not None
        assert data.impact.ticket_count == 1
        assert data.impact.order_status_before == "ISSUED"
        assert data.impact.order_status_after == "PARTIALLY_REFUNDED"
        assert len(data.impact.local_inventory_restorations) == 1
        assert data.impact.local_inventory_restorations[0].restore_count == 1
        assert data.impact.modifies_online_inventory is False
        assert counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses

        both_returns = ticket_ids_for(env.order, segment_position=2)
        with env.database.session() as session:
            pair = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=both_returns,
                    action="REFUND",
                ),
                now=NOW,
            )
        assert len(pair.items) == 2
        assert pair.total_fee_fen == sum(item.fee_fen or 0 for item in pair.items)
        assert pair.impact is not None
        assert pair.impact.ticket_count == 2
        assert pair.impact.local_inventory_restorations[0].restore_count == 2
        assert counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()


def test_estimate_fee_validation_status_change_and_unknown_rule(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        one_ticket = ticket_id(env.order, passenger_name="小王", segment_position=2)
        with env.database.session() as session:
            with pytest.raises(OrderNotFoundError) as absent:
                estimate_fee(
                    session,
                    EstimateFeeInput(
                        order_id=uuid.uuid4(),
                        ticket_ids=[one_ticket],
                        action="REFUND",
                    ),
                    now=NOW,
                )
            assert absent.value.code == "NO_RESULT"
            with pytest.raises(TicketValidationError) as cross:
                estimate_fee(
                    session,
                    EstimateFeeInput(
                        order_id=env.order.order_id,
                        ticket_ids=[uuid.uuid4()],
                        action="REFUND",
                    ),
                    now=NOW,
                )
            assert cross.value.code == "TICKET_NOT_IN_ORDER"
            change_estimate = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[one_ticket],
                    action="CHANGE",
                    replacement_id=uuid.uuid4(),
                ),
                now=NOW,
            )
            assert change_estimate.action == "CHANGE"
            assert change_estimate.items[0].reason_code == "REPLACEMENT_NOT_FOUND"
            assert change_estimate.total_fee_fen is None

        with env.database.session() as session:
            row = session.get(Ticket, one_ticket)
            assert row is not None
            row.status = "REFUNDED"
        with env.database.session() as session:
            refunded = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[one_ticket],
                    action="REFUND",
                ),
                now=NOW,
            )
        assert refunded.items[0].fee_fen is None
        assert refunded.items[0].refund_amount_fen is None
        assert refunded.items[0].reason_code == "TICKET_NOT_REFUNDABLE"
        assert refunded.total_fee_fen is None and refunded.total_refund_fen is None
        assert refunded.reason_code == "TICKET_NOT_REFUNDABLE"
        assert refunded.impact is None
    finally:
        env.close()


def test_estimate_and_prepare_without_verified_rule_report_unknown_and_refuse(
    settings: Settings,
) -> None:
    missing = build_refund_env(
        settings, mode="one_way", passenger_count=1, with_knowledge=False
    )
    try:
        target = ticket_id(missing.order, passenger_name="本人", segment_position=1)
        before = counts(missing.database)
        before_inventory = inventory_snapshot(missing.database)
        with missing.database.session() as session:
            unknown = estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=missing.order.order_id,
                    ticket_ids=[target],
                    action="REFUND",
                ),
                now=NOW,
            )
        assert unknown.items[0].fee_fen is None
        assert unknown.items[0].rule_version is None
        assert unknown.total_fee_fen is None
        assert unknown.total_refund_fen is None
        assert unknown.reason_code == "REFUND_RULE_UNAVAILABLE"
        assert unknown.fee_rule_version is None
        assert counts(missing.database) == before
        assert inventory_snapshot(missing.database) == before_inventory
        with missing.database.session() as session:
            with pytest.raises(QuoteConditionError) as no_rule:
                prepare_refund(
                    session,
                    PrepareRefundInput(
                        order_id=missing.order.order_id,
                        ticket_ids=[target],
                    ),
                    conversation_id=create_conversation(missing.database),
                    now=NOW,
                )
        assert no_rule.value.code == "REFUND_RULE_UNAVAILABLE"
        assert counts(missing.database)["pending_operations"] == 1
        assert inventory_snapshot(missing.database) == before_inventory
    finally:
        missing.close()


def test_prepare_refund_validation_breakdown_pending_and_supersede(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        with pytest.raises(ValidationError):
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[])
        with pytest.raises(ValidationError):
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[target, target])
        with pytest.raises(OrderNotFoundError):
            with env.database.session() as session:
                prepare_refund(
                    session,
                    PrepareRefundInput(order_id=uuid.uuid4(), ticket_ids=[target]),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        before_counts = counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        conversation_id = create_conversation(env.database)
        with env.database.session() as session:
            quote = prepare_refund(
                session,
                PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[target]),
                conversation_id=conversation_id,
                now=NOW,
            )
        assert quote.quote_type == "REFUND"
        assert quote.status == "PENDING"
        assert quote.targets == [target]
        target_price = next(
            item.price_fen for item in env.order.tickets if item.ticket_id == target
        )
        assert quote.fee_fen is not None and quote.total_amount_fen is not None
        assert quote.fee_fen + quote.total_amount_fen == target_price
        assert quote.expires_at == NOW + timedelta(minutes=10)
        assert quote.order_id == env.order.order_id
        assert quote.fee_rule_version == RULE_VERSION
        assert quote.fee_rule_source and "2026-12-20" in quote.fee_rule_source
        assert len(quote.refund_items) == 1
        assert quote.refund_items[0].ticket_id == target
        assert len(quote.refund_segments) == 1
        assert quote.refund_segments[0].segment_position == 2
        assert quote.refund_segments[0].ticket_count == 1
        assert quote.refund_impact is not None
        assert quote.refund_impact.order_status_after == "PARTIALLY_REFUNDED"
        assert quote.refund_impact.local_inventory_restorations[0].restore_count == 1
        assert quote.impact is not None and quote.impact.summary == quote.refund_impact.summary
        assert [item.display_name for item in quote.passengers] == ["小王"]
        assert len(quote.tickets) == 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            assert row.type == "REFUND" and row.status == "PENDING"
            assert row.order_id == env.order.order_id
            assert row.conversation_id == conversation_id
            assert row.expected_revision == 1
            assert row.targets == [str(target)]
            stored = RefundQuote.model_validate(row.quote)
            assert stored.total_fee_fen == quote.fee_fen
            assert row.result is None
        after_counts = counts(env.database)
        assert after_counts["pending_operations"] == before_counts["pending_operations"] + 1
        assert after_counts["orders"] == before_counts["orders"]
        assert after_counts["tickets"] == before_counts["tickets"]
        assert after_counts["order_events"] == before_counts["order_events"]
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses

        second_target = ticket_id(env.order, passenger_name="小王", segment_position=1)
        with env.database.session() as session:
            second = prepare_refund(
                session,
                PrepareRefundInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target, second_target],
                ),
                conversation_id=conversation_id,
                now=NOW,
            )
        assert len(second.refund_segments) == 2
        assert len(second.refund_items) == 2
        assert second.refund_impact is not None
        assert second.refund_impact.ticket_count == 2
        with env.database.session() as session:
            old = session.get(PendingOperationRecord, quote.operation_id)
            new = session.get(PendingOperationRecord, second.operation_id)
            assert old is not None and old.status == "INVALIDATED"
            assert old.result["reason_code"] == "SUPERSEDED"
            assert new is not None and new.status == "PENDING"
            pending_count = session.scalar(
                select(func.count())
                .select_from(PendingOperationRecord)
                .where(
                    PendingOperationRecord.conversation_id == conversation_id,
                    PendingOperationRecord.status == "PENDING",
                )
            )
            assert pending_count == 1
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses

        # 跨订单票据与终态票均被拒绝，且不新建待办。
        extra_quote, _ = make_quote(env.ticketing)
        extra = confirm_booking(env.database, extra_quote.operation_id, now=NOW)
        assert extra.succeeded and extra.order is not None
        other_ticket = extra.order.tickets[0].ticket_id
        pending_before = counts(env.database)["pending_operations"]
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as cross:
                prepare_refund(
                    session,
                    PrepareRefundInput(
                        order_id=env.order.order_id, ticket_ids=[other_ticket]
                    ),
                    conversation_id=conversation_id,
                    now=NOW,
                )
            assert cross.value.code == "TICKET_NOT_IN_ORDER"
        with env.database.session() as session:
            row = session.get(Ticket, target)
            assert row is not None
            row.status = "REFUNDED"
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as terminal:
                prepare_refund(
                    session,
                    PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[target]),
                    conversation_id=conversation_id,
                    now=NOW,
                )
            assert terminal.value.code == "TICKET_NOT_REFUNDABLE"
        assert counts(env.database)["pending_operations"] == pending_before
    finally:
        env.close()


def test_refund_rule_unavailable_when_missing_disabled_unverified_or_content_changed(
    settings: Settings,
) -> None:
    missing_env = build_refund_env(
        settings, mode="one_way", passenger_count=1, with_knowledge=False
    )
    try:
        with missing_env.database.session() as session:
            resolution = load_verified_refund_rule(session, NOW)
        assert resolution.rule is None
        assert resolution.reason_code == "REFUND_RULE_UNAVAILABLE"
        assert "未核验" in (resolution.message or "") or "不可用" in (resolution.message or "")
    finally:
        missing_env.close()

    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        with env.database.session() as session:
            doc = session.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.source_url
                    == "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"
                )
            )
            assert doc is not None
            doc.enabled = False
        with env.database.session() as session:
            resolution = load_verified_refund_rule(session, NOW)
        assert resolution.rule is None
        assert resolution.reason_code == "REFUND_RULE_UNAVAILABLE"

        with env.database.session() as session:
            doc = session.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.version == "2026-12-20"
                )
            )
            assert doc is not None
            doc.enabled = True
            doc.verified_at = None
        with env.database.session() as session:
            assert load_verified_refund_rule(session, NOW).rule is None

        with env.database.session() as session:
            doc = session.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.source_url
                    == "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"
                )
            )
            assert doc is not None
            doc.verified_at = NOW.date()
            chunk = session.scalar(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.document_id == doc.id,
                    KnowledgeChunk.position == 5,
                )
            )
            assert chunk is not None
            chunk.content = chunk.content + "（篡改）"
        with env.database.session() as session:
            resolution = load_verified_refund_rule(session, NOW)
        assert resolution.rule is None
        assert resolution.reason_code == "REFUND_RULE_UNAVAILABLE"
    finally:
        env.close()
