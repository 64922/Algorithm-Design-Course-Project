"""退票领域共用：目标票据解析、费用试算、分段/影响与本地库存返还校验。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.railway.enums import DataSource
from app.ticketing.common import _local_inventory
from app.ticketing.errors import (
    OrderDataError,
    OrderNotFoundError,
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.models import Order, Ticket
from app.ticketing.orders import compute_order_status, effective_ticket_status
from app.ticketing.refund_schemas import (
    FeeItem,
    InventoryRestoration,
)
from app.ticketing.schemas import OrderStatus, TicketSnapshot

_ORDER_STATUS_LABELS = {
    "ISSUED": "已出票",
    "PARTIALLY_REFUNDED": "部分退票",
    "REFUNDED": "已退票",
    "COMPLETED": "已完成",
}


@dataclass(frozen=True)
class ResolvedTicket:
    row: Ticket
    snapshot: TicketSnapshot


def money_text(fen: int | None) -> str:
    if fen is None:
        return "待核实"
    return f"¥{fen / 100:.2f}"


def order_status_label(status: str) -> str:
    return _ORDER_STATUS_LABELS.get(status, status)


def load_ticket_snapshot(row: Ticket) -> TicketSnapshot:
    try:
        return TicketSnapshot.model_validate(row.snapshot)
    except ValidationError as error:
        raise OrderDataError("票据快照数据无效") from error


def resolve_refund_targets(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
) -> tuple[Order, list[ResolvedTicket]]:
    if not ticket_ids:
        raise TicketValidationError("目标票集不能为空", "INVALID_TICKETS")
    if len(set(ticket_ids)) != len(ticket_ids):
        raise TicketValidationError("目标票集不能重复", "INVALID_TICKETS")
    order = session.get(Order, order_id)
    if order is None:
        raise OrderNotFoundError()
    rows = {
        row.id: row
        for row in session.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids)))
    }
    if len(rows) != len(ticket_ids):
        raise TicketValidationError("目标票据不存在或不属于该订单", "TICKET_NOT_IN_ORDER")
    resolved: list[ResolvedTicket] = []
    for ticket_id in ticket_ids:
        row = rows[ticket_id]
        if row.order_id != order.id:
            raise TicketValidationError(
                "目标票据不属于指定订单，不能跨订单办理退票", "TICKET_NOT_IN_ORDER"
            )
        snapshot = load_ticket_snapshot(row)
        if row.price_fen != snapshot.price_fen or row.passenger_id != snapshot.passenger_id:
            raise OrderDataError("票据金额或乘车人与快照不一致")
        resolved.append(ResolvedTicket(row=row, snapshot=snapshot))
    resolved.sort(
        key=lambda item: (
            item.snapshot.segment_position,
            item.snapshot.leg_position,
            item.snapshot.passenger_position,
            item.row.id.hex,
        )
    )
    return order, resolved


def _all_order_ticket_statuses(
    session: Session, order_id: uuid.UUID, now: datetime
) -> list[tuple[uuid.UUID, str]]:
    rows = session.scalars(
        select(Ticket).where(Ticket.order_id == order_id).execution_options(populate_existing=True)
    )
    return [
        (
            row.id,
            effective_ticket_status(row.status, load_ticket_snapshot(row).arrival_at, now)
            if row.status == "ISSUED"
            else row.status,
        )
        for row in rows
    ]


def _status_after_refund(
    statuses: list[tuple[uuid.UUID, str]], target_ids: set[uuid.UUID]
) -> OrderStatus:
    return compute_order_status(
        ["REFUNDED" if ticket_id in target_ids else status for ticket_id, status in statuses]
    )


def _item_metadata(resolved: ResolvedTicket) -> dict[str, object]:
    snap = resolved.snapshot
    return {
        "ticket_id": resolved.row.id,
        "passenger_name": snap.passenger_name,
        "passenger_position": snap.passenger_position,
        "segment_position": snap.segment_position,
        "leg_position": snap.leg_position,
        "train_number": snap.train_number,
        "origin_station_name": snap.origin_station.name,
        "destination_station_name": snap.destination_station.name,
        "departure_at": snap.departure_at,
        "seat_type": snap.seat_type,
        "source": snap.source,
        "price_fen": snap.price_fen,
    }


def _fee_item(
    resolved: ResolvedTicket,
    *,
    fee_fen: int | None,
    refund_amount_fen: int | None,
    rule_version: str | None,
    reason_code: str | None = None,
    message: str | None = None,
) -> FeeItem:
    return FeeItem(
        **_item_metadata(resolved),
        fee_fen=fee_fen,
        refund_amount_fen=refund_amount_fen,
        rule_version=rule_version,
        reason_code=reason_code,
        message=message,
    )


def local_restoration_entries(
    session: Session, resolved: list[ResolvedTicket]
) -> tuple[list[InventoryRestoration], bool]:
    grouped: dict[tuple[uuid.UUID, str, int, int], int] = {}
    totals: dict[tuple[uuid.UUID, str], int] = {}
    online = False
    for ticket in resolved:
        snap = ticket.snapshot
        if snap.source is DataSource.ONLINE_JISU:
            online = True
            continue
        if snap.source is not DataSource.LOCAL_SIMULATED:
            raise QuoteConditionError("DATA_UNAVAILABLE", "未知数据来源，无法办理退票")
        service, inventory = _local_inventory(
            session, snap.candidate_id, snap.seat_type.value
        )
        if service is None or inventory is None or inventory.remaining is None:
            raise QuoteConditionError(
                "DATA_UNAVAILABLE", "本地模拟库存与目标票据不对应，无法办理退票", retryable=False
            )
        key = (snap.candidate_id, snap.seat_type.value, snap.segment_position, snap.leg_position)
        grouped[key] = grouped.get(key, 0) + 1
        totals[(snap.candidate_id, snap.seat_type.value)] = (
            totals.get((snap.candidate_id, snap.seat_type.value), 0) + 1
        )
    entries: list[InventoryRestoration] = []
    for key in sorted(grouped, key=lambda item: (item[2], item[3], item[0].hex, item[1])):
        candidate_id, seat_type, segment_position, leg_position = key
        entries.append(
            InventoryRestoration(
                service_id=candidate_id,
                candidate_id=candidate_id,
                seat_type=seat_type,
                segment_position=segment_position,
                leg_position=leg_position,
                restore_count=grouped[key],
            )
        )
    for (candidate_id, seat_type), count in totals.items():
        _, inventory = _local_inventory(session, candidate_id, seat_type)
        if (
            inventory is None
            or inventory.remaining is None
            or inventory.capacity is None
            or inventory.remaining + count > inventory.capacity
        ):
            raise QuoteConditionError(
                "INVENTORY_RESTORE_UNAVAILABLE",
                "本地模拟库存返还条件不满足，无法办理退票",
                retryable=True,
            )
    return entries, online


__all__ = [
    "ResolvedTicket",
    "_all_order_ticket_statuses",
    "_fee_item",
    "_item_metadata",
    "_status_after_refund",
    "load_ticket_snapshot",
    "local_restoration_entries",
    "money_text",
    "order_status_label",
    "resolve_refund_targets",
]
