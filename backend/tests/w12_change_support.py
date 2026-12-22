from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from w10_ticketing_support import (
    NOW,
    TicketingEnv,
    build_ticketing_env,
    make_quote,
)
from w11_refund_support import seed_knowledge

from app.core.config import Settings
from app.core.time import to_utc
from app.railway.enums import SeatType
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.ticketing.models import Ticket
from app.ticketing.schemas import GetOrderDetailsData, TicketSnapshot
from app.ticketing.service import confirm_booking

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


@dataclass
class ChangeEnv:
    ticketing: TicketingEnv
    order: GetOrderDetailsData
    buy_conversation_id: uuid.UUID
    buy_operation_id: uuid.UUID

    @property
    def database(self):  # type: ignore[no-untyped-def]
        return self.ticketing.database

    def close(self) -> None:
        self.ticketing.close()


def build_change_env(
    settings: Settings,
    *,
    mode: str = "round_trip",
    passenger_count: int = 2,
    with_knowledge: bool = True,
) -> ChangeEnv:
    env = build_ticketing_env(settings, mode=mode, passenger_count=passenger_count)
    if with_knowledge:
        seed_knowledge(env.database)
    quote, buy_conversation_id = make_quote(env)
    result = confirm_booking(env.database, quote.operation_id, now=NOW)
    assert result.succeeded and result.order is not None
    return ChangeEnv(
        ticketing=env,
        order=result.order,
        buy_conversation_id=buy_conversation_id,
        buy_operation_id=quote.operation_id,
    )


def order_ticket(
    order: GetOrderDetailsData,
    *,
    passenger_name: str,
    segment_position: int,
    leg_position: int = 1,
) -> uuid.UUID:
    matched = [
        item.ticket_id
        for item in order.tickets
        if item.passenger_name == passenger_name
        and item.segment_position == segment_position
        and item.leg_position == leg_position
    ]
    assert len(matched) == 1, matched
    return matched[0]


def ticket_snapshot(database, ticket_id: uuid.UUID) -> TicketSnapshot:  # type: ignore[no-untyped-def]
    with database.session() as session:
        row = session.get(Ticket, ticket_id)
        assert row is not None
        return TicketSnapshot.model_validate(row.snapshot)


def pick_replacement(
    database,  # type: ignore[no-untyped-def]
    ticket_id: uuid.UUID,
    *,
    seat_type: SeatType | None = None,
    train_number: str | None = None,
    exclude_candidate_id: uuid.UUID | None = None,
    prefer_lower_price_than: int | None = None,
    prefer_higher_price_than: int | None = None,
    after_departure: bool = False,
    offset: int = 0,
) -> tuple[uuid.UUID, SeatType, int, str]:
    snapshot = ticket_snapshot(database, ticket_id)
    with database.session() as session:
        origin = session.scalar(
            select(Station).where(Station.station_code == snapshot.origin_station.station_code)
        )
        destination = session.scalar(
            select(Station).where(
                Station.station_code == snapshot.destination_station.station_code
            )
        )
        assert origin is not None and destination is not None
        services = list(
            session.scalars(
                select(SimulatedService)
                .where(
                    SimulatedService.origin_station_id == origin.id,
                    SimulatedService.destination_station_id == destination.id,
                )
                .order_by(
                    SimulatedService.departure_at.asc(), SimulatedService.train_number.asc()
                )
            )
        )
        options: list[tuple[uuid.UUID, SeatType, int, str]] = []
        for service in services:
            if exclude_candidate_id is not None and service.id == exclude_candidate_id:
                continue
            if train_number is not None and service.train_number != train_number:
                continue
            if (
                not after_departure
                and to_utc(service.departure_at) <= to_utc(snapshot.departure_at)
            ):
                continue
            for inventory in service.inventory_rows:
                if inventory.remaining is None or inventory.remaining < 1:
                    continue
                if inventory.price_fen is None:
                    continue
                try:
                    inv_seat = SeatType(inventory.seat_type)
                except ValueError:
                    continue
                if seat_type is not None and inv_seat is not seat_type:
                    continue
                if (
                    inv_seat is snapshot.seat_type
                    and service.id == snapshot.candidate_id
                ):
                    continue
                if (
                    exclude_candidate_id is not None
                    and inv_seat is snapshot.seat_type
                    and service.id == snapshot.candidate_id
                ):
                    continue
                if (
                    prefer_lower_price_than is not None
                    and inventory.price_fen >= prefer_lower_price_than
                ):
                    continue
                if (
                    prefer_higher_price_than is not None
                    and inventory.price_fen <= prefer_higher_price_than
                ):
                    continue
                options.append(
                    (service.id, inv_seat, int(inventory.price_fen), service.train_number)
                )
    assert options, (ticket_id, seat_type, train_number)
    return options[offset % len(options)]


def inventory_remaining(database, service_id: uuid.UUID, seat_type: str) -> int | None:  # type: ignore[no-untyped-def]
    with database.session() as session:
        row = session.scalar(
            select(SimulatedInventory).where(
                SimulatedInventory.service_id == service_id,
                SimulatedInventory.seat_type == seat_type,
            )
        )
        assert row is not None
        return row.remaining


def set_candidate_price(database, service_id: uuid.UUID, seat_type: str, price_fen: int) -> None:  # type: ignore[no-untyped-def]
    with database.session() as session:
        row = session.scalar(
            select(SimulatedInventory).where(
                SimulatedInventory.service_id == service_id,
                SimulatedInventory.seat_type == seat_type,
            )
        )
        assert row is not None
        row.price_fen = price_fen


def set_candidate_remaining(
    database, service_id: uuid.UUID, seat_type: str, remaining: int | None  # type: ignore[no-untyped-def]
) -> None:
    with database.session() as session:
        row = session.scalar(
            select(SimulatedInventory).where(
                SimulatedInventory.service_id == service_id,
                SimulatedInventory.seat_type == seat_type,
            )
        )
        assert row is not None
        row.remaining = remaining


__all__ = [
    "KNOWLEDGE_DIR",
    "ChangeEnv",
    "build_change_env",
    "inventory_remaining",
    "order_ticket",
    "pick_replacement",
    "set_candidate_price",
    "set_candidate_remaining",
    "ticket_snapshot",
]
