"""改签报价组装：逐票替代对象复核、规则绑定、影响与严格 ChangeQuote。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.railway.enums import DataSource
from app.ticketing.booking_review import ConditionsChanged
from app.ticketing.change_conditions import validate_change_times_and_connections
from app.ticketing.change_rules import (
    assess_change_fee,
    load_verified_change_rule,
    settlement_direction,
)
from app.ticketing.change_schemas import (
    ChangeQuote,
    ChangeQuotePassenger,
    ChangeQuoteTicket,
    TicketReplacement,
)
from app.ticketing.change_support import (
    ResolvedReplacement,
    local_change_inventory_entries,
    resolve_change_targets,
    resolve_replacement,
    validate_change_inventory_feasibility,
)
from app.ticketing.change_view import (
    build_change_impact,
    build_change_segments,
    change_fee_item,
    status_after_change,
)
from app.ticketing.errors import (
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.models import Order
from app.ticketing.orders import all_order_ticket_statuses, compute_order_status, ticket_has_arrived
from app.ticketing.refund_rules import load_verified_refund_rule
from app.ticketing.refund_schemas import FeeItem


def build_change_quote(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
    replacements: list[TicketReplacement],
    now: datetime,
) -> tuple[ChangeQuote, Order]:
    now_utc = to_utc(now)
    order, resolved = resolve_change_targets(
        session, order_id=order_id, ticket_ids=ticket_ids
    )
    mapping = {item.ticket_id: item for item in replacements}
    if set(mapping) != {item.row.id for item in resolved}:
        raise TicketValidationError("逐票替换对象必须与目标票集一一对应")
    for ticket in resolved:
        if ticket.row.status != "ISSUED":
            raise TicketValidationError(
                f"票据（{ticket.snapshot.passenger_name} 第{ticket.snapshot.segment_position}段）"
                f"当前状态为 {ticket.row.status}，只有已出票（ISSUED）的票可办理改签",
                "TICKET_NOT_CHANGEABLE",
            )
        if ticket_has_arrived(ticket.snapshot, now_utc):
            raise TicketValidationError("目标车次已到达，不能办理改签", "TICKET_NOT_CHANGEABLE")
        if ticket.row.replaces_ticket_id is not None:
            raise TicketValidationError(
                "每张车票只能办理一次改签，已改签生成的车票不能再次改签",
                "TICKET_ALREADY_CHANGED",
            )
    resolution = load_verified_change_rule(session, now_utc)
    rule = resolution.rule
    if rule is None:
        raise QuoteConditionError(
            resolution.reason_code or "CHANGE_RULE_UNAVAILABLE",
            resolution.message or "改签费率规则不可用，无法给出确定金额",
            retryable=False,
        )
    refund_resolution = load_verified_refund_rule(session, now_utc)
    resolved_replacements: list[ResolvedReplacement] = []
    for ticket in resolved:
        resolved_repl, error_code, error_message = resolve_replacement(
            session, ticket=ticket, replacement=mapping[ticket.row.id]
        )
        if resolved_repl is None:
            raise TicketValidationError(
                error_message or "替代车次不可用，无法办理改签",
                error_code or "DATA_UNAVAILABLE",
            )
        resolved_replacements.append(resolved_repl)
    count_by_key: dict[tuple[uuid.UUID, str], int] = {}
    for item in resolved_replacements:
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        count_by_key[key] = count_by_key.get(key, 0) + 1
    for item in resolved_replacements:
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        if item.remaining < count_by_key[key]:
            raise QuoteConditionError(
                "INVENTORY_INSUFFICIENT",
                f"余票不足：需要 {count_by_key[key]} 张，当前余量 {item.remaining}",
            )
    items: list[FeeItem] = []
    quote_tickets: list[ChangeQuoteTicket] = []
    for item in resolved_replacements:
        ticket = item.ticket
        snap = ticket.snapshot
        assessed = assess_change_fee(
            original_price_fen=snap.price_fen,
            new_price_fen=item.new_price_fen,
            original_departure_at=snap.departure_at,
            new_departure_at=to_utc(item.service.departure_at),
            now=now_utc,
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
            if assessed.reason_code == "REFUND_RULE_UNAVAILABLE":
                raise QuoteConditionError(
                    assessed.reason_code,
                    refund_resolution.message
                    or assessed.message
                    or "差额退票费规则不可用，无法给出确定金额",
                    retryable=False,
                )
            raise TicketValidationError(
                assessed.message or "改签条件不完整，无法给出确定金额",
                assessed.reason_code or "CHANGE_FEE_UNKNOWN",
            )
        items.append(
            change_fee_item(
                item,
                fee_fen=assessed.fee_fen,
                change_fee_fen=assessed.change_fee_fen,
                difference_refund_fee_fen=assessed.difference_refund_fee_fen,
                price_difference_fen=assessed.price_difference_fen,
                settlement_fen=assessed.settlement_fen,
                rule_version=rule.version,
            )
        )
        quote_tickets.append(
            ChangeQuoteTicket(
                ticket_id=ticket.row.id,
                passenger_id=snap.passenger_id,
                passenger_name=snap.passenger_name,
                passenger_position=snap.passenger_position,
                trip_id=snap.trip_id,
                trip_title=snap.trip_title,
                segment_position=snap.segment_position,
                leg_position=snap.leg_position,
                candidate_id=snap.candidate_id,
                train_number=snap.train_number,
                train_type=snap.train_type,
                origin_station=snap.origin_station,
                destination_station=snap.destination_station,
                departure_at=snap.departure_at,
                arrival_at=snap.arrival_at,
                duration_minutes=snap.duration_minutes,
                seat_type=snap.seat_type,
                source=snap.source,
                price_fen=snap.price_fen,
                new_candidate_id=item.service.id,
                new_train_number=item.service.train_number,
                new_train_type=item.new_train_type,
                new_origin_station=item.origin_station,
                new_destination_station=item.destination_station,
                new_departure_at=to_utc(item.service.departure_at),
                new_arrival_at=to_utc(item.service.arrival_at),
                new_duration_minutes=item.duration_minutes,
                new_seat_type=item.replacement.seat_type,
                new_source=DataSource.LOCAL_SIMULATED,
                new_price_fen=item.new_price_fen,
                new_queried_at=now_utc,
                fee_fen=assessed.fee_fen,
                change_fee_fen=assessed.change_fee_fen,
                difference_refund_fee_fen=assessed.difference_refund_fee_fen,
                price_difference_fen=assessed.price_difference_fen,
                settlement_fen=assessed.settlement_fen,
                rule_version=rule.version,
            )
        )
    restorations, deductions, online = local_change_inventory_entries(
        session, resolved_replacements
    )
    validate_change_inventory_feasibility(
        session, restorations=restorations, deductions=deductions
    )
    statuses = all_order_ticket_statuses(session, order.id, now_utc)
    order_before = compute_order_status([status for _, status in statuses])
    order_after = status_after_change(
        statuses, {ticket.row.id for ticket in resolved}
    )
    segments = build_change_segments(resolved, items)
    total_old = sum(ticket.snapshot.price_fen for ticket in resolved)
    total_new = sum(item.new_price_fen for item in quote_tickets)
    total_fee = sum(item.fee_fen for item in quote_tickets)
    total_change_fee = sum(item.change_fee_fen for item in quote_tickets)
    total_difference_fee = sum(item.difference_refund_fee_fen for item in quote_tickets)
    total_diff = sum(item.price_difference_fen for item in quote_tickets)
    total_settlement = sum(item.settlement_fen for item in quote_tickets)
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None
    if refund_resolution.rule is not None and total_difference_fee > 0:
        difference_fee_rule_version = refund_resolution.rule.version
        difference_fee_rule_source = refund_resolution.rule.source_label
    impact = build_change_impact(
        resolved=resolved,
        order_before=order_before,
        order_after=order_after,
        restorations=restorations,
        deductions=deductions,
        online=online,
        total_fee=total_fee,
        total_diff=total_diff,
        total_settlement=total_settlement,
        total_change_fee=total_change_fee,
        total_difference_refund_fee=total_difference_fee,
        difference_fee_rule_version=difference_fee_rule_version,
        difference_fee_rule_source=difference_fee_rule_source,
    )
    passengers: list[ChangeQuotePassenger] = []
    seen: set[uuid.UUID] = set()
    for ticket in sorted(resolved, key=lambda row: row.snapshot.passenger_position):
        snap = ticket.snapshot
        if snap.passenger_id in seen:
            continue
        seen.add(snap.passenger_id)
        passengers.append(
            ChangeQuotePassenger(
                passenger_id=snap.passenger_id,
                display_name=snap.passenger_name,
                position=snap.passenger_position,
            )
        )
    quote = ChangeQuote(
        order_id=order.id,
        order_number=order.order_number,
        order_status_before=order_before,
        order_status_after=order_after,
        tickets=quote_tickets,
        passengers=passengers,
        total_old_price_fen=total_old,
        total_new_price_fen=total_new,
        total_fee_fen=total_fee,
        total_change_fee_fen=total_change_fee,
        total_difference_refund_fee_fen=total_difference_fee,
        total_price_difference_fen=total_diff,
        total_settlement_fen=total_settlement,
        settlement_direction=settlement_direction(total_settlement),
        rule_version=rule.version,
        rule_source=rule.source_label,
        difference_fee_rule_version=difference_fee_rule_version,
        difference_fee_rule_source=difference_fee_rule_source,
        segments=segments,
        impact=impact,
        evaluated_at=now_utc,
    )
    try:
        validate_change_times_and_connections(
            session,
            order_id=quote.order_id,
            quoted_tickets=quote.tickets,
            now=now_utc,
        )
    except ConditionsChanged as error:
        raise QuoteConditionError(
            error.reason_code, error.message, retryable=False
        ) from error
    return quote, order


__all__ = ["build_change_quote"]
