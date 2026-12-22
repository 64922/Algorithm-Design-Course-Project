"""改签试算、报价与候选车次的严格契约（不反向依赖 schemas.py）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.railway.enums import DataSource, SeatType, TrainType
from app.ticketing.change_rules import settlement_direction
from app.ticketing.inventory_schemas import (
    ChangeInventoryDeduction,
    InventoryRestoration,
)
from app.ticketing.refund_rules import (
    RULE_SOURCE_LABEL as REFUND_RULE_SOURCE_LABEL,
)
from app.ticketing.refund_rules import (
    RULE_VERSION as REFUND_RULE_VERSION,
)
from app.trips.schemas import StationSnapshot

ChangeOrderStatus = Literal["ISSUED", "PARTIALLY_REFUNDED", "REFUNDED", "COMPLETED"]
SettlementDirection = Literal["PAY", "REFUND", "EVEN"]


def _utc(value: datetime, label: str = "时间") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label}必须包含时区信息")
    return value.astimezone(UTC)


class TicketReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType


def ensure_replacements_match(
    ticket_ids: list[uuid.UUID], replacements: list[TicketReplacement]
) -> None:
    """校验逐票替换对象与目标票集一一对应且不重复。"""

    replaced = [item.ticket_id for item in replacements]
    if len(set(replaced)) != len(replaced):
        raise ValueError("逐票替换对象不能重复")
    if set(replaced) != set(ticket_ids) or len(replaced) != len(ticket_ids):
        raise ValueError("逐票替换对象必须与目标票集一一对应")


class PrepareChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    replacements: list[TicketReplacement] = Field(min_length=1)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value

    @model_validator(mode="after")
    def _match_replacements(self) -> PrepareChangeInput:
        replaced = [item.ticket_id for item in self.replacements]
        if len(set(replaced)) != len(replaced):
            raise ValueError("逐票替换对象不能重复")
        if set(replaced) != set(self.ticket_ids) or len(replaced) != len(self.ticket_ids):
            raise ValueError("逐票替换对象必须与目标票集一一对应")
        return self


class ChangeQuotePassenger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passenger_id: uuid.UUID
    display_name: str = Field(min_length=1, max_length=64)
    position: int = Field(ge=1, le=5)


class ChangeSegmentImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_position: int = Field(ge=1, le=4)
    leg_positions: list[int] = Field(default_factory=list)
    ticket_ids: list[uuid.UUID] = Field(default_factory=list)
    passenger_names: list[str] = Field(default_factory=list)
    ticket_count: int = Field(ge=1)
    total_old_price_fen: int | None = Field(default=None, ge=0)
    total_new_price_fen: int | None = Field(default=None, ge=0)
    total_fee_fen: int | None = Field(default=None, ge=0)
    total_price_difference_fen: int | None = None
    total_settlement_fen: int | None = None
    summary: str = Field(min_length=1, max_length=1200)


class ChangeImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    ticket_count: int = Field(ge=1)
    passenger_count: int = Field(ge=1, le=5)
    segment_positions: list[int] = Field(default_factory=list)
    order_status_before: ChangeOrderStatus
    order_status_after: ChangeOrderStatus
    local_inventory_restorations: list[InventoryRestoration] = Field(default_factory=list)
    local_inventory_deductions: list[ChangeInventoryDeduction] = Field(default_factory=list)
    online_snapshot_only: bool = False
    modifies_online_inventory: bool = False
    real_payment: bool = False
    summary: str = Field(min_length=1, max_length=1400)

    @model_validator(mode="after")
    def _ticket_consistency(self) -> ChangeImpact:
        if len(set(self.ticket_ids)) != len(self.ticket_ids):
            raise ValueError("改签影响目标票不能重复")
        if self.ticket_count != len(self.ticket_ids):
            raise ValueError("改签影响票数不一致")
        if self.modifies_online_inventory:
            raise ValueError("改签不修改在线库存")
        if self.real_payment:
            raise ValueError("改签不产生真实支付")
        return self


class ChangeQuoteTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    passenger_id: uuid.UUID
    passenger_name: str = Field(min_length=1, max_length=64)
    passenger_position: int = Field(ge=1, le=5)
    trip_id: uuid.UUID
    trip_title: str = Field(min_length=1, max_length=200)
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    candidate_id: uuid.UUID
    train_number: str = Field(min_length=1)
    train_type: TrainType
    origin_station: StationSnapshot
    destination_station: StationSnapshot
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seat_type: SeatType
    source: DataSource
    price_fen: int = Field(ge=0)
    new_candidate_id: uuid.UUID
    new_train_number: str = Field(min_length=1)
    new_train_type: TrainType
    new_origin_station: StationSnapshot
    new_destination_station: StationSnapshot
    new_departure_at: datetime
    new_arrival_at: datetime
    new_duration_minutes: int = Field(ge=0)
    new_seat_type: SeatType
    new_source: DataSource
    new_price_fen: int = Field(ge=0)
    new_queried_at: datetime
    fee_fen: int = Field(ge=0)
    change_fee_fen: int = Field(ge=0)
    difference_refund_fee_fen: int = Field(ge=0)
    price_difference_fen: int
    settlement_fen: int
    rule_version: str = Field(min_length=1)

    @field_validator(
        "departure_at",
        "arrival_at",
        "new_departure_at",
        "new_arrival_at",
        "new_queried_at",
    )
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _consistent(self) -> ChangeQuoteTicket:
        if self.arrival_at <= self.departure_at:
            raise ValueError("原票到达时间必须晚于出发时间")
        if self.new_arrival_at <= self.new_departure_at:
            raise ValueError("新票到达时间必须晚于出发时间")
        if self.price_difference_fen != self.new_price_fen - self.price_fen:
            raise ValueError("改签价差不等于新票与原票票面之差")
        if self.settlement_fen != self.price_difference_fen + self.fee_fen:
            raise ValueError("改签应补或应退金额不等于价差加手续费")
        if self.segment_position < 1 or self.leg_position < 1:
            raise ValueError("改签票据段或区间不合法")
        return self


class ChangeQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    order_number: str = Field(min_length=1, max_length=32)
    order_status_before: ChangeOrderStatus
    order_status_after: ChangeOrderStatus
    tickets: list[ChangeQuoteTicket] = Field(min_length=1)
    passengers: list[ChangeQuotePassenger] = Field(min_length=1)
    total_old_price_fen: int = Field(ge=0)
    total_new_price_fen: int = Field(ge=0)
    total_fee_fen: int = Field(ge=0)
    total_change_fee_fen: int = Field(ge=0)
    total_difference_refund_fee_fen: int = Field(ge=0)
    total_price_difference_fen: int
    total_settlement_fen: int
    settlement_direction: SettlementDirection
    rule_version: str = Field(min_length=1)
    rule_source: str = Field(min_length=1)
    difference_fee_rule_version: str | None = Field(default=None, min_length=1)
    difference_fee_rule_source: str | None = Field(default=None, min_length=1)
    segments: list[ChangeSegmentImpact] = Field(min_length=1)
    impact: ChangeImpact
    evaluated_at: datetime

    @field_validator("evaluated_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _validate_consistency(self) -> ChangeQuote:
        ids = [item.ticket_id for item in self.tickets]
        if len(set(ids)) != len(ids):
            raise ValueError("改签报价目标票不能重复")
        if any(item.rule_version != self.rule_version for item in self.tickets):
            raise ValueError("改签报价规则版本不一致")
        if self.total_old_price_fen != sum(item.price_fen for item in self.tickets):
            raise ValueError("改签报价原票合计不一致")
        if self.total_new_price_fen != sum(item.new_price_fen for item in self.tickets):
            raise ValueError("改签报价新票合计不一致")
        if self.total_fee_fen != sum(item.fee_fen for item in self.tickets):
            raise ValueError("改签报价手续费合计不一致")
        if self.total_change_fee_fen != sum(
            item.change_fee_fen for item in self.tickets
        ):
            raise ValueError("改签报价改签手续费合计不一致")
        if self.total_difference_refund_fee_fen != sum(
            item.difference_refund_fee_fen for item in self.tickets
        ):
            raise ValueError("改签报价差额退票费合计不一致")
        if self.total_fee_fen != (
            self.total_change_fee_fen + self.total_difference_refund_fee_fen
        ):
            raise ValueError("改签报价手续费合计不等于改签手续费与差额退票费之和")
        if self.total_price_difference_fen != sum(
            item.price_difference_fen for item in self.tickets
        ):
            raise ValueError("改签报价价差合计不一致")
        if self.total_settlement_fen != sum(item.settlement_fen for item in self.tickets):
            raise ValueError("改签报价应补应退合计不一致")
        expected_direction = settlement_direction(self.total_settlement_fen)
        if self.settlement_direction != expected_direction:
            raise ValueError("改签报价结算方向与合计不一致")
        charged_difference = any(
            item.difference_refund_fee_fen > 0 for item in self.tickets
        )
        if charged_difference:
            if (
                self.difference_fee_rule_version != REFUND_RULE_VERSION
                or self.difference_fee_rule_source != REFUND_RULE_SOURCE_LABEL
            ):
                raise ValueError("改签差额退票费规则版本或来源与已核验退票规则不一致")
        elif (
            self.difference_fee_rule_version is not None
            or self.difference_fee_rule_source is not None
        ):
            raise ValueError("未收取差额退票费时不应携带差额退票费规则版本或来源")

        passenger_ids = [item.passenger_id for item in self.passengers]
        if len(set(passenger_ids)) != len(passenger_ids):
            raise ValueError("改签报价乘车人不能重复")
        passenger_by_id = {item.passenger_id: item for item in self.passengers}
        if {item.passenger_id for item in self.tickets} != set(passenger_by_id):
            raise ValueError("改签报价乘客集合与票据乘车人不一致")
        for ticket in self.tickets:
            passenger = passenger_by_id[ticket.passenger_id]
            if (
                passenger.display_name != ticket.passenger_name
                or passenger.position != ticket.passenger_position
            ):
                raise ValueError("改签报价乘客姓名或位置与票据不一致")

        ticket_by_id = {item.ticket_id: item for item in self.tickets}
        seen_segments: set[int] = set()
        covered: list[uuid.UUID] = []
        for segment in self.segments:
            if segment.segment_position in seen_segments:
                raise ValueError("改签分段不能重复")
            seen_segments.add(segment.segment_position)
            expected_tickets = [
                item
                for item in self.tickets
                if item.segment_position == segment.segment_position
            ]
            if not expected_tickets:
                raise ValueError("改签分段没有对应目标票")
            expected_ids = {item.ticket_id for item in expected_tickets}
            if (
                len(segment.ticket_ids) != len(set(segment.ticket_ids))
                or set(segment.ticket_ids) != expected_ids
                or any(ticket_id not in ticket_by_id for ticket_id in segment.ticket_ids)
            ):
                raise ValueError("改签分段票集与报价不一致")
            covered.extend(segment.ticket_ids)
            if segment.ticket_count != len(expected_tickets):
                raise ValueError("改签分段票数不一致")
            if segment.leg_positions != sorted(
                {item.leg_position for item in expected_tickets}
            ):
                raise ValueError("改签分段区间与票据不一致")
            expected_names: list[str] = []
            for item in sorted(expected_tickets, key=lambda row: row.passenger_position):
                if item.passenger_name not in expected_names:
                    expected_names.append(item.passenger_name)
            if segment.passenger_names != expected_names:
                raise ValueError("改签分段乘客与票据不一致")
            if segment.total_old_price_fen != sum(
                item.price_fen for item in expected_tickets
            ):
                raise ValueError("改签分段原票合计不一致")
            if segment.total_new_price_fen != sum(
                item.new_price_fen for item in expected_tickets
            ):
                raise ValueError("改签分段新票合计不一致")
            if segment.total_fee_fen != sum(item.fee_fen for item in expected_tickets):
                raise ValueError("改签分段手续费合计不一致")
            if segment.total_price_difference_fen != sum(
                item.price_difference_fen for item in expected_tickets
            ):
                raise ValueError("改签分段价差合计不一致")
            if segment.total_settlement_fen != sum(
                item.settlement_fen for item in expected_tickets
            ):
                raise ValueError("改签分段结算合计不一致")
        if len(covered) != len(ids) or set(covered) != set(ids):
            raise ValueError("改签分段影响必须覆盖全部目标票")

        impact = self.impact
        if (
            impact.order_status_before != self.order_status_before
            or impact.order_status_after != self.order_status_after
            or impact.ticket_ids != ids
            or impact.ticket_count != len(self.tickets)
            or impact.passenger_count != len(self.passengers)
            or impact.segment_positions
            != sorted({item.segment_position for item in self.tickets})
        ):
            raise ValueError("改签影响与报价不一致")

        has_online = any(item.source is DataSource.ONLINE_JISU for item in self.tickets)
        if impact.online_snapshot_only != has_online:
            raise ValueError("改签在线快照标记与票据来源不一致")
        expected_restorations: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        expected_deductions: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        for ticket in self.tickets:
            if ticket.source is DataSource.LOCAL_SIMULATED:
                key = (
                    ticket.candidate_id,
                    ticket.seat_type,
                    ticket.segment_position,
                    ticket.leg_position,
                )
                expected_restorations[key] = expected_restorations.get(key, 0) + 1
            if ticket.new_source is DataSource.LOCAL_SIMULATED:
                key = (
                    ticket.new_candidate_id,
                    ticket.new_seat_type,
                    ticket.segment_position,
                    ticket.leg_position,
                )
                expected_deductions[key] = expected_deductions.get(key, 0) + 1
        restoration_keys = [
            (
                restoration.service_id,
                restoration.candidate_id,
                restoration.seat_type,
                restoration.segment_position,
                restoration.leg_position,
            )
            for restoration in impact.local_inventory_restorations
        ]
        if len(set(restoration_keys)) != len(restoration_keys):
            raise ValueError("改签本地库存返还条目不能重复")
        actual_restorations: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        for restoration in impact.local_inventory_restorations:
            if restoration.service_id != restoration.candidate_id:
                raise ValueError("改签本地库存返还服务与候选不一致")
            key = (
                restoration.candidate_id,
                restoration.seat_type,
                restoration.segment_position,
                restoration.leg_position,
            )
            if key not in expected_restorations:
                raise ValueError("改签本地库存返还不属于本地模拟旧票")
            actual_restorations[key] = restoration.restore_count
        if actual_restorations != expected_restorations:
            raise ValueError("改签本地库存返还数量与旧票不一致")
        deduction_keys = [
            (
                deduction.service_id,
                deduction.candidate_id,
                deduction.seat_type,
                deduction.segment_position,
                deduction.leg_position,
            )
            for deduction in impact.local_inventory_deductions
        ]
        if len(set(deduction_keys)) != len(deduction_keys):
            raise ValueError("改签本地库存扣减条目不能重复")
        actual_deductions: dict[tuple[uuid.UUID, SeatType, int, int], int] = {}
        for deduction in impact.local_inventory_deductions:
            if deduction.service_id != deduction.candidate_id:
                raise ValueError("改签本地库存扣减服务与候选不一致")
            key = (
                deduction.candidate_id,
                deduction.seat_type,
                deduction.segment_position,
                deduction.leg_position,
            )
            if key not in expected_deductions:
                raise ValueError("改签本地库存扣减不属于本地模拟新票")
            actual_deductions[key] = deduction.passenger_count
        if actual_deductions != expected_deductions:
            raise ValueError("改签本地库存扣减数量与新票不一致")
        return self


class ChangeCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: uuid.UUID
    train_number: str = Field(min_length=1)
    train_type: TrainType
    origin_station: StationSnapshot
    destination_station: StationSnapshot
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seat_type: SeatType
    price_fen: int = Field(ge=0)
    remaining: int = Field(ge=0)
    source: DataSource
    queried_at: datetime

    @field_validator("departure_at", "arrival_at", "queried_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _times(self) -> ChangeCandidate:
        if self.arrival_at <= self.departure_at:
            raise ValueError("替代车次到达时间必须晚于出发时间")
        return self


class ChangeCandidateListData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_id: uuid.UUID
    items: list[ChangeCandidate] = Field(default_factory=list)


__all__ = [
    "ChangeCandidate",
    "ChangeCandidateListData",
    "ChangeImpact",
    "ChangeInventoryDeduction",
    "ChangeOrderStatus",
    "ChangeQuote",
    "ChangeQuotePassenger",
    "ChangeQuoteTicket",
    "ChangeSegmentImpact",
    "InventoryRestoration",
    "PrepareChangeInput",
    "SettlementDirection",
    "TicketReplacement",
    "ensure_replacements_match",
]
