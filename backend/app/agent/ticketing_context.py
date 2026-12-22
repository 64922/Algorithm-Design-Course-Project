"""订单/票据引用作用域加载：为确定性规划与图校验提供只读订单与票面摘要。"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.time import to_utc, utc_now
from app.database.session import Database
from app.railway.enums import SEAT_TYPE_ORDER, DataSource, SeatType
from app.railway.models import SimulatedService, Station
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
    candidate_id: uuid.UUID | None = None
    seat_type: str = ""
    origin_station_code: str = ""
    destination_station_code: str = ""


@dataclass(frozen=True)
class ChangeCandidateItem:
    candidate_id: uuid.UUID
    train_number: str
    origin_station_code: str
    origin_station_name: str
    origin_city: str
    destination_station_code: str
    destination_station_name: str
    destination_city: str
    departure_at: datetime
    arrival_at: datetime
    seat_type: str
    price_fen: int
    remaining: int
    source: str = DataSource.LOCAL_SIMULATED.value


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
                candidate_id=snapshot.candidate_id,
                seat_type=snapshot.seat_type.value,
                origin_station_code=snapshot.origin_station.station_code,
                destination_station_code=snapshot.destination_station.station_code,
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


def load_change_candidate_scope(
    database: Database,
    *,
    now: datetime | None = None,
) -> tuple[frozenset[uuid.UUID], tuple[ChangeCandidateItem, ...]]:
    now_utc = to_utc(now or utc_now())
    try:
        with database.session() as session:
            stations = {
                station.id: station for station in session.scalars(select(Station))
            }
            services = list(
                session.scalars(
                    select(SimulatedService)
                    .where(SimulatedService.departure_at > now_utc)
                    .order_by(
                        SimulatedService.departure_at.asc(),
                        SimulatedService.train_number.asc(),
                    )
                )
            )
            items: list[ChangeCandidateItem] = []
            for service in services:
                origin = stations.get(service.origin_station_id)
                destination = stations.get(service.destination_station_id)
                if origin is None or destination is None:
                    continue
                departure_at = to_utc(service.departure_at)
                arrival_at = to_utc(service.arrival_at)
                if arrival_at <= departure_at:
                    continue
                rows = sorted(
                    service.inventory_rows,
                    key=lambda row: SEAT_TYPE_ORDER.get(SeatType(row.seat_type), 99)
                    if row.seat_type in {item.value for item in SeatType}
                    else 99,
                )
                for inventory in rows:
                    if (
                        inventory.price_fen is None
                        or inventory.remaining is None
                        or inventory.remaining < 1
                    ):
                        continue
                    try:
                        seat_type = SeatType(inventory.seat_type)
                    except ValueError:
                        continue
                    items.append(
                        ChangeCandidateItem(
                            candidate_id=service.id,
                            train_number=service.train_number,
                            origin_station_code=origin.station_code,
                            origin_station_name=origin.name,
                            origin_city=origin.city,
                            destination_station_code=destination.station_code,
                            destination_station_name=destination.name,
                            destination_city=destination.city,
                            departure_at=departure_at,
                            arrival_at=arrival_at,
                            seat_type=seat_type.value,
                            price_fen=int(inventory.price_fen),
                            remaining=int(inventory.remaining),
                        )
                    )
                    if len(items) >= 400:
                        break
                if len(items) >= 400:
                    break
    except SQLAlchemyError as error:
        logger.warning("读取改签候选车次作用域失败 error=%s", type(error).__name__)
        return frozenset(), ()
    ids = frozenset(item.candidate_id for item in items)
    return ids, tuple(items)


__all__ = [
    "ChangeCandidateItem",
    "TicketScopeItem",
    "load_change_candidate_scope",
    "load_order_scope",
    "load_ticket_scope",
]
