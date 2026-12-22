from __future__ import annotations

import math
import uuid
from datetime import UTC

import pytest
from sqlalchemy import text
from w10_ticketing_support import NOW, create_conversation, table_counts
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
    ticket_snapshot,
)

from app.core.config import Settings
from app.ticketing import service as ticketing_service
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.errors import QuoteConditionError, TicketValidationError
from app.ticketing.refund_schemas import PrepareRefundInput


def _request(
    order_id: uuid.UUID,
    pairs: list[tuple[uuid.UUID, uuid.UUID, object]],
) -> PrepareChangeInput:
    ticket_ids = [item[0] for item in pairs]
    return PrepareChangeInput(
        order_id=order_id,
        ticket_ids=ticket_ids,
        replacements=[
            TicketReplacement(
                ticket_id=ticket_id,
                candidate_id=candidate_id,
                seat_type=seat_type,
            )
            for ticket_id, candidate_id, seat_type in pairs
        ],
    )


def test_prepare_change_route_mismatch_same_ticket_terminal_and_multi_ticket(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        wang_ret = order_ticket(env.order, passenger_name="小王", segment_position=2)
        self_ret = order_ticket(env.order, passenger_name="本人", segment_position=2)
        wang_out = order_ticket(env.order, passenger_name="小王", segment_position=1)
        wang_snap = ticket_snapshot(env.database, wang_ret)
        # 同区间外（出发地到目的地不同的另一段）替代车次路线不匹配
        out_candidate, out_seat, _, _ = pick_replacement(env.database, wang_out)
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as route:
                ticketing_service.prepare_change(
                    session,
                    _request(env.order.order_id, [(wang_ret, out_candidate, out_seat)]),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        assert route.value.code == "REPLACEMENT_ROUTE_MISMATCH"
        # 与原票相同车次席别无需改签
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as same:
                ticketing_service.prepare_change(
                    session,
                    _request(
                        env.order.order_id,
                        [(wang_ret, wang_snap.candidate_id, wang_snap.seat_type)],
                    ),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        assert same.value.code == "CHANGE_NO_DIFFERENCE"
        # 两个不同乘客同段逐票替换到不同候选与席别
        c1, s1, _, _ = pick_replacement(env.database, wang_ret, offset=0)
        c2, s2, _, _ = pick_replacement(env.database, self_ret, offset=1)
        with env.database.session() as session:
            quote = ticketing_service.prepare_change(
                session,
                _request(
                    env.order.order_id,
                    [(wang_ret, c1, s1), (self_ret, c2, s2)],
                ),
                conversation_id=create_conversation(env.database),
                now=NOW,
            )
        assert quote.change_impact is not None
        assert quote.change_impact.ticket_count == 2
        assert quote.change_impact.passenger_count == 2
        assert quote.change_impact.local_inventory_deductions
        assert quote.change_impact.local_inventory_restorations
        assert len(quote.change_items) == 2
        # 先退掉一张票后，该票不可改签
        with env.database.session() as session:
            refund = ticketing_service.prepare_refund(
                session,
                PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[wang_out]),
                conversation_id=create_conversation(env.database),
                now=NOW,
            )
        refunded = ticketing_service.confirm_refund(
            env.database, refund.operation_id, now=NOW
        )
        assert refunded.succeeded
        candidate, seat, _, _ = pick_replacement(env.database, wang_ret)
        with env.database.session() as session:
            with pytest.raises(TicketValidationError) as terminal:
                ticketing_service.prepare_change(
                    session,
                    _request(env.order.order_id, [(wang_out, candidate, seat)]),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
        assert terminal.value.code == "TICKET_NOT_CHANGEABLE"
    finally:
        env.close()


def test_transfer_segment_change_checks_connection_and_itinerary_time(
    settings: Settings,
) -> None:
    env = build_change_env(settings, mode="transfer", passenger_count=1)
    try:
        detail = env.order
        segment_tickets = [
            item for item in detail.tickets if item.segment_position == 1
        ]
        assert len(segment_tickets) == 2
        leg1 = next(item for item in segment_tickets if item.leg_position == 1)
        leg2 = next(item for item in segment_tickets if item.leg_position == 2)
        with env.database.session() as session:
            candidates = ticketing_service.list_change_candidates(
                session,
                order_id=detail.order_id,
                ticket_id=leg1.ticket_id,
                now=NOW,
            ).items
        assert candidates
        leg2_departure = leg2.departure_at.astimezone(UTC)
        valid_candidate = None
        invalid_candidate = None
        for candidate in candidates:
            new_arrival = candidate.arrival_at.astimezone(UTC)
            wait_minutes = (leg2_departure - new_arrival).total_seconds() / 60
            if 30 <= wait_minutes <= 180:
                valid_candidate = candidate
                break
            invalid_candidate = candidate
        if valid_candidate is not None:
            with env.database.session() as session:
                quote = ticketing_service.prepare_change(
                    session,
                    _request(
                        detail.order_id,
                        [
                            (
                                leg1.ticket_id,
                                valid_candidate.candidate_id,
                                valid_candidate.seat_type,
                            )
                        ],
                    ),
                    conversation_id=create_conversation(env.database),
                    now=NOW,
                )
            result = ticketing_service.confirm_change(
                env.database, quote.operation_id, now=NOW
            )
            assert result.succeeded and result.order is not None
            new_leg1 = next(
                item
                for item in result.order.tickets
                if item.replaces_ticket_id == leg1.ticket_id
            )
            wait_minutes = (
                leg2_departure - new_leg1.arrival_at.astimezone(UTC)
            ).total_seconds() / 60
            assert 30 <= wait_minutes <= 180
        else:
            assert invalid_candidate is not None
            with env.database.session() as session:
                with pytest.raises(QuoteConditionError) as invalid:
                    ticketing_service.prepare_change(
                        session,
                        _request(
                            detail.order_id,
                            [
                                (
                                    leg1.ticket_id,
                                    invalid_candidate.candidate_id,
                                    invalid_candidate.seat_type,
                                )
                            ],
                        ),
                        conversation_id=create_conversation(env.database),
                        now=NOW,
                    )
            assert invalid.value.code in {
                "TRANSFER_CONNECTION_INVALID",
                "ITINERARY_TIME_INVALID",
            }
    finally:
        env.close()


def test_change_pending_survives_plan_rename_and_history_after_plan_delete(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        conversation_id = create_conversation(env.database)
        with env.database.session() as session:
            quote = ticketing_service.prepare_change(
                session,
                _request(env.order.order_id, [(target, candidate_id, seat_type)]),
                conversation_id=conversation_id,
                now=NOW,
            )
        with env.database.session() as session:
            session.execute(
                text(
                    "UPDATE trips SET title = '改名后的计划', revision = revision + 1 "
                    "WHERE id = :id"
                ),
                {"id": env.ticketing.plan.id.hex},
            )
        result = ticketing_service.confirm_change(
            env.database, quote.operation_id, now=NOW
        )
        assert result.succeeded and result.order is not None
        new_ticket = next(
            item
            for item in result.order.tickets
            if item.replaces_ticket_id == target
        )
        assert new_ticket.trip_title == "武汉至上海往返"
        with env.database.session() as session:
            session.execute(
                text("DELETE FROM trips WHERE id = :id"),
                {"id": env.ticketing.plan.id.hex},
            )
        with env.database.session() as session:
            detail = ticketing_service.get_order_details(session, env.order.order_id, now=NOW)
        assert detail is not None
        assert detail.trip_id is None
        old_row = next(item for item in detail.tickets if item.ticket_id == target)
        assert old_row.status == "CHANGED"
        new_row = next(
            item for item in detail.tickets if item.replaces_ticket_id == target
        )
        assert new_row.status == "ISSUED"
        assert [item.event_type for item in detail.history] == [
            "BOOKING_ISSUED",
            "CHANGE_SUCCEEDED",
        ]
        # 原计划删除后重复确认仍幂等不重放
        repeat = ticketing_service.confirm_change(
            env.database, quote.operation_id, now=NOW
        )
        assert repeat.succeeded and repeat.already_succeeded
        assert table_counts(env.database)["tickets"] == 5
        assert math.isfinite(new_row.price_fen)
    finally:
        env.close()
