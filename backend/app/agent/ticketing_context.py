"""订单/票据引用作用域加载：为确定性规划与图校验提供只读订单与票面摘要。"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database.session import Database
from app.ticketing.models import Order, Ticket
from app.ticketing.schemas import TicketSnapshot

logger = logging.getLogger("railmind")


@dataclass(frozen=True)
class TicketScopeItem:
    ticket_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    passenger_id: uuid.UUID
    passenger_name: str
    passenger_position: int
    status: str
    segment_position: int
    leg_position: int
    trip_title: str
    origin_city: str
    origin_station_name: str
    destination_city: str
    destination_station_name: str
    departure_at: datetime


def load_order_scope(
    database: Database,
) -> tuple[frozenset[uuid.UUID], dict[str, uuid.UUID]]:
    try:
        with database.session() as session:
            rows = list(session.execute(select(Order.id, Order.order_number)).all())
    except SQLAlchemyError as error:
        logger.warning("读取订单引用作用域失败 error=%s", type(error).__name__)
        return frozenset(), {}
    ids: set[uuid.UUID] = set()
    references: dict[str, uuid.UUID] = {}
    for order_id, order_number in rows:
        ids.add(order_id)
        references[str(order_id)] = order_id
        if isinstance(order_number, str) and order_number.strip():
            references[order_number.strip().upper()] = order_id
    return frozenset(ids), references


def load_ticket_scope(
    database: Database,
) -> tuple[frozenset[uuid.UUID], tuple[TicketScopeItem, ...]]:
    try:
        with database.session() as session:
            rows = list(
                session.execute(
                    select(Ticket, Order.order_number)
                    .join(Order, Ticket.order_id == Order.id)
                    .order_by(
                        Ticket.order_id,
                        Ticket.status,
                        Ticket.passenger_id,
                        Ticket.issued_at,
                        Ticket.id,
                    )
                ).all()
            )
    except SQLAlchemyError as error:
        logger.warning("读取票据引用作用域失败 error=%s", type(error).__name__)
        return frozenset(), ()
    ids: set[uuid.UUID] = set()
    items: list[TicketScopeItem] = []
    for ticket, order_number in rows:
        try:
            snapshot = TicketSnapshot.model_validate(ticket.snapshot)
        except ValidationError:
            continue
        ids.add(ticket.id)
        items.append(
            TicketScopeItem(
                ticket_id=ticket.id,
                order_id=ticket.order_id,
                order_number=str(order_number),
                passenger_id=snapshot.passenger_id,
                passenger_name=snapshot.passenger_name,
                passenger_position=snapshot.passenger_position,
                status=ticket.status,
                segment_position=snapshot.segment_position,
                leg_position=snapshot.leg_position,
                trip_title=snapshot.trip_title,
                origin_city=snapshot.origin_station.city,
                origin_station_name=snapshot.origin_station.name,
                destination_city=snapshot.destination_station.city,
                destination_station_name=snapshot.destination_station.name,
                departure_at=snapshot.departure_at,
            )
        )
    items.sort(
        key=lambda item: (
            item.order_id.hex,
            item.segment_position,
            item.leg_position,
            item.passenger_position,
            item.ticket_id.hex,
        )
    )
    return frozenset(ids), tuple(items)


__all__ = ["TicketScopeItem", "load_order_scope", "load_ticket_scope"]
