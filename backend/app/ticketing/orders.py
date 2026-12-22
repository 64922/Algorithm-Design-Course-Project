"""订单读取领域用例：状态计算、只读摘要、详情与操作历史。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import cast

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc, utc_now
from app.ticketing.errors import OrderDataError, TicketValidationError
from app.ticketing.models import Order, OrderEvent, Ticket
from app.ticketing.schemas import (
    GetOrderDetailsData,
    OrderEventRecord,
    OrderStatus,
    OrderSummary,
    OrderTicketSnapshot,
    TicketSnapshot,
    TicketStatus,
)


def compute_order_status(ticket_statuses: Sequence[str]) -> OrderStatus:
    """从票据状态计算订单状态；排除 CHANGED 旧票。"""

    active = [status for status in ticket_statuses if status != "CHANGED"]
    if not active:
        return "ISSUED"
    if all(status == "REFUNDED" for status in active):
        return "REFUNDED"
    if all(status in {"REFUNDED", "COMPLETED"} for status in active):
        return "COMPLETED"
    if any(status == "REFUNDED" for status in active):
        return "PARTIALLY_REFUNDED"
    return "ISSUED"


def ticket_has_arrived(snapshot: TicketSnapshot, now: datetime) -> bool:
    return to_utc(snapshot.arrival_at) <= to_utc(now)


def load_ticket_snapshot(row: Ticket) -> TicketSnapshot:
    try:
        return TicketSnapshot.model_validate(row.snapshot)
    except ValidationError as error:
        raise OrderDataError("票据快照数据无效") from error


def _ticket_status(row: Ticket, snapshot: TicketSnapshot, now: datetime) -> TicketStatus:
    if (
        row.status == "ISSUED"
        and to_utc(row.issued_at) <= to_utc(snapshot.departure_at)
        and ticket_has_arrived(snapshot, now)
    ):
        return "COMPLETED"
    return cast(TicketStatus, row.status)


def all_order_ticket_statuses(
    session: Session, order_id: uuid.UUID, now: datetime,
) -> list[tuple[uuid.UUID, str]]:
    rows = session.scalars(
        select(Ticket).where(Ticket.order_id == order_id).execution_options(populate_existing=True)
    )
    return [
        (
            row.id,
            _ticket_status(row, load_ticket_snapshot(row), now)
            if row.status == "ISSUED" else row.status,
        )
        for row in rows
    ]


def _ticket_record(row: Ticket, now: datetime) -> OrderTicketSnapshot:
    snapshot = load_ticket_snapshot(row)
    if row.price_fen != snapshot.price_fen:
        raise OrderDataError("票据金额与快照不一致")
    if row.passenger_id != snapshot.passenger_id:
        raise OrderDataError("票据乘车人与快照不一致")
    status = _ticket_status(row, snapshot, now)
    try:
        return OrderTicketSnapshot(
            ticket_id=row.id,
            order_id=row.order_id,
            passenger_id=row.passenger_id,
            passenger_name=snapshot.passenger_name,
            passenger_position=snapshot.passenger_position,
            status=status,
            price_fen=row.price_fen,
            issued_at=to_utc(row.issued_at),
            replaces_ticket_id=row.replaces_ticket_id,
            trip_id=snapshot.trip_id,
            trip_title=snapshot.trip_title,
            segment_position=snapshot.segment_position,
            leg_position=snapshot.leg_position,
            candidate_id=snapshot.candidate_id,
            train_number=snapshot.train_number,
            train_type=snapshot.train_type,
            origin_station=snapshot.origin_station,
            destination_station=snapshot.destination_station,
            departure_at=snapshot.departure_at,
            arrival_at=snapshot.arrival_at,
            duration_minutes=snapshot.duration_minutes,
            seat_type=snapshot.seat_type,
            source=snapshot.source,
            queried_at=snapshot.queried_at,
        )
    except ValidationError as error:
        raise OrderDataError("票据状态或字段无效") from error


def _sort_tickets(records: Sequence[OrderTicketSnapshot]) -> list[OrderTicketSnapshot]:
    return sorted(
        records,
        key=lambda item: (
            item.segment_position,
            item.leg_position,
            item.passenger_position,
            item.issued_at,
            str(item.ticket_id),
        ),
    )


def _route_and_title(
    tickets: Sequence[OrderTicketSnapshot],
) -> tuple[list[str], str]:
    leg_keys: list[tuple[int, int]] = []
    first_by_leg = {}
    for ticket in _sort_tickets(tickets):
        key = (ticket.segment_position, ticket.leg_position)
        if key not in first_by_leg:
            first_by_leg[key] = ticket
            leg_keys.append(key)
    if not leg_keys:
        return [], "模拟订单"
    first = first_by_leg[leg_keys[0]]
    cities = [first.origin_station.city]
    for key in leg_keys:
        destination_city = first_by_leg[key].destination_station.city
        if not cities or cities[-1] != destination_city:
            cities.append(destination_city)
    if len(cities) >= 3 and cities[0] == cities[-1] and len(cities) == 3:
        title = f"{cities[0]} ⇄ {cities[1]}"
    else:
        title = " → ".join(cities)
    return cities, title[:200]


def _summary(order: Order, tickets: Sequence[OrderTicketSnapshot]) -> OrderSummary:
    ordered = _sort_tickets(tickets)
    active = [item for item in ordered if item.status != "CHANGED"] or ordered
    status = compute_order_status([item.status for item in active])
    route_cities, title = _route_and_title(active)
    departure_dates = [
        item.departure_at.astimezone(SHANGHAI_TZ).date() for item in active
    ]
    passengers_by_id: dict[uuid.UUID, tuple[int, str]] = {}
    for item in active:
        passengers_by_id.setdefault(
            item.passenger_id, (item.passenger_position, item.passenger_name)
        )
    passenger_names = [
        name
        for _, name in sorted(passengers_by_id.values(), key=lambda pair: pair[0])
    ]
    return OrderSummary(
        order_id=order.id,
        order_number=order.order_number,
        status=status,
        created_at=to_utc(order.created_at),
        trip_id=order.trip_id,
        title=title,
        route_cities=route_cities,
        departure_date=min(departure_dates) if departure_dates else None,
        end_date=max(departure_dates) if departure_dates else None,
        passenger_names=passenger_names,
        ticket_count=len(active),
        total_amount_fen=sum(item.price_fen for item in active),
    )


def _event_record(row: OrderEvent) -> OrderEventRecord:
    try:
        ticket_ids = [uuid.UUID(str(item)) for item in (row.ticket_ids or [])]
        return OrderEventRecord(
            event_id=row.id,
            order_id=row.order_id,
            operation_id=row.operation_id,
            event_type=row.event_type,
            ticket_ids=ticket_ids,
            amount_fen=row.amount_fen,
            created_at=to_utc(row.created_at),
        )
    except (ValidationError, ValueError, TypeError) as error:
        raise OrderDataError("订单操作历史数据无效") from error


def _tickets_for_orders(
    session: Session, order_ids: Sequence[uuid.UUID], now: datetime
) -> dict[uuid.UUID, list[OrderTicketSnapshot]]:
    grouped: dict[uuid.UUID, list[OrderTicketSnapshot]] = {
        order_id: [] for order_id in order_ids
    }
    if not order_ids:
        return grouped
    rows = list(
        session.scalars(
            select(Ticket)
            .where(Ticket.order_id.in_(order_ids))
            .order_by(Ticket.issued_at.asc(), Ticket.id.asc())
        )
    )
    for row in rows:
        grouped.setdefault(row.order_id, []).append(_ticket_record(row, now))
    return grouped


_EVENT_TYPE_ORDER = {
    "BOOKING_ISSUED": 0,
    "REFUND_SUCCEEDED": 1,
    "CHANGE_SUCCEEDED": 2,
}


def _events_for_orders(
    session: Session, order_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[OrderEventRecord]]:
    grouped: dict[uuid.UUID, list[OrderEventRecord]] = {
        order_id: [] for order_id in order_ids
    }
    if not order_ids:
        return grouped
    rows = list(
        session.scalars(
            select(OrderEvent).where(OrderEvent.order_id.in_(order_ids))
        )
    )
    rows.sort(
        key=lambda row: (
            to_utc(row.created_at),
            _EVENT_TYPE_ORDER.get(row.event_type, 9),
            row.id.hex,
        )
    )
    for row in rows:
        grouped.setdefault(row.order_id, []).append(_event_record(row))
    return grouped


def _detail(
    order: Order,
    tickets: Sequence[OrderTicketSnapshot],
    events: Sequence[OrderEventRecord],
) -> GetOrderDetailsData:
    summary = _summary(order, tickets)
    return GetOrderDetailsData(
        **summary.model_dump(mode="python"),
        tickets=_sort_tickets(tickets),
        history=list(events),
    )


def list_orders(
    session: Session,
    *,
    query: str | None = None,
    status: OrderStatus | None = None,
    departure_date: date | None = None,
    trip_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> list[OrderSummary]:
    normalized_query = query.strip().lower() if query is not None else None
    if normalized_query is not None and len(normalized_query) > 200:
        raise TicketValidationError("搜索关键词不能超过 200 个字符")
    orders = list(
        session.scalars(
            select(Order).order_by(Order.created_at.desc(), Order.id.desc())
        )
    )
    tickets_map = _tickets_for_orders(session, [item.id for item in orders], now or utc_now())
    items: list[OrderSummary] = []
    for order in orders:
        tickets = tickets_map.get(order.id, [])
        summary = _summary(order, tickets)
        if status is not None and summary.status != status:
            continue
        if departure_date is not None and summary.departure_date != departure_date:
            continue
        if trip_id is not None and order.trip_id != trip_id:
            continue
        if normalized_query:
            haystack = [
                summary.order_number,
                summary.title,
                *summary.route_cities,
                *summary.passenger_names,
                *(ticket.trip_title for ticket in tickets),
            ]
            if not any(normalized_query in str(value).lower() for value in haystack):
                continue
        items.append(summary)
    return items


def get_order_details(
    session: Session, order_id: uuid.UUID, *, now: datetime | None = None
) -> GetOrderDetailsData | None:
    order = session.get(Order, order_id)
    if order is None:
        return None
    tickets_map = _tickets_for_orders(session, [order.id], now or utc_now())
    events_map = _events_for_orders(session, [order.id])
    return _detail(order, tickets_map.get(order.id, []), events_map.get(order.id, []))


def list_order_events(
    session: Session, order_id: uuid.UUID
) -> list[OrderEventRecord] | None:
    if session.get(Order, order_id) is None:
        return None
    events_map = _events_for_orders(session, [order_id])
    return events_map.get(order_id, [])


__all__ = [
    "all_order_ticket_statuses",
    "compute_order_status",
    "get_order_details",
    "list_order_events",
    "list_orders",
    "load_ticket_snapshot",
    "ticket_has_arrived",
]
