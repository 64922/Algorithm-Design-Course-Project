"""改签报价准备：逐票复核替代对象、规则绑定、新旧库存与 PENDING 待办落库。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.railway.enums import DataSource
from app.ticketing.change_quote import build_change_quote
from app.ticketing.change_schemas import PrepareChangeInput
from app.ticketing.common import QUOTE_TTL
from app.ticketing.models import PendingOperationRecord
from app.ticketing.schemas import (
    PendingResult,
    QuoteData,
    QuotePassenger,
    QuoteTicket,
)


def prepare_change(
    session: Session,
    request: PrepareChangeInput,
    *,
    conversation_id: uuid.UUID,
    now: datetime,
) -> QuoteData:
    now_utc = to_utc(now)
    change_quote, order = build_change_quote(
        session,
        order_id=request.order_id,
        ticket_ids=list(request.ticket_ids),
        replacements=list(request.replacements),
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
        old_message = {
            "REFUND": "已被新的退票报价替代，请核对新报价并确认",
            "CHANGE": "已被新的改签报价替代，请核对新报价并确认",
        }.get(old.type, "已被新的购票报价替代，请核对新报价并确认")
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
        type="CHANGE",
        status="PENDING",
        targets=[str(item.ticket_id) for item in change_quote.tickets],
        quote=change_quote.model_dump(mode="json"),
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
        for item in change_quote.passengers
    ]
    quote_tickets = [
        QuoteTicket(
            passenger_id=item.passenger_id,
            passenger_name=item.passenger_name,
            segment_position=item.segment_position,
            leg_position=item.leg_position,
            train_number=item.new_train_number,
            train_type=item.new_train_type,
            origin_station_name=item.new_origin_station.name,
            destination_station_name=item.new_destination_station.name,
            origin_city=item.new_origin_station.city,
            destination_city=item.new_destination_station.city,
            departure_at=item.new_departure_at,
            arrival_at=item.new_arrival_at,
            seat_type=item.new_seat_type,
            price_fen=item.new_price_fen,
            source=item.new_source,
            candidate_id=item.new_candidate_id,
        )
        for item in change_quote.tickets
    ]
    sources: list[DataSource] = []
    for item in change_quote.tickets:
        if item.new_source not in sources:
            sources.append(item.new_source)
    return QuoteData(
        operation_id=operation_id,
        quote_type="CHANGE",
        targets=list(change_quote.impact.ticket_ids),
        fee_fen=change_quote.total_fee_fen,
        difference_fen=change_quote.total_settlement_fen,
        expires_at=expires_at,
        status="PENDING",
        plan_id=order.trip_id,
        revision=None,
        option_id=None,
        passengers=passengers,
        tickets=quote_tickets,
        total_amount_fen=abs(change_quote.total_settlement_fen),
        sources=sources,
        impact=None,
        segment_positions=list(change_quote.impact.segment_positions),
        order_id=order.id,
        order_number=order.order_number,
        fee_rule_version=change_quote.rule_version,
        fee_rule_source=change_quote.rule_source,
        change_items=list(change_quote.tickets),
        change_impact=change_quote.impact,
    )


__all__ = ["prepare_change"]
