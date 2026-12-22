"""改签视图构建：试算明细、分段影响、订单状态与结算文案。"""

from __future__ import annotations

import uuid

from app.core.time import to_utc
from app.railway.enums import DataSource
from app.ticketing.change_schemas import (
    ChangeImpact,
    ChangeSegmentImpact,
)
from app.ticketing.change_support import ResolvedReplacement
from app.ticketing.inventory_schemas import (
    ChangeInventoryDeduction,
    InventoryRestoration,
)
from app.ticketing.orders import compute_order_status
from app.ticketing.refund_schemas import FeeItem
from app.ticketing.refund_support import (
    ResolvedTicket,
    _fee_item,
    money_text,
    order_status_label,
)
from app.ticketing.schemas import OrderStatus


def sum_optional(values: list[int | None]) -> int | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def status_after_change(
    statuses: list[tuple[uuid.UUID, str]], target_ids: set[uuid.UUID]
) -> OrderStatus:
    updated = [
        "CHANGED" if ticket_id in target_ids else status
        for ticket_id, status in statuses
    ]
    updated.extend("ISSUED" for _ in target_ids)
    return compute_order_status(updated)


def settlement_text(settlement_fen: int | None) -> str:
    if settlement_fen is None:
        return "待核实"
    if settlement_fen > 0:
        return f"应补 {money_text(settlement_fen)}"
    if settlement_fen < 0:
        return f"应退 {money_text(-settlement_fen)}"
    return "无需补退 ¥0.00"


def change_fee_item(
    resolved: ResolvedReplacement,
    *,
    fee_fen: int | None,
    change_fee_fen: int | None,
    difference_refund_fee_fen: int | None,
    price_difference_fen: int | None,
    settlement_fen: int | None,
    rule_version: str | None,
    reason_code: str | None = None,
    message: str | None = None,
) -> FeeItem:
    return _fee_item(
        resolved.ticket,
        fee_fen=fee_fen,
        refund_amount_fen=None,
        rule_version=rule_version,
        reason_code=reason_code,
        message=message,
    ).model_copy(
        update={
            "new_price_fen": resolved.new_price_fen,
            "change_fee_fen": change_fee_fen,
            "difference_refund_fee_fen": difference_refund_fee_fen,
            "price_difference_fen": price_difference_fen,
            "settlement_fen": settlement_fen,
            "new_candidate_id": resolved.service.id,
            "new_train_number": resolved.service.train_number,
            "new_train_type": resolved.new_train_type,
            "new_origin_station_name": resolved.origin_station.name,
            "new_destination_station_name": resolved.destination_station.name,
            "new_departure_at": to_utc(resolved.service.departure_at),
            "new_arrival_at": to_utc(resolved.service.arrival_at),
            "new_seat_type": resolved.replacement.seat_type,
            "new_source": DataSource.LOCAL_SIMULATED,
        }
    )


def change_error_item(
    ticket: ResolvedTicket,
    *,
    rule_version: str | None,
    reason_code: str,
    message: str,
) -> FeeItem:
    return _fee_item(
        ticket,
        fee_fen=None,
        refund_amount_fen=None,
        rule_version=rule_version,
        reason_code=reason_code,
        message=message,
    )


def build_change_segments(
    resolved: list[ResolvedTicket], items: list[FeeItem]
) -> list[ChangeSegmentImpact]:
    item_by_id = {item.ticket_id: item for item in items}
    grouped: dict[int, list[ResolvedTicket]] = {}
    for ticket in resolved:
        grouped.setdefault(ticket.snapshot.segment_position, []).append(ticket)
    segments: list[ChangeSegmentImpact] = []
    for position in sorted(grouped):
        tickets = grouped[position]
        leg_positions = sorted({item.snapshot.leg_position for item in tickets})
        passenger_names: list[str] = []
        for item in sorted(tickets, key=lambda row: row.snapshot.passenger_position):
            if item.snapshot.passenger_name not in passenger_names:
                passenger_names.append(item.snapshot.passenger_name)
        total_old = sum(item.snapshot.price_fen for item in tickets)
        prices_new = [item_by_id[item.row.id].new_price_fen for item in tickets]
        fees = [item_by_id[item.row.id].fee_fen for item in tickets]
        change_fees = [item_by_id[item.row.id].change_fee_fen for item in tickets]
        difference_fees = [
            item_by_id[item.row.id].difference_refund_fee_fen for item in tickets
        ]
        diffs = [item_by_id[item.row.id].price_difference_fen for item in tickets]
        settlements = [item_by_id[item.row.id].settlement_fen for item in tickets]
        total_new = sum_optional(prices_new)
        total_fee = sum_optional(fees)
        total_change_fee = sum_optional(change_fees)
        total_difference_fee = sum_optional(difference_fees)
        total_diff = sum_optional(diffs)
        total_settlement = sum_optional(settlements)
        summary = (
            f"第 {position} 段（区间 {'、'.join(str(v) for v in leg_positions)}）："
            f"改签 {len(tickets)} 张票（{'、'.join(passenger_names)}），"
            f"原票合计 {money_text(total_old)}，新票合计 {money_text(total_new)}，"
            f"手续费 {money_text(total_fee)}（改签手续费 {money_text(total_change_fee)}"
            f" + 差额退票费 {money_text(total_difference_fee)}），"
            f"价差 {money_text(total_diff)}，"
            f"结算 {settlement_text(total_settlement)}；"
            "确认后原票转为已改签并生成关联新票，其他票保持不变"
        )
        segments.append(
            ChangeSegmentImpact(
                segment_position=position,
                leg_positions=leg_positions,
                ticket_ids=[item.row.id for item in tickets],
                passenger_names=passenger_names,
                ticket_count=len(tickets),
                total_old_price_fen=total_old,
                total_new_price_fen=total_new,
                total_fee_fen=total_fee,
                total_price_difference_fen=total_diff,
                total_settlement_fen=total_settlement,
                summary=summary,
            )
        )
    return segments


def build_change_impact(
    *,
    resolved: list[ResolvedTicket],
    order_before: OrderStatus,
    order_after: OrderStatus,
    restorations: list[InventoryRestoration],
    deductions: list[ChangeInventoryDeduction],
    online: bool,
    total_fee: int | None,
    total_diff: int | None,
    total_settlement: int | None,
    total_change_fee: int | None = None,
    total_difference_refund_fee: int | None = None,
    difference_fee_rule_version: str | None = None,
    difference_fee_rule_source: str | None = None,
) -> ChangeImpact:
    passenger_ids = {item.snapshot.passenger_id for item in resolved}
    parts = [
        f"将改签 {len(resolved)} 张模拟车票（{len(passenger_ids)} 人），"
        f"订单状态：{order_status_label(order_before)} → {order_status_label(order_after)}"
    ]
    if (
        total_fee is not None
        and total_diff is not None
        and total_settlement is not None
    ):
        parts.append(
            f"手续费合计 {money_text(total_fee)}"
            f"（改签手续费 {money_text(total_change_fee)}"
            f" + 差额退票费 {money_text(total_difference_refund_fee)}），"
            f"价差 {money_text(total_diff)}，"
            f"结算 {settlement_text(total_settlement)}"
        )
        if difference_fee_rule_version is not None:
            parts.append(
                f"差额退票费规则版本 {difference_fee_rule_version}"
                + (
                    f"（{difference_fee_rule_source}）"
                    if difference_fee_rule_source
                    else ""
                )
            )
    else:
        parts.append("改签费用或差额待核实，不报确定金额")
    if restorations:
        parts.append("确认时返还原票对应本地模拟库存")
    if deductions:
        parts.append("确认时扣减替代车次本地模拟库存")
    if online:
        parts.append("在线来源旧票仅作票据快照记录，不修改在线库存")
    parts.append("其他票保持不变；不产生真实支付或真实库存变更")
    return ChangeImpact(
        ticket_ids=[item.row.id for item in resolved],
        ticket_count=len(resolved),
        passenger_count=len(passenger_ids),
        segment_positions=sorted({item.snapshot.segment_position for item in resolved}),
        order_status_before=order_before,
        order_status_after=order_after,
        local_inventory_restorations=restorations,
        local_inventory_deductions=deductions,
        online_snapshot_only=online,
        modifies_online_inventory=False,
        real_payment=False,
        summary="；".join(parts) + "。",
    )


__all__ = [
    "build_change_impact",
    "build_change_segments",
    "change_error_item",
    "change_fee_item",
    "settlement_text",
    "status_after_change",
    "sum_optional",
]
