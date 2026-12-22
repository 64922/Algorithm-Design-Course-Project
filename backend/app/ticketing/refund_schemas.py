"""退票费用试算、退票报价与影响契约（严格 Pydantic，不依赖 schemas.py）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.railway.enums import DataSource, SeatType, TrainType
from app.ticketing.change_schemas import (
    ChangeImpact,
    ChangeSegmentImpact,
    TicketReplacement,
    ensure_replacements_match,
)
from app.ticketing.inventory_schemas import InventoryRestoration
from app.tool_contract import ToolResult

RefundOrderStatus = Literal["ISSUED", "PARTIALLY_REFUNDED", "REFUNDED", "COMPLETED"]


def _utc(value: datetime, label: str = "时间") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label}必须包含时区信息")
    return value.astimezone(UTC)


class FeeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    fee_fen: int | None = Field(default=None, ge=0)
    rule_version: str | None = None
    passenger_name: str | None = None
    passenger_position: int | None = Field(default=None, ge=1, le=5)
    segment_position: int | None = Field(default=None, ge=1, le=4)
    leg_position: int | None = Field(default=None, ge=1, le=2)
    train_number: str | None = None
    origin_station_name: str | None = None
    destination_station_name: str | None = None
    departure_at: datetime | None = None
    seat_type: SeatType | None = None
    source: DataSource | None = None
    price_fen: int | None = Field(default=None, ge=0)
    refund_amount_fen: int | None = Field(default=None, ge=0)
    reason_code: str | None = None
    message: str | None = None
    new_price_fen: int | None = Field(default=None, ge=0)
    price_difference_fen: int | None = None
    settlement_fen: int | None = None
    new_candidate_id: uuid.UUID | None = None
    new_train_number: str | None = None
    new_train_type: TrainType | None = None
    new_origin_station_name: str | None = None
    new_destination_station_name: str | None = None
    new_departure_at: datetime | None = None
    new_arrival_at: datetime | None = None
    new_seat_type: SeatType | None = None
    new_source: DataSource | None = None
    change_fee_fen: int | None = Field(default=None, ge=0)
    difference_refund_fee_fen: int | None = Field(default=None, ge=0)

    @field_validator("departure_at", "new_departure_at", "new_arrival_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)

    @model_validator(mode="after")
    def _fee_breakdown(self) -> FeeItem:
        if self.change_fee_fen is not None or self.difference_refund_fee_fen is not None:
            if self.change_fee_fen is None or self.difference_refund_fee_fen is None:
                raise ValueError("改签手续费构成字段必须同时出现")
            if self.fee_fen is None:
                raise ValueError("改签手续费未知时不能给出费用构成")
            if self.fee_fen != self.change_fee_fen + self.difference_refund_fee_fen:
                raise ValueError("手续费不等于改签手续费与差额退票费之和")
        return self


class RefundSegmentImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_position: int = Field(ge=1, le=4)
    leg_positions: list[int] = Field(default_factory=list)
    ticket_ids: list[uuid.UUID] = Field(default_factory=list)
    passenger_names: list[str] = Field(default_factory=list)
    ticket_count: int = Field(ge=1)
    total_price_fen: int | None = Field(default=None, ge=0)
    total_fee_fen: int | None = Field(default=None, ge=0)
    total_refund_fen: int | None = Field(default=None, ge=0)
    summary: str = Field(min_length=1, max_length=800)


class RefundImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    ticket_count: int = Field(ge=1)
    passenger_count: int = Field(ge=1, le=5)
    segment_positions: list[int] = Field(default_factory=list)
    order_status_before: RefundOrderStatus
    order_status_after: RefundOrderStatus
    local_inventory_restorations: list[InventoryRestoration] = Field(default_factory=list)
    online_snapshot_only: bool = False
    modifies_online_inventory: bool = False
    real_payment: bool = False
    summary: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def _ticket_consistency(self) -> RefundImpact:
        if len(set(self.ticket_ids)) != len(self.ticket_ids):
            raise ValueError("退票影响目标票不能重复")
        if self.ticket_count != len(self.ticket_ids):
            raise ValueError("退票影响票数不一致")
        if self.modifies_online_inventory:
            raise ValueError("退票不修改在线库存")
        return self


class EstimateFeeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    action: Literal["REFUND", "CHANGE"]
    replacement_id: uuid.UUID | None = None
    replacement_seat_type: SeatType | None = None
    replacements: list[TicketReplacement] | None = None

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value

    @model_validator(mode="after")
    def _require_replacement_for_change(self) -> EstimateFeeInput:
        if self.action == "CHANGE":
            if self.replacements is not None:
                if self.replacement_id is not None or self.replacement_seat_type is not None:
                    raise ValueError("逐票替换对象不能与统一替代车次混用")
                ensure_replacements_match(self.ticket_ids, self.replacements)
            elif self.replacement_id is None:
                raise ValueError("改签试算必须指定替代车次")
        elif self.replacements is not None or self.replacement_seat_type is not None:
            raise ValueError("退票试算不接受替代车次")
        return self


class EstimateFeeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    action: Literal["REFUND", "CHANGE"]
    items: list[FeeItem] = Field(default_factory=list)
    total_fee_fen: int | None = Field(default=None, ge=0)
    total_refund_fen: int | None = Field(default=None, ge=0)
    fee_rule_version: str | None = None
    fee_rule_source: str | None = None
    segments: list[RefundSegmentImpact] = Field(default_factory=list)
    impact: RefundImpact | None = None
    reason_code: str | None = None
    message: str | None = None
    total_price_difference_fen: int | None = None
    total_settlement_fen: int | None = None
    settlement_direction: Literal["PAY", "REFUND", "EVEN"] | None = None
    change_segments: list[ChangeSegmentImpact] = Field(default_factory=list)
    change_impact: ChangeImpact | None = None
    total_change_fee_fen: int | None = Field(default=None, ge=0)
    total_difference_refund_fee_fen: int | None = Field(default=None, ge=0)
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None

    @model_validator(mode="after")
    def _change_fee_breakdown(self) -> EstimateFeeData:
        if self.action == "CHANGE":
            if (
                self.total_change_fee_fen is None
                or self.total_difference_refund_fee_fen is None
            ):
                if (
                    self.total_change_fee_fen is not None
                    or self.total_difference_refund_fee_fen is not None
                ):
                    raise ValueError("改签手续费构成合计不完整")
            elif (
                self.total_fee_fen is None
                or self.total_fee_fen
                != self.total_change_fee_fen + self.total_difference_refund_fee_fen
            ):
                raise ValueError("手续费合计不等于改签手续费与差额退票费之和")
            if (self.difference_fee_rule_version is None) != (
                self.difference_fee_rule_source is None
            ):
                raise ValueError("差额退票费规则版本与来源必须同时出现")
            if (
                self.total_fee_fen is None
                and self.total_change_fee_fen is not None
            ):
                raise ValueError("手续费合计未知时不能给出费用构成合计")
        elif (
            self.total_change_fee_fen is not None
            or self.total_difference_refund_fee_fen is not None
            or self.difference_fee_rule_version is not None
            or self.difference_fee_rule_source is not None
        ):
            raise ValueError("退票试算不接受改签手续费构成字段")
        return self


class EstimateFeeOutput(ToolResult[EstimateFeeData]):
    pass


class PrepareRefundInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value


class RefundQuotePassenger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passenger_id: uuid.UUID
    display_name: str = Field(min_length=1, max_length=64)
    position: int = Field(ge=1, le=5)


class RefundQuoteTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    passenger_id: uuid.UUID
    passenger_name: str = Field(min_length=1, max_length=64)
    passenger_position: int = Field(ge=1, le=5)
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    candidate_id: uuid.UUID
    train_number: str = Field(min_length=1)
    train_type: TrainType
    origin_station_name: str
    destination_station_name: str
    origin_city: str
    destination_city: str
    departure_at: datetime
    arrival_at: datetime
    seat_type: SeatType
    source: DataSource
    price_fen: int = Field(ge=0)
    fee_fen: int = Field(ge=0)
    refund_amount_fen: int = Field(ge=0)
    rule_version: str = Field(min_length=1)

    @field_validator("departure_at", "arrival_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _amounts(self) -> RefundQuoteTicket:
        if self.fee_fen + self.refund_amount_fen != self.price_fen:
            raise ValueError("退票手续费与应退金额之和不等于票面金额")
        if self.arrival_at <= self.departure_at:
            raise ValueError("到达时间必须晚于出发时间")
        return self


class RefundQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    order_number: str = Field(min_length=1, max_length=32)
    order_status_before: RefundOrderStatus
    order_status_after: RefundOrderStatus
    tickets: list[RefundQuoteTicket] = Field(min_length=1)
    passengers: list[RefundQuotePassenger] = Field(min_length=1)
    total_price_fen: int = Field(ge=0)
    total_fee_fen: int = Field(ge=0)
    total_refund_fen: int = Field(ge=0)
    rule_version: str = Field(min_length=1)
    rule_source: str = Field(min_length=1)
    segments: list[RefundSegmentImpact] = Field(min_length=1)
    impact: RefundImpact
    evaluated_at: datetime

    @field_validator("evaluated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _validate_consistency(self) -> RefundQuote:
        ids = [item.ticket_id for item in self.tickets]
        if len(set(ids)) != len(ids):
            raise ValueError("退票报价目标票不能重复")
        if self.total_price_fen != sum(item.price_fen for item in self.tickets):
            raise ValueError("退票报价票面合计不一致")
        if self.total_fee_fen != sum(item.fee_fen for item in self.tickets):
            raise ValueError("退票报价手续费合计不一致")
        if self.total_refund_fen != sum(item.refund_amount_fen for item in self.tickets):
            raise ValueError("退票报价应退合计不一致")
        if any(item.rule_version != self.rule_version for item in self.tickets):
            raise ValueError("退票报价规则版本不一致")

        # 乘车人集合必须与票据中出现的乘车人一致，且姓名/序号逐项一致。
        if any(
            item.passenger_id not in {p.passenger_id for p in self.passengers}
            for item in self.tickets
        ):
            raise ValueError("退票报价票据乘车人不在乘客集合中")
        passenger_ids = [item.passenger_id for item in self.passengers]
        if len(set(passenger_ids)) != len(passenger_ids):
            raise ValueError("退票报价乘车人不能重复")
        passenger_by_id = {item.passenger_id: item for item in self.passengers}
        ticket_passenger_ids = {item.passenger_id for item in self.tickets}
        if ticket_passenger_ids != set(passenger_by_id):
            raise ValueError("退票报价乘客集合与票据乘车人不一致")
        for ticket in self.tickets:
            passenger = passenger_by_id[ticket.passenger_id]
            if (
                passenger.display_name != ticket.passenger_name
                or passenger.position != ticket.passenger_position
            ):
                raise ValueError("退票报价乘客姓名或位置与票据不一致")

        # 分段影响必须覆盖每个目标票恰好一次，并与票据字段/汇总一致。
        ticket_by_id = {item.ticket_id: item for item in self.tickets}
        seen_segments: set[int] = set()
        covered: list[uuid.UUID] = []
        for segment in self.segments:
            if segment.segment_position in seen_segments:
                raise ValueError("退票分段不能重复")
            seen_segments.add(segment.segment_position)
            expected_tickets = [
                item
                for item in self.tickets
                if item.segment_position == segment.segment_position
            ]
            if not expected_tickets:
                raise ValueError("退票分段没有对应目标票")
            expected_ids = {item.ticket_id for item in expected_tickets}
            if (
                len(segment.ticket_ids) != len(set(segment.ticket_ids))
                or set(segment.ticket_ids) != expected_ids
            ):
                raise ValueError("退票分段票集与报价不一致")
            if any(ticket_id not in ticket_by_id for ticket_id in segment.ticket_ids):
                raise ValueError("退票分段包含不存在的目标票")
            covered.extend(segment.ticket_ids)
            if segment.ticket_count != len(expected_tickets):
                raise ValueError("退票分段票数不一致")
            expected_legs = sorted({item.leg_position for item in expected_tickets})
            if segment.leg_positions != expected_legs:
                raise ValueError("退票分段区间与票据不一致")
            expected_names: list[str] = []
            for item in sorted(expected_tickets, key=lambda row: row.passenger_position):
                if item.passenger_name not in expected_names:
                    expected_names.append(item.passenger_name)
            if segment.passenger_names != expected_names:
                raise ValueError("退票分段乘客与票据不一致")
            expected_price = sum(item.price_fen for item in expected_tickets)
            expected_fee = sum(item.fee_fen for item in expected_tickets)
            expected_refund = sum(item.refund_amount_fen for item in expected_tickets)
            if segment.total_price_fen != expected_price:
                raise ValueError("退票分段票面合计不一致")
            if segment.total_fee_fen is None or segment.total_fee_fen != expected_fee:
                raise ValueError("退票分段手续费合计不一致")
            if (
                segment.total_refund_fen is None
                or segment.total_refund_fen != expected_refund
            ):
                raise ValueError("退票分段应退合计不一致")
        if len(covered) != len(ids) or set(covered) != set(ids):
            raise ValueError("退票分段影响必须覆盖全部目标票")

        # 影响摘要必须与报价字段及本地/在线来源语义一致。
        if (
            self.impact.order_status_before != self.order_status_before
            or self.impact.order_status_after != self.order_status_after
        ):
            raise ValueError("退票影响订单状态与报价不一致")
        if self.impact.ticket_ids != ids:
            raise ValueError("退票影响票序与报价不一致")
        if self.impact.ticket_count != len(self.tickets):
            raise ValueError("退票影响票数与报价不一致")
        if self.impact.passenger_count != len(self.passengers):
            raise ValueError("退票影响乘客数与报价不一致")
        if self.impact.segment_positions != sorted(
            {item.segment_position for item in self.tickets}
        ):
            raise ValueError("退票影响分段与报价不一致")
        if self.impact.real_payment:
            raise ValueError("退票不产生真实支付")
        has_online = any(item.source is DataSource.ONLINE_JISU for item in self.tickets)
        if self.impact.online_snapshot_only != has_online:
            raise ValueError("退票影响在线快照标记与票据来源不一致")
        restorations = self.impact.local_inventory_restorations
        restoration_keys = [
            (
                restoration.service_id,
                restoration.candidate_id,
                restoration.seat_type,
                restoration.segment_position,
                restoration.leg_position,
            )
            for restoration in restorations
        ]
        if len(set(restoration_keys)) != len(restoration_keys):
            raise ValueError("退票本地库存返还条目不能重复")
        expected_restorations: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        for ticket in self.tickets:
            if ticket.source is not DataSource.LOCAL_SIMULATED:
                continue
            key = (
                ticket.candidate_id,
                ticket.seat_type,
                ticket.segment_position,
                ticket.leg_position,
            )
            expected_restorations[key] = expected_restorations.get(key, 0) + 1
        actual_restorations: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        for restoration in restorations:
            if restoration.service_id != restoration.candidate_id:
                raise ValueError("退票本地库存返还服务与候选不一致")
            key = (
                restoration.candidate_id,
                restoration.seat_type,
                restoration.segment_position,
                restoration.leg_position,
            )
            if key not in expected_restorations:
                raise ValueError("退票本地库存返还不属于本地模拟票据")
            actual_restorations[key] = restoration.restore_count
        if actual_restorations != expected_restorations:
            raise ValueError("退票本地库存返还数量与票据不一致")
        return self


__all__ = [
    "EstimateFeeData",
    "EstimateFeeInput",
    "EstimateFeeOutput",
    "FeeItem",
    "InventoryRestoration",
    "PrepareRefundInput",
    "RefundImpact",
    "RefundOrderStatus",
    "RefundQuote",
    "RefundQuotePassenger",
    "RefundQuoteTicket",
    "RefundSegmentImpact",
    "TicketReplacement",
]
