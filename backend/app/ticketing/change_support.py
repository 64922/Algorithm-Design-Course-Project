"""改签领域共用：目标票/替代车次解析、候选列表与新旧库存净额校验。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.time import to_utc
from app.railway.enums import (
    SEAT_TYPE_ORDER,
    DataSource,
    SeatType,
    TrainType,
    train_type_from_number,
)
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.ticketing.change_schemas import (
    ChangeCandidate,
    ChangeCandidateListData,
    ChangeInventoryDeduction,
    TicketReplacement,
)
from app.ticketing.common import _local_inventory
from app.ticketing.errors import (
    OrderDataError,
    OrderNotFoundError,
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.inventory_schemas import InventoryRestoration
from app.ticketing.models import Order, Ticket
from app.ticketing.orders import effective_ticket_status
from app.ticketing.refund_support import (
    ResolvedTicket,
    load_ticket_snapshot,
)
from app.ticketing.schemas import TicketSnapshot
from app.trips.schemas import StationSnapshot


@dataclass(frozen=True)
class ResolvedReplacement:
    ticket: ResolvedTicket
    replacement: TicketReplacement
    service: SimulatedService
    inventory: SimulatedInventory
    origin_station: StationSnapshot
    destination_station: StationSnapshot
    new_train_type: TrainType
    duration_minutes: int
    new_price_fen: int
    remaining: int


def station_snapshot(station: Station) -> StationSnapshot:
    return StationSnapshot(
        id=station.id,
        station_code=station.station_code,
        name=station.name,
        city=station.city,
    )


def resolve_change_targets(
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
        raise TicketValidationError(
            "目标票据不存在或不属于该订单", "TICKET_NOT_IN_ORDER"
        )
    resolved: list[ResolvedTicket] = []
    for ticket_id in ticket_ids:
        row = rows[ticket_id]
        if row.order_id != order.id:
            raise TicketValidationError(
                "目标票据不属于指定订单，不能跨订单办理改签", "TICKET_NOT_IN_ORDER"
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


def replacement_map(
    ticket_ids: list[uuid.UUID],
    *,
    replacement_id: uuid.UUID | None,
    replacement_seat_type: SeatType | None,
    replacements: list[TicketReplacement] | None,
    default_seat_type: dict[uuid.UUID, SeatType],
) -> dict[uuid.UUID, TicketReplacement]:
    if replacements is not None:
        return {item.ticket_id: item for item in replacements}
    if replacement_id is None:
        raise TicketValidationError("改签试算必须指定替代车次")
    result: dict[uuid.UUID, TicketReplacement] = {}
    for ticket_id in ticket_ids:
        seat_type = replacement_seat_type or default_seat_type.get(ticket_id)
        if seat_type is None:
            raise TicketValidationError("缺少替代席别")
        result[ticket_id] = TicketReplacement(
            ticket_id=ticket_id,
            candidate_id=replacement_id,
            seat_type=seat_type,
        )
    return result


def resolve_replacement(
    session: Session,
    *,
    ticket: ResolvedTicket,
    replacement: TicketReplacement,
) -> tuple[ResolvedReplacement | None, str | None, str | None]:
    """校验单票替代对象；返回 (结果, 原因码, 中文原因)。"""

    service = session.get(SimulatedService, replacement.candidate_id)
    if service is None:
        return None, "REPLACEMENT_NOT_FOUND", "替代车次不存在或尚未纳入本地模拟数据"
    origin_station = session.get(Station, service.origin_station_id)
    destination_station = session.get(Station, service.destination_station_id)
    if origin_station is None or destination_station is None:
        return None, "DATA_UNAVAILABLE", "替代车次站点数据缺失，无法办理改签"
    old = ticket.snapshot
    if (
        origin_station.station_code != old.origin_station.station_code
        or destination_station.station_code != old.destination_station.station_code
    ):
        return (
            None,
            "REPLACEMENT_ROUTE_MISMATCH",
            "替代车次出发站或到达站与原票区间不一致，当前仅支持同区间改签",
        )
    if (
        replacement.candidate_id == old.candidate_id
        and replacement.seat_type == old.seat_type
    ):
        return None, "CHANGE_NO_DIFFERENCE", "新票与原票车次席别相同，无需改签"
    _, inventory = _local_inventory(
        session, replacement.candidate_id, replacement.seat_type.value
    )
    if inventory is None:
        return (
            None,
            "REPLACEMENT_SEAT_UNAVAILABLE",
            "替代车次未提供所选席别，无法办理改签",
        )
    if inventory.price_fen is None or inventory.price_fen < 0:
        return None, "REPLACEMENT_PRICE_UNKNOWN", "替代车次票价未知，无法给出确定差额"
    if inventory.remaining is None:
        return None, "REPLACEMENT_REMAINING_UNKNOWN", "替代车次余票未知，无法办理改签"
    if inventory.remaining <= 0:
        return None, "INVENTORY_INSUFFICIENT", "替代车次所选席别已无余票"
    departure_at = to_utc(service.departure_at)
    arrival_at = to_utc(service.arrival_at)
    if arrival_at <= departure_at:
        return None, "DATA_UNAVAILABLE", "替代车次时刻数据无效"
    origin_snapshot = station_snapshot(origin_station)
    destination_snapshot = station_snapshot(destination_station)
    return (
        ResolvedReplacement(
            ticket=ticket,
            replacement=replacement,
            service=service,
            inventory=inventory,
            origin_station=origin_snapshot,
            destination_station=destination_snapshot,
            new_train_type=train_type_from_number(service.train_number),
            duration_minutes=int((arrival_at - departure_at).total_seconds() // 60),
            new_price_fen=int(inventory.price_fen),
            remaining=int(inventory.remaining),
        ),
        None,
        None,
    )


def local_change_inventory_entries(
    session: Session,
    resolved: list[ResolvedReplacement],
) -> tuple[list[InventoryRestoration], list[ChangeInventoryDeduction], bool]:
    old_group: dict[tuple[uuid.UUID, str, int, int], int] = {}
    new_group: dict[tuple[uuid.UUID, str, int, int], int] = {}
    online = False
    for item in resolved:
        old = item.ticket.snapshot
        if old.source is DataSource.ONLINE_JISU:
            online = True
        elif old.source is DataSource.LOCAL_SIMULATED:
            service, inventory = _local_inventory(
                session, old.candidate_id, old.seat_type.value
            )
            if service is None or inventory is None or inventory.remaining is None:
                raise QuoteConditionError(
                    "INVENTORY_RESTORE_UNAVAILABLE",
                    "本地模拟库存与旧票不对应，无法办理改签",
                    retryable=False,
                )
            key = (old.candidate_id, old.seat_type.value, old.segment_position, old.leg_position)
            old_group[key] = old_group.get(key, 0) + 1
        else:
            raise QuoteConditionError("DATA_UNAVAILABLE", "未知数据来源，无法办理改签")
        new = item.replacement
        _, new_inventory = _local_inventory(session, new.candidate_id, new.seat_type.value)
        if new_inventory is None or new_inventory.remaining is None:
            raise QuoteConditionError(
                "DATA_UNAVAILABLE", "本地模拟库存与替代车次不对应，无法办理改签"
            )
        new_key = (
            new.candidate_id,
            new.seat_type.value,
            item.ticket.snapshot.segment_position,
            item.ticket.snapshot.leg_position,
        )
        new_group[new_key] = new_group.get(new_key, 0) + 1
    restorations = [
        InventoryRestoration(
            service_id=candidate_id,
            candidate_id=candidate_id,
            seat_type=seat_type,
            segment_position=segment_position,
            leg_position=leg_position,
            restore_count=count,
        )
        for (candidate_id, seat_type, segment_position, leg_position), count in sorted(
            old_group.items(), key=lambda pair: (pair[0][2], pair[0][3], pair[0][0].hex, pair[0][1])
        )
    ]
    deductions = [
        ChangeInventoryDeduction(
            service_id=candidate_id,
            candidate_id=candidate_id,
            seat_type=seat_type,
            segment_position=segment_position,
            leg_position=leg_position,
            passenger_count=count,
        )
        for (candidate_id, seat_type, segment_position, leg_position), count in sorted(
            new_group.items(), key=lambda pair: (pair[0][2], pair[0][3], pair[0][0].hex, pair[0][1])
        )
    ]
    return restorations, deductions, online


def inventory_net_deltas(
    restorations: list[InventoryRestoration],
    deductions: list[ChangeInventoryDeduction],
) -> dict[tuple[uuid.UUID, str], int]:
    deltas: dict[tuple[uuid.UUID, str], int] = {}
    for restoration in restorations:
        key = (restoration.service_id, restoration.seat_type.value)
        deltas[key] = deltas.get(key, 0) + restoration.restore_count
    for deduction in deductions:
        key = (deduction.service_id, deduction.seat_type.value)
        deltas[key] = deltas.get(key, 0) - deduction.passenger_count
    return deltas


def validate_change_inventory_feasibility(
    session: Session,
    *,
    restorations: list[InventoryRestoration],
    deductions: list[ChangeInventoryDeduction],
) -> None:
    deltas = inventory_net_deltas(restorations, deductions)
    for (service_id, seat_type), delta in sorted(
        deltas.items(), key=lambda pair: (pair[0][0].hex, pair[0][1])
    ):
        service, inventory = _local_inventory(session, service_id, seat_type)
        if service is None or inventory is None or inventory.remaining is None:
            raise QuoteConditionError(
                "DATA_UNAVAILABLE", "本地模拟库存与改签车次不对应，无法办理改签"
            )
        remaining = int(inventory.remaining)
        capacity = int(inventory.capacity)
        if delta < 0 and remaining + delta < 0:
            raise QuoteConditionError(
                "INVENTORY_INSUFFICIENT",
                f"替代车次席别 {seat_type} 余票不足（需要 {-delta} 张，当前 {remaining} 张）",
            )
        if delta > 0 and remaining + delta > capacity:
            raise QuoteConditionError(
                "INVENTORY_RESTORE_UNAVAILABLE",
                "本地模拟库存返还条件不满足，改签未办理，请稍后重试",
                retryable=True,
            )


def list_change_candidates(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_id: uuid.UUID,
    now: datetime,
) -> ChangeCandidateListData:
    now_utc = to_utc(now)
    order = session.get(Order, order_id)
    if order is None:
        raise OrderNotFoundError()
    row = session.get(Ticket, ticket_id)
    if row is None or row.order_id != order.id:
        raise TicketValidationError("票据不存在或不属于该订单", "TICKET_NOT_IN_ORDER")
    try:
        snapshot = TicketSnapshot.model_validate(row.snapshot)
    except ValidationError as error:
        raise OrderDataError("票据快照数据无效") from error
    if effective_ticket_status(row.status, snapshot.arrival_at, now_utc) == "COMPLETED":
        return ChangeCandidateListData(order_id=order.id, ticket_id=ticket_id, items=[])
    origin = session.scalar(
        select(Station).where(Station.station_code == snapshot.origin_station.station_code)
    )
    destination = session.scalar(
        select(Station).where(
            Station.station_code == snapshot.destination_station.station_code
        )
    )
    if origin is None or destination is None:
        return ChangeCandidateListData(order_id=order.id, ticket_id=ticket_id, items=[])
    services = list(
        session.scalars(
            select(SimulatedService)
            .options(selectinload(SimulatedService.inventory_rows))
            .where(
                SimulatedService.origin_station_id == origin.id,
                SimulatedService.destination_station_id == destination.id,
                SimulatedService.departure_at > now_utc,
            )
            .order_by(SimulatedService.departure_at.asc(), SimulatedService.train_number.asc())
        )
    )
    origin_snapshot = station_snapshot(origin)
    destination_snapshot = station_snapshot(destination)
    items: list[ChangeCandidate] = []
    for service in services:
        departure_at = to_utc(service.departure_at)
        arrival_at = to_utc(service.arrival_at)
        if arrival_at <= departure_at:
            continue
        duration = int((arrival_at - departure_at).total_seconds() // 60)
        rows = sorted(
            service.inventory_rows,
            key=lambda inv: SEAT_TYPE_ORDER.get(SeatType(inv.seat_type), 99),
        )
        for inventory in rows:
            try:
                seat_type = SeatType(inventory.seat_type)
            except ValueError:
                continue
            if (
                inventory.price_fen is None
                or inventory.remaining is None
                or inventory.remaining < 1
            ):
                continue
            if (
                service.id == snapshot.candidate_id
                and seat_type == snapshot.seat_type
            ):
                continue
            items.append(
                ChangeCandidate(
                    candidate_id=service.id,
                    train_number=service.train_number,
                    train_type=train_type_from_number(service.train_number),
                    origin_station=origin_snapshot,
                    destination_station=destination_snapshot,
                    departure_at=departure_at,
                    arrival_at=arrival_at,
                    duration_minutes=duration,
                    seat_type=seat_type,
                    price_fen=int(inventory.price_fen),
                    remaining=int(inventory.remaining),
                    source=DataSource.LOCAL_SIMULATED,
                    queried_at=now_utc,
                )
            )
            if len(items) >= 80:
                break
        if len(items) >= 80:
            break
    return ChangeCandidateListData(order_id=order.id, ticket_id=ticket_id, items=items)


__all__ = [
    "ResolvedReplacement",
    "inventory_net_deltas",
    "list_change_candidates",
    "local_change_inventory_entries",
    "replacement_map",
    "resolve_change_targets",
    "resolve_replacement",
    "station_snapshot",
    "validate_change_inventory_feasibility",
]
