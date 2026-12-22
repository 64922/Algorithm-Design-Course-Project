from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select, text
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import (
    build_refund_env,
    inventory_snapshot,
    ticket_id,
    ticket_status_map,
)

from app.core.config import Settings
from app.rag.models import KnowledgeChunk, KnowledgeDocument
from app.railway.enums import DataSource
from app.ticketing.models import PendingOperationRecord, Ticket
from app.ticketing.refund_schemas import PrepareRefundInput
from app.ticketing.schemas import TicketSnapshot
from app.ticketing.service import confirm_refund, get_order_details, prepare_refund
from app.trips import service as trips_service

CONFIRM_NOW = NOW + timedelta(minutes=1)


def _prepare(env, ids):  # type: ignore[no-untyped-def]
    conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        return prepare_refund(
            session,
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=ids),
            conversation_id=conversation_id,
            now=NOW,
        )


def _mutate_snapshot(database, target: uuid.UUID, **updates: object) -> None:  # type: ignore[no-untyped-def]
    with database.session() as session:
        row = session.get(Ticket, target)
        assert row is not None
        snapshot = TicketSnapshot.model_validate(row.snapshot)
        row.snapshot = snapshot.model_copy(update=updates).model_dump(mode="json")


def test_ticket_price_change_between_prepare_and_confirm_invalidates(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        quote = _prepare(env, [target])
        with env.database.session() as session:
            row = session.get(Ticket, target)
            assert row is not None
            row.price_fen = row.price_fen + 100
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded is False and result.status == "INVALIDATED"
        assert result.reason_code == "TICKET_CHANGED"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "INVALIDATED"
            assert row.result["reason_code"] == "TICKET_CHANGED"
    finally:
        env.close()


def test_refund_time_tier_crossing_and_rule_content_change_invalidate(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        departure = NOW + timedelta(hours=24)
        _mutate_snapshot(
            env.database,
            target,
            departure_at=departure,
            arrival_at=departure + timedelta(hours=4),
        )
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        quote = _prepare(env, [target])
        assert quote.fee_fen is not None
        # 1 秒后跨入不足 24 小时档位，费率变化需重新报价。
        result = confirm_refund(
            env.database, quote.operation_id, now=NOW + timedelta(seconds=1)
        )
        assert result.succeeded is False and result.status == "INVALIDATED"
        assert result.reason_code == "REFUND_FEE_CHANGED"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1

        # 规则原文被改动（与已核验版本哈希不一致）时确认失效，不报确定金额/不退票。
        target2 = ticket_id(env.order, passenger_name="小王", segment_position=1)
        quote2 = _prepare(env, [target2])
        with env.database.session() as session:
            doc = session.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.source_url
                    == "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"
                )
            )
            assert doc is not None
            chunk = session.scalar(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.document_id == doc.id,
                    KnowledgeChunk.position == 5,
                )
            )
            assert chunk is not None
            chunk.content = chunk.content + "（变更）"
        before_statuses2 = ticket_status_map(env.database)
        before_inventory2 = inventory_snapshot(env.database)
        result2 = confirm_refund(env.database, quote2.operation_id, now=CONFIRM_NOW)
        assert result2.succeeded is False and result2.status == "INVALIDATED"
        assert result2.reason_code == "REFUND_RULE_UNAVAILABLE"
        assert ticket_status_map(env.database) == before_statuses2
        assert inventory_snapshot(env.database) == before_inventory2
        assert table_counts(env.database)["order_events"] == 1
    finally:
        env.close()


def test_inventory_restore_condition_change_invalidates_without_ticket_change(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        target = ticket_id(env.order, passenger_name="本人", segment_position=1)
        quote = _prepare(env, [target])
        assert quote.refund_impact is not None
        restoration = quote.refund_impact.local_inventory_restorations[0]
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE simulated_inventory SET remaining = capacity "
                    "WHERE service_id = :service_id AND seat_type = :seat_type"
                ),
                {
                    "service_id": restoration.service_id.hex,
                    "seat_type": restoration.seat_type.value,
                },
            )
        before_statuses = ticket_status_map(env.database)
        before_inventory = inventory_snapshot(env.database)
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded is False and result.status == "INVALIDATED"
        assert result.reason_code == "INVENTORY_RESTORE_UNAVAILABLE"
        assert ticket_status_map(env.database) == before_statuses
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 1
    finally:
        env.close()


def test_online_source_refund_does_not_touch_inventory(settings: Settings) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        target = ticket_id(env.order, passenger_name="本人", segment_position=1)
        _mutate_snapshot(env.database, target, source=DataSource.ONLINE_JISU)
        before_inventory = inventory_snapshot(env.database)
        quote = _prepare(env, [target])
        assert quote.refund_impact is not None
        assert quote.refund_impact.online_snapshot_only is True
        assert quote.refund_impact.local_inventory_restorations == []
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded and result.order is not None
        assert result.order.status == "REFUNDED"
        assert result.order.tickets[0].source.value == "ONLINE_JISU"
        assert inventory_snapshot(env.database) == before_inventory
        assert table_counts(env.database)["order_events"] == 2
    finally:
        env.close()


def test_plan_rename_before_confirm_keeps_pending_and_plan_delete_keeps_refund_history(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        quote = _prepare(env, [target])
        with env.database.session() as session:
            trips_service.rename_trip(
                session,
                env.ticketing.plan.id,
                expected_revision=1,
                title="计划已改名",
                now=NOW,
            )
        # 修改原计划不失效退票待办（退款依据票据快照而非计划版本）。
        result = confirm_refund(env.database, quote.operation_id, now=CONFIRM_NOW)
        assert result.succeeded and result.order is not None
        assert result.order.status == "PARTIALLY_REFUNDED"
        assert result.order.trip_id == env.ticketing.plan.id
        original_ticket = next(
            item for item in result.order.tickets if item.ticket_id == target
        )
        with env.database.session() as session:
            trips_service.delete_trip(
                session, env.ticketing.plan.id, expected_revision=2
            )
        with env.database.session() as session:
            detail = get_order_details(session, env.order.order_id, now=NOW)
        assert detail is not None
        assert detail.trip_id is None
        assert detail.status == "PARTIALLY_REFUNDED"
        assert [event.event_type for event in detail.history] == [
            "BOOKING_ISSUED",
            "REFUND_SUCCEEDED",
        ]
        after_ticket = next(
            item for item in detail.tickets if item.ticket_id == target
        )
        assert after_ticket.status == "REFUNDED"
        assert after_ticket.trip_id == original_ticket.trip_id == env.ticketing.plan.id
        assert after_ticket.passenger_name == original_ticket.passenger_name
        assert after_ticket.train_number == original_ticket.train_number
        assert after_ticket.origin_station == original_ticket.origin_station
        assert after_ticket.destination_station == original_ticket.destination_station
        assert after_ticket.price_fen == original_ticket.price_fen
        assert after_ticket.issued_at == original_ticket.issued_at
        assert after_ticket.trip_title == original_ticket.trip_title
        # 删除计划后幂等重复确认仍返回同一退款结果，不新增事件/库存变化。
        counts_before = table_counts(env.database)
        inventory_before = inventory_snapshot(env.database)
        repeat = confirm_refund(
            env.database, quote.operation_id, now=CONFIRM_NOW + timedelta(minutes=1)
        )
        assert repeat.succeeded and repeat.already_succeeded
        assert repeat.order is not None and repeat.order.trip_id is None
        assert table_counts(env.database) == counts_before
        assert inventory_snapshot(env.database) == inventory_before
    finally:
        env.close()
