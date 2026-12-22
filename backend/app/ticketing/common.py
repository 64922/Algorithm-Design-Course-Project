"""票务待办快照与共用辅助：有效期、唯一待办、本地库存读取与幂等编号。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.database.session import Database
from app.railway.models import SimulatedInventory, SimulatedService
from app.ticketing.models import PendingOperationRecord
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

def supersede_pending_operations(
    session: Session,
    conversation_id: uuid.UUID,
    *,
    now: datetime,
) -> int:
    """同一会话新报价落库前，将旧 PENDING 统一置为 INVALIDATED（SUPERSEDED）。"""

    now_utc = to_utc(now)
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
    return len(existing)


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
    """仅对仍为 PENDING 的目标会话待办做一次条件终态写入，重复/并发调用不覆盖终态。"""

    now_utc = to_utc(now)
    result_payload = PendingResult(
        operation_id=operation_id,
        status=status,
        reason_code=reason_code,
        message=message,
        recorded_at=now_utc,
    ).model_dump(mode="json")
    with database.session() as session:
        result = session.execute(
            update(PendingOperationRecord)
            .where(
                PendingOperationRecord.id == operation_id,
                PendingOperationRecord.conversation_id == conversation_id,
                PendingOperationRecord.status == "PENDING",
            )
            .values(status=status, result=result_payload)
            .execution_options(synchronize_session=False)
        )
        row = session.get(PendingOperationRecord, operation_id, populate_existing=True)
        if row is None or row.conversation_id != conversation_id:
            return None
        if cast(CursorResult[Any], result).rowcount not in (0, 1):
            raise RuntimeError("待办终态条件更新受影响行数异常")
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
    "supersede_pending_operations",
]
