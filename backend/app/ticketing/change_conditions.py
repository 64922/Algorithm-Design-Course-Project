"""改签确认前条件复核：旧票、替代车次、费率、库存、换乘衔接与时间顺序。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.planning.transfer import StationTransferPolicy
from app.railway.enums import DataSource, train_type_from_number
from app.railway.models import SimulatedService, Station
from app.ticketing.booking_review import ConditionsChanged
from app.ticketing.change_rules import (
    assess_change_fee,
    load_verified_change_rule,
)
from app.ticketing.change_schemas import (
    ChangeInventoryDeduction,
    ChangeQuote,
    ChangeQuoteTicket,
    TicketReplacement,
)
from app.ticketing.change_support import (
    ResolvedReplacement,
    local_change_inventory_entries,
    station_snapshot,
    validate_change_inventory_feasibility,
)
from app.ticketing.common import _local_inventory
from app.ticketing.errors import OrderDataError, QuoteConditionError
from app.ticketing.inventory_schemas import InventoryRestoration
from app.ticketing.models import Order, Ticket
from app.ticketing.orders import effective_ticket_status
from app.ticketing.refund_rules import load_verified_refund_rule
from app.ticketing.refund_support import ResolvedTicket, load_ticket_snapshot
from app.ticketing.schemas import TicketSnapshot


def snapshot_matches_old(
    row: Ticket, snapshot: TicketSnapshot, quoted: ChangeQuoteTicket
) -> bool:
    return (
        row.passenger_id == quoted.passenger_id
        and row.price_fen == quoted.price_fen
        and row.replaces_ticket_id is None
        and snapshot.price_fen == quoted.price_fen
        and snapshot.passenger_id == quoted.passenger_id
        and snapshot.passenger_name == quoted.passenger_name
        and snapshot.passenger_position == quoted.passenger_position
        and snapshot.trip_id == quoted.trip_id
        and snapshot.trip_title == quoted.trip_title
        and snapshot.segment_position == quoted.segment_position
        and snapshot.leg_position == quoted.leg_position
        and snapshot.candidate_id == quoted.candidate_id
        and snapshot.train_number == quoted.train_number
        and snapshot.train_type == quoted.train_type
        and snapshot.origin_station == quoted.origin_station
        and snapshot.destination_station == quoted.destination_station
        and snapshot.departure_at == quoted.departure_at
        and snapshot.arrival_at == quoted.arrival_at
        and snapshot.duration_minutes == quoted.duration_minutes
        and snapshot.seat_type == quoted.seat_type
        and snapshot.source == quoted.source
    )


def build_new_snapshot(quoted: ChangeQuoteTicket, issued_at: datetime) -> TicketSnapshot:
    return TicketSnapshot(
        trip_id=quoted.trip_id,
        trip_title=quoted.trip_title,
        passenger_id=quoted.passenger_id,
        passenger_name=quoted.passenger_name,
        passenger_position=quoted.passenger_position,
        segment_position=quoted.segment_position,
        leg_position=quoted.leg_position,
        candidate_id=quoted.new_candidate_id,
        train_number=quoted.new_train_number,
        train_type=quoted.new_train_type,
        origin_station=quoted.new_origin_station,
        destination_station=quoted.new_destination_station,
        departure_at=quoted.new_departure_at,
        arrival_at=quoted.new_arrival_at,
        duration_minutes=quoted.new_duration_minutes,
        seat_type=quoted.new_seat_type,
        price_fen=quoted.new_price_fen,
        source=quoted.new_source,
        queried_at=quoted.new_queried_at,
        issued_at=issued_at,
    )


def _verify_replacement(
    session: Session,
    resolved: ResolvedTicket,
    quoted: ChangeQuoteTicket,
) -> ResolvedReplacement:
    if quoted.new_source is not DataSource.LOCAL_SIMULATED:
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次来源已变化，请重新报价并再次确认"
        )
    service = session.get(SimulatedService, quoted.new_candidate_id)
    if service is None:
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次不存在或已变化，请重新报价并再次确认"
        )
    origin = session.get(Station, service.origin_station_id)
    destination = session.get(Station, service.destination_station_id)
    if origin is None or destination is None:
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次站点数据缺失，请重新报价并再次确认"
        )
    origin_snapshot = station_snapshot(origin)
    destination_snapshot = station_snapshot(destination)
    old = resolved.snapshot
    if (
        origin_snapshot.station_code != old.origin_station.station_code
        or destination_snapshot.station_code != old.destination_station.station_code
        or origin_snapshot != quoted.new_origin_station
        or destination_snapshot != quoted.new_destination_station
    ):
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次站点已变化，请重新报价并再次确认"
        )
    departure_at = to_utc(service.departure_at)
    arrival_at = to_utc(service.arrival_at)
    if (
        service.train_number != quoted.new_train_number
        or departure_at != quoted.new_departure_at
        or arrival_at != quoted.new_arrival_at
        or train_type_from_number(service.train_number) != quoted.new_train_type
    ):
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次时刻或车次已变化，请重新报价并再次确认"
        )
    _, inventory = _local_inventory(
        session, quoted.new_candidate_id, quoted.new_seat_type.value
    )
    if inventory is None:
        raise ConditionsChanged(
            "REPLACEMENT_SEAT_UNAVAILABLE", "替代车次席别已不可用，请重新报价并再次确认"
        )
    if inventory.price_fen is None or int(inventory.price_fen) != quoted.new_price_fen:
        raise ConditionsChanged(
            "REPLACEMENT_CHANGED", "替代车次票价已变化，请重新报价并再次确认"
        )
    if inventory.remaining is None:
        raise ConditionsChanged(
            "REPLACEMENT_REMAINING_UNKNOWN", "替代车次余票未知，请重新报价并再次确认"
        )
    return ResolvedReplacement(
        ticket=resolved,
        replacement=TicketReplacement(
            ticket_id=resolved.row.id,
            candidate_id=quoted.new_candidate_id,
            seat_type=quoted.new_seat_type,
        ),
        service=service,
        inventory=inventory,
        origin_station=origin_snapshot,
        destination_station=destination_snapshot,
        new_train_type=train_type_from_number(service.train_number),
        duration_minutes=int((arrival_at - departure_at).total_seconds() // 60),
        new_price_fen=int(inventory.price_fen),
        remaining=int(inventory.remaining),
    )


def validate_change_times_and_connections(
    session: Session,
    *,
    order_id: uuid.UUID,
    quoted_tickets: list[ChangeQuoteTicket],
    now: datetime,
) -> None:
    policy = StationTransferPolicy()
    rows = list(
        session.scalars(select(Ticket).where(Ticket.order_id == order_id))
    )
    quoted_by_id = {item.ticket_id: item for item in quoted_tickets}
    effective: dict[uuid.UUID, TicketSnapshot] = {}
    for row in rows:
        if row.id in quoted_by_id:
            effective[row.id] = build_new_snapshot(quoted_by_id[row.id], now)
            continue
        if row.status not in {"ISSUED", "COMPLETED"}:
            continue
        try:
            effective[row.id] = load_ticket_snapshot(row)
        except OrderDataError as error:
            raise ConditionsChanged(
                "TICKET_CHANGED", "订单其他票据数据无效，请重新核对订单"
            ) from error
    grouped: dict[tuple[uuid.UUID, int], dict[int, TicketSnapshot]] = {}
    for row in rows:
        snapshot = effective.get(row.id)
        if snapshot is None:
            continue
        grouped.setdefault((snapshot.passenger_id, snapshot.segment_position), {})[
            snapshot.leg_position
        ] = snapshot
    for (_passenger_id, segment_position), legs in grouped.items():
        if len(legs) != 2:
            continue
        if 1 not in legs or 2 not in legs:
            raise ConditionsChanged(
                "TRANSFER_CONNECTION_INVALID",
                f"第 {segment_position} 段换乘区间不完整，请重新报价并再次确认",
            )
        inbound = legs[1]
        outbound = legs[2]
        if inbound.destination_station.station_code != outbound.origin_station.station_code:
            raise ConditionsChanged(
                "TRANSFER_CONNECTION_INVALID",
                "换乘必须为同一车站，改签后同城异站不能视为同站换乘",
            )
        arrival = inbound.arrival_at
        departure = outbound.departure_at
        if departure < arrival:
            raise ConditionsChanged(
                "TRANSFER_CONNECTION_INVALID",
                "换乘时间顺序非法：后一区间出发早于前一区间到达",
            )
        wait_seconds = int((departure - arrival).total_seconds())
        window = policy.window_for(inbound.destination_station.station_code)
        if (
            wait_seconds < window.min_minutes * 60
            or wait_seconds > window.max_minutes * 60
        ):
            raise ConditionsChanged(
                "TRANSFER_CONNECTION_INVALID",
                f"换乘等待 {wait_seconds // 60} 分钟超出允许范围"
                f"（{window.min_minutes}～{window.max_minutes} 分钟）",
            )
    by_passenger: dict[uuid.UUID, dict[int, dict[int, TicketSnapshot]]] = {}
    for (passenger_id, segment_position), legs in grouped.items():
        by_passenger.setdefault(passenger_id, {})[segment_position] = legs
    for segments in by_passenger.values():
        ordered = sorted(segments)
        for previous, current in zip(ordered, ordered[1:], strict=False):
            prev_last = segments[previous][max(segments[previous])]
            next_first = segments[current][min(segments[current])]
            if next_first.departure_at < prev_last.arrival_at:
                raise ConditionsChanged(
                    "ITINERARY_TIME_INVALID",
                    "改签后后续行程段出发早于前段到达，请重新报价并再次确认",
                )


def validate_change_conditions(
    session: Session,
    quote: ChangeQuote,
    now: datetime,
) -> tuple[
    Order,
    list[ResolvedTicket],
    list[ResolvedReplacement],
    list[InventoryRestoration],
    list[ChangeInventoryDeduction],
]:
    order = session.get(Order, quote.order_id)
    if order is None:
        raise ConditionsChanged("ORDER_CHANGED", "订单不存在或已被删除，无法办理改签")
    ticket_ids = [item.ticket_id for item in quote.tickets]
    rows = {
        row.id: row
        for row in session.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids)))
    }
    if len(rows) != len(ticket_ids):
        raise ConditionsChanged(
            "TICKET_CHANGED", "目标票据已不存在或已变化，请重新报价"
        )
    resolved_list: list[ResolvedTicket] = []
    for quoted in quote.tickets:
        row = rows[quoted.ticket_id]
        if row.order_id != quote.order_id:
            raise ConditionsChanged(
                "TICKET_CHANGED", "目标票据归属已变化，请重新报价"
            )
        if row.status != "ISSUED":
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED",
                f"目标票据已不是已出票状态（{row.status}），不能办理改签",
            )
        if row.replaces_ticket_id is not None:
            raise ConditionsChanged(
                "TICKET_ALREADY_CHANGED", "已改签生成的车票不能再次改签"
            )
        existing_replacement = session.scalar(
            select(Ticket.id).where(Ticket.replaces_ticket_id == row.id)
        )
        if existing_replacement is not None:
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED", "目标票据已有替换票，不能重复改签"
            )
        try:
            snapshot = load_ticket_snapshot(row)
        except OrderDataError as error:
            raise ConditionsChanged(
                "TICKET_CHANGED", "目标票据数据无效或已变化，请重新核对订单"
            ) from error
        if effective_ticket_status(row.status, snapshot.arrival_at, now) == "COMPLETED":
            raise ConditionsChanged("TICKET_STATE_CHANGED", "目标票据已完成，不能办理改签")
        if not snapshot_matches_old(row, snapshot, quoted):
            raise ConditionsChanged(
                "TICKET_CHANGED", "目标票据信息已变化，请重新报价并再次确认"
            )
        resolved_list.append(ResolvedTicket(row=row, snapshot=snapshot))
    resolution = load_verified_change_rule(session, now)
    rule = resolution.rule
    if rule is None:
        raise ConditionsChanged(
            resolution.reason_code or "CHANGE_RULE_UNAVAILABLE",
            resolution.message or "改签费率规则当前不可用，请稍后重新报价",
        )
    if rule.version != quote.rule_version:
        raise ConditionsChanged(
            "CHANGE_RULE_CHANGED", "改签费率规则版本已变化，请重新报价并再次确认"
        )
    refund_resolution = load_verified_refund_rule(session, now)
    replacements: list[ResolvedReplacement] = []
    for ticket, quoted in zip(resolved_list, quote.tickets, strict=True):
        resolved_repl = _verify_replacement(session, ticket, quoted)
        assessed = assess_change_fee(
            original_price_fen=quoted.price_fen,
            new_price_fen=quoted.new_price_fen,
            original_departure_at=quoted.departure_at,
            new_departure_at=quoted.new_departure_at,
            now=now,
            rule=rule,
            refund_rule=refund_resolution.rule,
        )
        if (
            not assessed.eligible
            or assessed.fee_fen is None
            or assessed.change_fee_fen is None
            or assessed.difference_refund_fee_fen is None
            or assessed.price_difference_fen is None
            or assessed.settlement_fen is None
        ):
            message = assessed.message or "改签条件已变化，请重新报价并再次确认"
            if (
                assessed.reason_code == "REFUND_RULE_UNAVAILABLE"
                and refund_resolution.message
            ):
                message = refund_resolution.message
            raise ConditionsChanged(
                assessed.reason_code or "CHANGE_FEE_CHANGED",
                message,
            )
        if (
            assessed.fee_fen != quoted.fee_fen
            or assessed.change_fee_fen != quoted.change_fee_fen
            or assessed.difference_refund_fee_fen
            != quoted.difference_refund_fee_fen
            or assessed.price_difference_fen != quoted.price_difference_fen
            or assessed.settlement_fen != quoted.settlement_fen
            or assessed.rule_version != quoted.rule_version
        ):
            raise ConditionsChanged(
                "CHANGE_FEE_CHANGED",
                "改签费、差额退票费、价差或时间条件已变化，请重新报价并再次确认",
            )
        charged = (
            assessed.difference_refund_fee_fen > 0
            or quoted.difference_refund_fee_fen > 0
        )
        if charged:
            if refund_resolution.rule is None:
                raise ConditionsChanged(
                    "REFUND_RULE_UNAVAILABLE",
                    refund_resolution.message
                    or "差额退票费规则当前不可用，请重新报价",
                )
            if (
                quote.difference_fee_rule_version != refund_resolution.rule.version
                or quote.difference_fee_rule_source
                != refund_resolution.rule.source_label
            ):
                raise ConditionsChanged(
                    "CHANGE_FEE_CHANGED",
                    "差额退票费规则版本或来源已变化，请重新报价并再次确认",
                )
        replacements.append(resolved_repl)
    count_by_key: dict[tuple[uuid.UUID, str], int] = {}
    for item in replacements:
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        count_by_key[key] = count_by_key.get(key, 0) + 1
    for item in replacements:
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        if item.remaining < count_by_key[key]:
            raise ConditionsChanged(
                "INVENTORY_INSUFFICIENT", "替代车次余票不足，请重新报价并再次确认"
            )
    try:
        restorations, deductions, _online = local_change_inventory_entries(
            session, replacements
        )
        validate_change_inventory_feasibility(
            session, restorations=restorations, deductions=deductions
        )
    except QuoteConditionError as error:
        raise ConditionsChanged(error.code, error.message) from error
    validate_change_times_and_connections(
        session,
        order_id=quote.order_id,
        quoted_tickets=quote.tickets,
        now=now,
    )
    return order, resolved_list, replacements, restorations, deductions


__all__ = [
    "build_new_snapshot",
    "snapshot_matches_old",
    "validate_change_conditions",
    "validate_change_times_and_connections",
]
