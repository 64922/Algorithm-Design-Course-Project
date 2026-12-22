from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from w10_ticketing_support import (
    NOW,
    TicketingEnv,
    build_ticketing_env,
    make_quote,
    table_counts,
)

from app.core.config import Settings
from app.rag.importer import import_knowledge
from app.ticketing.schemas import GetOrderDetailsData
from app.ticketing.service import confirm_booking

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


@dataclass
class RefundEnv:
    ticketing: TicketingEnv
    order: GetOrderDetailsData
    buy_conversation_id: uuid.UUID
    buy_operation_id: uuid.UUID

    @property
    def database(self):  # type: ignore[no-untyped-def]
        return self.ticketing.database

    def close(self) -> None:
        self.ticketing.close()


def seed_knowledge(database) -> None:  # type: ignore[no-untyped-def]
    summary = import_knowledge(KNOWLEDGE_DIR, database)
    assert summary.ok


def build_refund_env(
    settings: Settings,
    *,
    mode: str = "round_trip",
    passenger_count: int = 2,
    with_knowledge: bool = True,
) -> RefundEnv:
    env = build_ticketing_env(settings, mode=mode, passenger_count=passenger_count)
    if with_knowledge:
        seed_knowledge(env.database)
    quote, buy_conversation_id = make_quote(env)
    result = confirm_booking(env.database, quote.operation_id, now=NOW)
    assert result.succeeded and result.order is not None
    return RefundEnv(
        ticketing=env,
        order=result.order,
        buy_conversation_id=buy_conversation_id,
        buy_operation_id=quote.operation_id,
    )


def ticket_ids_for(
    order: GetOrderDetailsData,
    *,
    passenger_name: str | None = None,
    segment_position: int | None = None,
    leg_position: int | None = None,
) -> list[uuid.UUID]:
    matched: list[uuid.UUID] = []
    for ticket in order.tickets:
        if passenger_name is not None and ticket.passenger_name != passenger_name:
            continue
        if segment_position is not None and ticket.segment_position != segment_position:
            continue
        if leg_position is not None and ticket.leg_position != leg_position:
            continue
        matched.append(ticket.ticket_id)
    return matched


def ticket_id(
    order: GetOrderDetailsData,
    *,
    passenger_name: str,
    segment_position: int,
    leg_position: int = 1,
) -> uuid.UUID:
    matched = ticket_ids_for(
        order,
        passenger_name=passenger_name,
        segment_position=segment_position,
        leg_position=leg_position,
    )
    assert len(matched) == 1, matched
    return matched[0]


def inventory_snapshot(database) -> dict[tuple[str, str], int | None]:  # type: ignore[no-untyped-def]
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }


def counts(database) -> dict[str, int]:  # type: ignore[no-untyped-def]
    return table_counts(database)


def ticket_status_map(database) -> dict[uuid.UUID, str]:  # type: ignore[no-untyped-def]
    with database.session() as session:
        rows = list(session.execute(text("SELECT id, status FROM tickets")).all())
    result: dict[uuid.UUID, str] = {}
    for raw_id, status in rows:
        hex_value = str(raw_id).replace("-", "")
        result[uuid.UUID(hex=hex_value)] = str(status)
    return result
