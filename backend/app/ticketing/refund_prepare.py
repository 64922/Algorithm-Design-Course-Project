"""退票报价准备：逐票校验、只读试算规则绑定、按段明细与 PENDING 待办落库。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.railway.enums import DataSource
from app.ticketing.common import QUOTE_TTL
from app.ticketing.models import PendingOperationRecord
from app.ticketing.refund_evaluation import build_refund_quote
from app.ticketing.refund_schemas import FeeItem, PrepareRefundInput
from app.ticketing.schemas import (
    BookingImpact,
    PendingResult,
    QuoteData,
    QuotePassenger,
    QuoteTicket,
)


def prepare_refund(
    session: Session,
    request: PrepareRefundInput,
    *,
    conversation_id: uuid.UUID,
    now: datetime,
) -> QuoteData:
    now_utc = to_utc(now)
    refund_quote, order = build_refund_quote(
        session,
        order_id=request.order_id,
        ticket_ids=list(request.ticket_ids),
        now=now_utc,
    )
    existing = list(
        session.scalars(
            select(PendingOperationRecord).where(
                PendingOperationRecord.conversation_id == conversation_id,
                PendingOperationRecord.status == "PENDING",
            )
        )
    )
    for old in existing:
        old.status = "INVALIDATED"
        old_message = (
            "已被新的退票报价替代，请核对新报价并确认"
            if old.type == "REFUND"
            else "已被新的购票报价替代，请核对新报价并确认"
        )
        old.result = PendingResult(
            operation_id=old.id,
            status="INVALIDATED",
            reason_code="SUPERSEDED",
            message=old_message,
            recorded_at=now_utc,
        ).model_dump(mode="json")
    if existing:
        session.flush()
    operation_id = uuid.uuid4()
    expires_at = now_utc + QUOTE_TTL
    row = PendingOperationRecord(
        id=operation_id,
        conversation_id=conversation_id,
        order_id=order.id,
        type="REFUND",
        status="PENDING",
        targets=[str(ticket_id) for ticket_id in refund_quote.impact.ticket_ids],
        quote=refund_quote.model_dump(mode="json"),
        expected_revision=1,
        created_at=now_utc,
        expires_at=expires_at,
        result=None,
    )
    session.add(row)
    session.flush()
    passengers = [
        QuotePassenger(
            passenger_id=item.passenger_id,
            display_name=item.display_name,
            position=item.position,
        )
        for item in refund_quote.passengers
    ]
    fee_items = [
        FeeItem(
            ticket_id=item.ticket_id,
            fee_fen=item.fee_fen,
            rule_version=item.rule_version,
            passenger_name=item.passenger_name,
            passenger_position=item.passenger_position,
            segment_position=item.segment_position,
            leg_position=item.leg_position,
            train_number=item.train_number,
            origin_station_name=item.origin_station_name,
            destination_station_name=item.destination_station_name,
            departure_at=item.departure_at,
            seat_type=item.seat_type,
            source=item.source,
            price_fen=item.price_fen,
            refund_amount_fen=item.refund_amount_fen,
        )
        for item in refund_quote.tickets
    ]
    quote_tickets = [
        QuoteTicket(
            passenger_id=item.passenger_id,
            passenger_name=item.passenger_name,
            segment_position=item.segment_position,
            leg_position=item.leg_position,
            train_number=item.train_number,
            train_type=item.train_type,
            origin_station_name=item.origin_station_name,
            destination_station_name=item.destination_station_name,
            origin_city=item.origin_city,
            destination_city=item.destination_city,
            departure_at=item.departure_at,
            arrival_at=item.arrival_at,
            seat_type=item.seat_type,
            price_fen=item.price_fen,
            source=item.source,
            candidate_id=item.candidate_id,
        )
        for item in refund_quote.tickets
    ]
    sources: list[DataSource] = []
    for item in refund_quote.tickets:
        if item.source not in sources:
            sources.append(item.source)
    impact = BookingImpact(
        ticket_count=len(refund_quote.tickets),
        passenger_count=len(passengers),
        local_inventory_deductions=[],
        online_snapshot_only=refund_quote.impact.online_snapshot_only,
        modifies_online_inventory=False,
        real_payment=False,
        summary=refund_quote.impact.summary,
    )
    return QuoteData(
        operation_id=operation_id,
        quote_type="REFUND",
        targets=list(refund_quote.impact.ticket_ids),
        fee_fen=refund_quote.total_fee_fen,
        difference_fen=None,
        expires_at=expires_at,
        status="PENDING",
        plan_id=order.trip_id,
        revision=None,
        option_id=None,
        passengers=passengers,
        tickets=quote_tickets,
        total_amount_fen=refund_quote.total_refund_fen,
        sources=sources,
        impact=impact,
        segment_positions=list(refund_quote.impact.segment_positions),
        order_id=order.id,
        order_number=order.order_number,
        fee_rule_version=refund_quote.rule_version,
        fee_rule_source=refund_quote.rule_source,
        refund_items=fee_items,
        refund_segments=list(refund_quote.segments),
        refund_impact=refund_quote.impact,
    )


__all__ = ["prepare_refund"]
