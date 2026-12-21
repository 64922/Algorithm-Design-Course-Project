"""退票费用试算、退票报价与影响契约（严格 Pydantic，不依赖 schemas.py）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.railway.enums import DataSource, SeatType, TrainType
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

    @field_validator("departure_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value, "出发时间")


class InventoryRestoration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    restore_count: int = Field(ge=1, le=10)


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

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value

    @model_validator(mode="after")
    def _require_replacement_for_change(self) -> EstimateFeeInput:
        if self.action == "CHANGE" and self.replacement_id is None:
            raise ValueError("改签试算必须指定替代车次")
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
        if set(ids) != set(self.impact.ticket_ids):
            raise ValueError("退票影响票集与报价不一致")
        if any(item.rule_version != self.rule_version for item in self.tickets):
            raise ValueError("退票报价规则版本不一致")
        passenger_ids = [item.passenger_id for item in self.passengers]
        if len(set(passenger_ids)) != len(passenger_ids):
            raise ValueError("退票报价乘车人不能重复")
        if set(ids) != {tid for seg in self.segments for tid in seg.ticket_ids}:
            raise ValueError("退票分段影响必须覆盖全部目标票")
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
]
