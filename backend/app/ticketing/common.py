"""票务待办快照与共用辅助：有效期、唯一待办、本地库存读取与幂等编号。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.database.session import Database
from app.railway.models import SimulatedInventory, SimulatedService
from app.ticketing.errors import TicketValidationError
from app.ticketing.models import PendingOperationRecord, Ticket
from app.ticketing.schemas import PendingResult, TicketDraft

QUOTE_TTL = timedelta(minutes=10)
TerminalStatus = Literal["CANCELLED", "INVALIDATED", "EXPIRED", "FAILED"]


@dataclass(frozen=True)
class PendingSnapshot:
    operation_id: uuid.UUID
    conversation_id: uuid.UUID | None
    order_id: uuid.UUID | None
    type: str
    status: str
    targets: list[object]
    quote: dict[str, object]
    expected_revision: int
    created_at: datetime
    expires_at: datetime
    result: dict[str, object] | None


def pending_snapshot(row: PendingOperationRecord) -> PendingSnapshot:
    return PendingSnapshot(
        operation_id=row.id,
        conversation_id=row.conversation_id,
        order_id=row.order_id,
        type=row.type,
        status=row.status,
        targets=list(row.targets or []),
        quote=dict(row.quote or {}),
        expected_revision=row.expected_revision,
        created_at=to_utc(row.created_at),
        expires_at=to_utc(row.expires_at),
        result=dict(row.result) if isinstance(row.result, dict) else None,
    )


def _order_number(operation_id: uuid.UUID) -> str:
    return f"RM-{operation_id.hex[:12].upper()}"

def _local_inventory(
    session: Session, candidate_id: uuid.UUID, seat_type: str
) -> tuple[SimulatedService | None, SimulatedInventory | None]:
    service = session.get(SimulatedService, candidate_id)
    inventory = session.scalar(
        select(SimulatedInventory).where(
            SimulatedInventory.service_id == candidate_id,
            SimulatedInventory.seat_type == seat_type,
        )
    )
    return service, inventory


def _leg_key(ticket: TicketDraft) -> tuple[int, int]:
    return (ticket.segment_position, ticket.leg_position)


def _unique_legs(tickets: Sequence[TicketDraft]) -> list[TicketDraft]:
    seen: set[tuple[int, int]] = set()
    result: list[TicketDraft] = []
    for ticket in tickets:
        key = _leg_key(ticket)
        if key in seen:
            continue
        seen.add(key)
        result.append(ticket)
    return result

def load_pending_snapshot(
    database: Database,
    conversation_id: uuid.UUID,
    operation_id: uuid.UUID | None = None,
) -> PendingSnapshot | None:
    with database.session() as session:
        row: PendingOperationRecord | None = None
        if operation_id is not None:
            candidate = session.get(PendingOperationRecord, operation_id)
            if candidate is not None and candidate.conversation_id == conversation_id:
                row = candidate
        if row is None:
            row = session.scalar(
                select(PendingOperationRecord)
                .where(
                    PendingOperationRecord.conversation_id == conversation_id,
                    PendingOperationRecord.status == "PENDING",
                )
                .order_by(PendingOperationRecord.created_at.desc())
                .limit(1)
            )
        return pending_snapshot(row) if row is not None else None


def validate_replacement_ticket(
    session: Session,
    *,
    order_id: uuid.UUID,
    passenger_id: uuid.UUID,
    replaces_ticket_id: uuid.UUID,
) -> None:
    """替换关系必须指向同订单中同一乘车人的旧票（供后续退改复用）。"""

    old = session.get(Ticket, replaces_ticket_id)
    if old is None:
        raise TicketValidationError("替换票必须指向已存在的旧票")
    if old.order_id != order_id or old.passenger_id != passenger_id:
        raise TicketValidationError("替换关系必须指向同订单同一乘车人的旧票")


def mark_pending_terminal(
    database: Database,
    conversation_id: uuid.UUID,
    operation_id: uuid.UUID,
    *,
    status: TerminalStatus,
    reason_code: str,
    message: str,
    now: datetime,
) -> PendingSnapshot | None:
    now_utc = to_utc(now)
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.conversation_id != conversation_id:
            return None
        if row.status == "PENDING":
            row.status = status
            row.result = PendingResult(
                operation_id=operation_id,
                status=status,
                reason_code=reason_code,
                message=message,
                recorded_at=now_utc,
            ).model_dump(mode="json")
            session.flush()
        return pending_snapshot(row)


__all__ = [
    "QUOTE_TTL",
    "PendingSnapshot",
    "TerminalStatus",
    "_leg_key",
    "_local_inventory",
    "_order_number",
    "_unique_legs",
    "load_pending_snapshot",
    "mark_pending_terminal",
    "pending_snapshot",
    "validate_replacement_ticket",
]
