"""退票费用试算、分段/影响构建与退票报价组装（只读计算，不写库）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.ticketing.errors import (
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.models import Order
from app.ticketing.orders import compute_order_status
from app.ticketing.refund_rules import (
    RefundRuleResolution,
    assess_refund_fee,
    load_verified_refund_rule,
)
from app.ticketing.refund_schemas import (
    EstimateFeeData,
    FeeItem,
    InventoryRestoration,
    RefundImpact,
    RefundQuote,
    RefundQuotePassenger,
    RefundQuoteTicket,
    RefundSegmentImpact,
)
from app.ticketing.refund_support import (
    ResolvedTicket,
    _all_order_ticket_statuses,
    _fee_item,
    _status_after_refund,
    local_restoration_entries,
    money_text,
    order_status_label,
    resolve_refund_targets,
)
from app.ticketing.schemas import OrderStatus


def _sum_optional(values: list[int | None]) -> int | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def build_segments(
    resolved: list[ResolvedTicket], items: list[FeeItem]
) -> list[RefundSegmentImpact]:
    item_by_id = {item.ticket_id: item for item in items}
    grouped: dict[int, list[ResolvedTicket]] = {}
    for ticket in resolved:
        grouped.setdefault(ticket.snapshot.segment_position, []).append(ticket)
    segments: list[RefundSegmentImpact] = []
    for position in sorted(grouped):
        tickets = grouped[position]
        leg_positions = sorted({item.snapshot.leg_position for item in tickets})
        passenger_names: list[str] = []
        for item in sorted(tickets, key=lambda row: row.snapshot.passenger_position):
            if item.snapshot.passenger_name not in passenger_names:
                passenger_names.append(item.snapshot.passenger_name)
        fees = [item_by_id[item.row.id].fee_fen for item in tickets]
        refunds = [item_by_id[item.row.id].refund_amount_fen for item in tickets]
        prices = [item.snapshot.price_fen for item in tickets]
        total_fee = _sum_optional(fees)
        total_refund = _sum_optional(refunds)
        total_price = sum(prices)
        legs_text = "、".join(str(value) for value in leg_positions)
        summary = (
            f"第 {position} 段（区间 {legs_text}）：{len(tickets)} 张票"
            f"（{'、'.join(passenger_names)}），票价合计 {money_text(total_price)}，"
            f"手续费 {money_text(total_fee)}，应退 {money_text(total_refund)}；"
            "确认后仅所选票转为已退票，其他票保持不变"
        )
        segments.append(
            RefundSegmentImpact(
                segment_position=position,
                leg_positions=leg_positions,
                ticket_ids=[item.row.id for item in tickets],
                passenger_names=passenger_names,
                ticket_count=len(tickets),
                total_price_fen=total_price,
                total_fee_fen=total_fee,
                total_refund_fen=total_refund,
                summary=summary,
            )
        )
    return segments


def build_impact(
    *,
    resolved: list[ResolvedTicket],
    items: list[FeeItem],
    order_before: OrderStatus,
    order_after: OrderStatus,
    restorations: list[InventoryRestoration],
    online: bool,
) -> RefundImpact:
    item_by_id = {item.ticket_id: item for item in items}
    passenger_ids = {item.snapshot.passenger_id for item in resolved}
    total_fee = (
        sum(item_by_id[item.row.id].fee_fen or 0 for item in resolved)
        if all(item_by_id[item.row.id].fee_fen is not None for item in resolved)
        else None
    )
    total_refund = (
        sum(item_by_id[item.row.id].refund_amount_fen or 0 for item in resolved)
        if all(item_by_id[item.row.id].refund_amount_fen is not None for item in resolved)
        else None
    )
    parts = [
        f"将退 {len(resolved)} 张模拟车票（{len(passenger_ids)} 人），"
        f"订单状态：{order_status_label(order_before)} → {order_status_label(order_after)}"
    ]
    if total_fee is not None and total_refund is not None:
        parts.append(
            f"手续费合计 {money_text(total_fee)}，应退合计 {money_text(total_refund)}"
        )
    else:
        parts.append("手续费或应退金额待核实，不报确定金额")
    if restorations:
        count = sum(item.restore_count for item in restorations)
        parts.append(f"确认时返还对应本地模拟库存 {count} 张（按条件更新余量）")
    if online:
        parts.append("在线来源仅作票据快照记录，不修改在线库存")
    parts.append("其他票保持不变；不产生真实退款或真实库存变更")
    return RefundImpact(
        ticket_ids=[item.row.id for item in resolved],
        ticket_count=len(resolved),
        passenger_count=len(passenger_ids),
        segment_positions=sorted({item.snapshot.segment_position for item in resolved}),
        order_status_before=order_before,
        order_status_after=order_after,
        local_inventory_restorations=restorations,
        online_snapshot_only=online,
        modifies_online_inventory=False,
        real_payment=False,
        summary="；".join(parts) + "。",
    )


def estimate_refund(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
    now: datetime,
) -> EstimateFeeData:
    now_utc = to_utc(now)
    order, resolved = resolve_refund_targets(
        session, order_id=order_id, ticket_ids=ticket_ids
    )
    rule_resolution: RefundRuleResolution = load_verified_refund_rule(session, now_utc)
    rule = rule_resolution.rule
    statuses = _all_order_ticket_statuses(session, order.id, now_utc)
    order_before = compute_order_status([status for _, status in statuses])
    items: list[FeeItem] = []
    for ticket in resolved:
        snap = ticket.snapshot
        if ticket.row.status != "ISSUED":
            items.append(
                _fee_item(
                    ticket,
                    fee_fen=None,
                    refund_amount_fen=None,
                    rule_version=None,
                    reason_code="TICKET_NOT_REFUNDABLE",
                    message=(
                        f"票据当前状态为 {ticket.row.status}，只有已出票（ISSUED）的票可办理退票"
                    ),
                )
            )
            continue
        if rule is None:
            items.append(
                _fee_item(
                    ticket,
                    fee_fen=None,
                    refund_amount_fen=None,
                    rule_version=None,
                    reason_code=rule_resolution.reason_code or "REFUND_RULE_UNAVAILABLE",
                    message=rule_resolution.message or "退票费率规则不可用，无法给出确定金额",
                )
            )
            continue
        assessed = assess_refund_fee(
            price_fen=snap.price_fen,
            departure_at=snap.departure_at,
            now=now_utc,
            rule=rule,
            replaced=ticket.row.replaces_ticket_id is not None,
        )
        if not assessed.eligible or assessed.fee_fen is None or assessed.refund_amount_fen is None:
            items.append(
                _fee_item(
                    ticket,
                    fee_fen=None,
                    refund_amount_fen=None,
                    rule_version=assessed.rule_version,
                    reason_code=assessed.reason_code or "REFUND_FEE_UNKNOWN",
                    message=assessed.message or "退票条件不完整，不报确定金额",
                )
            )
        else:
            items.append(
                _fee_item(
                    ticket,
                    fee_fen=assessed.fee_fen,
                    refund_amount_fen=assessed.refund_amount_fen,
                    rule_version=assessed.rule_version,
                )
            )
    all_known = all(
        item.fee_fen is not None and item.refund_amount_fen is not None for item in items
    )
    total_fee = sum(item.fee_fen or 0 for item in items) if all_known else None
    total_refund = sum(item.refund_amount_fen or 0 for item in items) if all_known else None
    segments = build_segments(resolved, items)
    impact: RefundImpact | None = None
    impact_reason: tuple[str, str] | None = None
    if all(ticket.row.status == "ISSUED" for ticket in resolved):
        try:
            restorations, online = local_restoration_entries(session, resolved)
        except QuoteConditionError as error:
            impact_reason = (error.code, error.message)
        else:
            order_after = _status_after_refund(
                statuses, {ticket.row.id for ticket in resolved}
            )
            impact = build_impact(
                resolved=resolved,
                items=items,
                order_before=order_before,
                order_after=order_after,
                restorations=restorations,
                online=online,
            )
    reason_code: str | None = None
    message: str | None = None
    if not all_known:
        first_unknown = next(item for item in items if item.fee_fen is None)
        reason_code = first_unknown.reason_code or "REFUND_FEE_UNKNOWN"
        message = first_unknown.message or "退票条件或费率不完整，不报确定金额"
    elif impact_reason is not None:
        reason_code, message = impact_reason
    return EstimateFeeData(
        order_id=order.id,
        action="REFUND",
        items=items,
        total_fee_fen=total_fee,
        total_refund_fen=total_refund,
        fee_rule_version=rule.version if rule is not None else None,
        fee_rule_source=rule.source_label if rule is not None else None,
        segments=segments,
        impact=impact,
        reason_code=reason_code,
        message=message,
    )


def build_refund_quote(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
    now: datetime,
) -> tuple[RefundQuote, Order]:
    now_utc = to_utc(now)
    order, resolved = resolve_refund_targets(
        session, order_id=order_id, ticket_ids=ticket_ids
    )
    for ticket in resolved:
        if ticket.row.status != "ISSUED":
            raise TicketValidationError(
                f"票据（{ticket.snapshot.passenger_name} 第{ticket.snapshot.segment_position}段）"
                f"当前状态为 {ticket.row.status}，只有已出票（ISSUED）的票可办理退票",
                "TICKET_NOT_REFUNDABLE",
            )
    resolution = load_verified_refund_rule(session, now_utc)
    rule = resolution.rule
    if rule is None:
        raise QuoteConditionError(
            resolution.reason_code or "REFUND_RULE_UNAVAILABLE",
            resolution.message or "退票费率规则不可用，无法给出确定金额",
            retryable=False,
        )
    items: list[FeeItem] = []
    quote_tickets: list[RefundQuoteTicket] = []
    for ticket in resolved:
        snap = ticket.snapshot
        assessed = assess_refund_fee(
            price_fen=snap.price_fen,
            departure_at=snap.departure_at,
            now=now_utc,
            rule=rule,
            replaced=ticket.row.replaces_ticket_id is not None,
        )
        if not assessed.eligible or assessed.fee_fen is None or assessed.refund_amount_fen is None:
            raise TicketValidationError(
                assessed.message or "退票条件不完整，无法给出确定退票费",
                assessed.reason_code or "REFUND_FEE_UNKNOWN",
            )
        items.append(
            _fee_item(
                ticket,
                fee_fen=assessed.fee_fen,
                refund_amount_fen=assessed.refund_amount_fen,
                rule_version=rule.version,
            )
        )
        quote_tickets.append(
            RefundQuoteTicket(
                ticket_id=ticket.row.id,
                passenger_id=snap.passenger_id,
                passenger_name=snap.passenger_name,
                passenger_position=snap.passenger_position,
                segment_position=snap.segment_position,
                leg_position=snap.leg_position,
                candidate_id=snap.candidate_id,
                train_number=snap.train_number,
                train_type=snap.train_type,
                origin_station_name=snap.origin_station.name,
                destination_station_name=snap.destination_station.name,
                origin_city=snap.origin_station.city,
                destination_city=snap.destination_station.city,
                departure_at=snap.departure_at,
                arrival_at=snap.arrival_at,
                seat_type=snap.seat_type,
                source=snap.source,
                price_fen=snap.price_fen,
                fee_fen=assessed.fee_fen,
                refund_amount_fen=assessed.refund_amount_fen,
                rule_version=rule.version,
            )
        )
    restorations, online = local_restoration_entries(session, resolved)
    statuses = _all_order_ticket_statuses(session, order.id, now_utc)
    order_before = compute_order_status([status for _, status in statuses])
    order_after = _status_after_refund(statuses, {ticket.row.id for ticket in resolved})
    segments = build_segments(resolved, items)
    impact = build_impact(
        resolved=resolved,
        items=items,
        order_before=order_before,
        order_after=order_after,
        restorations=restorations,
        online=online,
    )
    passengers: list[RefundQuotePassenger] = []
    seen_passengers: set[uuid.UUID] = set()
    for ticket in sorted(resolved, key=lambda row: row.snapshot.passenger_position):
        snap = ticket.snapshot
        if snap.passenger_id in seen_passengers:
            continue
        seen_passengers.add(snap.passenger_id)
        passengers.append(
            RefundQuotePassenger(
                passenger_id=snap.passenger_id,
                display_name=snap.passenger_name,
                position=snap.passenger_position,
            )
        )
    total_price = sum(ticket.snapshot.price_fen for ticket in resolved)
    total_fee = sum(item.fee_fen or 0 for item in items)
    total_refund = sum(item.refund_amount_fen or 0 for item in items)
    quote = RefundQuote(
        order_id=order.id,
        order_number=order.order_number,
        order_status_before=order_before,
        order_status_after=order_after,
        tickets=quote_tickets,
        passengers=passengers,
        total_price_fen=total_price,
        total_fee_fen=total_fee,
        total_refund_fen=total_refund,
        rule_version=rule.version,
        rule_source=rule.source_label,
        segments=segments,
        impact=impact,
        evaluated_at=now_utc,
    )
    return quote, order


__all__ = [
    "build_impact",
    "build_refund_quote",
    "build_segments",
    "estimate_refund",
]
