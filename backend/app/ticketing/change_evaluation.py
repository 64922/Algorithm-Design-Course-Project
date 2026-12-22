"""改签只读试算：逐票校验替代对象、已核验费率与新旧库存影响。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.railway.enums import SeatType
from app.ticketing.change_rules import (
    ChangeRuleResolution,
    assess_change_fee,
    load_verified_change_rule,
    settlement_direction,
)
from app.ticketing.change_schemas import (
    ChangeImpact,
    TicketReplacement,
)
from app.ticketing.change_support import (
    ResolvedReplacement,
    local_change_inventory_entries,
    replacement_map,
    resolve_change_targets,
    resolve_replacement,
    validate_change_inventory_feasibility,
)
from app.ticketing.change_view import (
    build_change_impact,
    build_change_segments,
    change_error_item,
    change_fee_item,
    status_after_change,
)
from app.ticketing.errors import QuoteConditionError
from app.ticketing.orders import all_order_ticket_statuses, compute_order_status, ticket_has_arrived
from app.ticketing.refund_rules import load_verified_refund_rule
from app.ticketing.refund_schemas import EstimateFeeData, FeeItem


def _direction(settlement_fen: int | None) -> str | None:
    if settlement_fen is None:
        return None
    return settlement_direction(settlement_fen)


def estimate_change(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
    replacement_id: uuid.UUID | None,
    replacement_seat_type: SeatType | None,
    replacements: list[TicketReplacement] | None,
    now: datetime,
) -> EstimateFeeData:
    now_utc = to_utc(now)
    order, resolved = resolve_change_targets(
        session, order_id=order_id, ticket_ids=ticket_ids
    )
    mapping = replacement_map(
        ticket_ids,
        replacement_id=replacement_id,
        replacement_seat_type=replacement_seat_type,
        replacements=replacements,
        default_seat_type={
            item.row.id: item.snapshot.seat_type for item in resolved
        },
    )
    rule_resolution: ChangeRuleResolution = load_verified_change_rule(session, now_utc)
    rule = rule_resolution.rule
    refund_resolution = load_verified_refund_rule(session, now_utc)
    statuses = all_order_ticket_statuses(session, order.id, now_utc)
    order_before = compute_order_status([status for _, status in statuses])
    items_by_id: dict[uuid.UUID, FeeItem] = {}
    resolved_replacements: list[ResolvedReplacement] = []
    for ticket in resolved:
        row = ticket.row
        arrived = ticket_has_arrived(ticket.snapshot, now_utc)
        if row.status != "ISSUED" or arrived:
            items_by_id[row.id] = change_error_item(
                ticket,
                rule_version=None,
                reason_code="TICKET_NOT_CHANGEABLE",
                message=("目标车次已到达，不能办理改签" if row.status == "ISSUED" else
                         f"票据当前状态为 {row.status}，只有已出票（ISSUED）的票可办理改签"),
            )
            continue
        if row.replaces_ticket_id is not None:
            items_by_id[row.id] = change_error_item(
                ticket,
                rule_version=None,
                reason_code="TICKET_ALREADY_CHANGED",
                message="每张车票只能办理一次改签，已改签生成的车票不能再次改签",
            )
            continue
        if rule is None:
            items_by_id[row.id] = change_error_item(
                ticket,
                rule_version=None,
                reason_code=(
                    rule_resolution.reason_code or "CHANGE_RULE_UNAVAILABLE"
                ),
                message=(
                    rule_resolution.message or "改签费率规则不可用，无法给出确定金额"
                ),
            )
            continue
        resolved_repl, error_code, error_message = resolve_replacement(
            session, ticket=ticket, replacement=mapping[row.id]
        )
        if resolved_repl is None:
            items_by_id[row.id] = change_error_item(
                ticket,
                rule_version=rule.version,
                reason_code=error_code or "DATA_UNAVAILABLE",
                message=error_message or "替代车次不可用，无法办理改签",
            )
            continue
        resolved_replacements.append(resolved_repl)
    count_by_key: dict[tuple[uuid.UUID, str], int] = {}
    for item in resolved_replacements:
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        count_by_key[key] = count_by_key.get(key, 0) + 1
    for item in resolved_replacements:
        ticket = item.ticket
        key = (item.replacement.candidate_id, item.replacement.seat_type.value)
        if item.remaining < count_by_key[key]:
            items_by_id[ticket.row.id] = change_error_item(
                ticket,
                rule_version=rule.version if rule is not None else None,
                reason_code="INVENTORY_INSUFFICIENT",
                message=(
                    f"余票不足：需要 {count_by_key[key]} 张，当前余量 {item.remaining}"
                ),
            )
            continue
        assert rule is not None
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
            error_message = assessed.message or "改签条件不完整，不报确定金额"
            if (
                assessed.reason_code == "REFUND_RULE_UNAVAILABLE"
                and refund_resolution.message
            ):
                error_message = refund_resolution.message
            items_by_id[ticket.row.id] = change_error_item(
                ticket,
                rule_version=assessed.rule_version,
                reason_code=assessed.reason_code or "CHANGE_FEE_UNKNOWN",
                message=error_message,
            )
            continue
        items_by_id[ticket.row.id] = change_fee_item(
            item,
            fee_fen=assessed.fee_fen,
            change_fee_fen=assessed.change_fee_fen,
            difference_refund_fee_fen=assessed.difference_refund_fee_fen,
            price_difference_fen=assessed.price_difference_fen,
            settlement_fen=assessed.settlement_fen,
            rule_version=assessed.rule_version,
        )
    final_items = [items_by_id[ticket.row.id] for ticket in resolved]
    all_known = all(
        item.fee_fen is not None
        and item.change_fee_fen is not None
        and item.difference_refund_fee_fen is not None
        and item.price_difference_fen is not None
        and item.settlement_fen is not None
        and item.new_price_fen is not None
        for item in final_items
    )
    total_fee = sum(item.fee_fen or 0 for item in final_items) if all_known else None
    total_change_fee = (
        sum(item.change_fee_fen or 0 for item in final_items)
        if all_known
        else None
    )
    total_difference_fee = (
        sum(item.difference_refund_fee_fen or 0 for item in final_items)
        if all_known
        else None
    )
    total_diff = (
        sum(item.price_difference_fen or 0 for item in final_items)
        if all_known
        else None
    )
    total_settlement = (
        sum(item.settlement_fen or 0 for item in final_items) if all_known else None
    )
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None
    if refund_resolution.rule is not None and any(
        (item.difference_refund_fee_fen or 0) > 0 for item in final_items
    ):
        difference_fee_rule_version = refund_resolution.rule.version
        difference_fee_rule_source = refund_resolution.rule.source_label
    segments = build_change_segments(resolved, final_items)
    impact: ChangeImpact | None = None
    impact_reason: tuple[str, str] | None = None
    if all_known and len(resolved_replacements) == len(resolved):
        try:
            restorations, deductions, online = local_change_inventory_entries(
                session, resolved_replacements
            )
            validate_change_inventory_feasibility(
                session, restorations=restorations, deductions=deductions
            )
        except QuoteConditionError as error:
            impact_reason = (error.code, error.message)
        else:
            order_after = status_after_change(
                statuses, {ticket.row.id for ticket in resolved}
            )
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
    reason_code: str | None = None
    message: str | None = None
    if not all_known:
        first_unknown = next(item for item in final_items if item.fee_fen is None)
        reason_code = first_unknown.reason_code or "CHANGE_FEE_UNKNOWN"
        message = first_unknown.message or "改签条件或费率不完整，不报确定金额"
    elif impact_reason is not None:
        reason_code, message = impact_reason
    return EstimateFeeData(
        order_id=order.id,
        action="CHANGE",
        items=final_items,
        total_fee_fen=total_fee,
        total_refund_fen=None,
        fee_rule_version=rule.version if rule is not None else None,
        fee_rule_source=rule.source_label if rule is not None else None,
        segments=[],
        impact=None,
        reason_code=reason_code,
        message=message,
        total_price_difference_fen=total_diff,
        total_settlement_fen=total_settlement,
        settlement_direction=_direction(total_settlement),
        change_segments=segments,
        change_impact=impact,
        total_change_fee_fen=total_change_fee,
        total_difference_refund_fee_fen=total_difference_fee,
        difference_fee_rule_version=difference_fee_rule_version,
        difference_fee_rule_source=difference_fee_rule_source,
    )


__all__ = ["estimate_change"]
