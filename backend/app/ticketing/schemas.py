"""票务领域严格 Pydantic 契约：报价、订单、票据快照、历史与待确认结果。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.railway.enums import DataSource, SeatType, TrainType
from app.ticketing.change_schemas import ChangeImpact, ChangeQuoteTicket
from app.ticketing.refund_schemas import (
    EstimateFeeData,
    EstimateFeeInput,
    EstimateFeeOutput,
    FeeItem,
    InventoryRestoration,
    PrepareRefundInput,
    RefundImpact,
    RefundQuote,
    RefundQuotePassenger,
    RefundQuoteTicket,
    RefundSegmentImpact,
)
from app.tool_contract import ToolResult
from app.trips.schemas import StationSnapshot

OrderStatus = Literal["ISSUED", "PARTIALLY_REFUNDED", "REFUNDED", "COMPLETED"]
TicketStatus = Literal["ISSUED", "REFUNDED", "CHANGED", "COMPLETED"]
PendingStatus = Literal[
    "PENDING", "CONFIRMED", "SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "INVALIDATED"
]
QuoteType = Literal["BOOKING", "REFUND", "CHANGE"]


def _utc(value: datetime, field_name: str = "时间") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name}必须包含时区信息")
    return value.astimezone(UTC)


def _unique_ids(values: list[uuid.UUID]) -> list[uuid.UUID]:
    if len(set(values)) != len(values):
        raise ValueError("ID 列表不能重复")
    return values


# ---- 报价 ----


class QuotePassenger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passenger_id: uuid.UUID
    display_name: str = Field(min_length=1, max_length=64)
    position: int = Field(ge=1, le=5)


class InventoryDeduction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    passenger_count: int = Field(ge=1, le=5)


class BookingImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_count: int = Field(default=1, ge=1)
    ticket_count: int = Field(ge=1)
    passenger_count: int = Field(ge=1, le=5)
    local_inventory_deductions: list[InventoryDeduction] = Field(default_factory=list)
    online_snapshot_only: bool = False
    modifies_online_inventory: bool = False
    real_payment: bool = False
    summary: str = Field(min_length=1, max_length=500)


class QuoteTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passenger_id: uuid.UUID
    passenger_name: str = Field(min_length=1, max_length=64)
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    train_number: str = Field(min_length=1)
    train_type: TrainType
    origin_station_name: str
    destination_station_name: str
    origin_city: str
    destination_city: str
    departure_at: datetime
    arrival_at: datetime
    seat_type: SeatType
    price_fen: int = Field(ge=0)
    source: DataSource
    candidate_id: uuid.UUID

    @field_validator("departure_at", "arrival_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


class QuoteData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: uuid.UUID
    quote_type: QuoteType
    targets: list[uuid.UUID] = Field(default_factory=list)
    fee_fen: int | None = Field(default=None, ge=0)
    difference_fen: int | None = None
    expires_at: datetime | None = None
    status: Literal["PENDING", "CANCELLED", "EXPIRED", "INVALIDATED"] = "PENDING"
    plan_id: uuid.UUID | None = None
    revision: int | None = Field(default=None, ge=1)
    option_id: uuid.UUID | None = None
    passengers: list[QuotePassenger] = Field(default_factory=list)
    tickets: list[QuoteTicket] = Field(default_factory=list)
    total_amount_fen: int | None = Field(default=None, ge=0)
    sources: list[DataSource] = Field(default_factory=list)
    impact: BookingImpact | None = None
    segment_positions: list[int] = Field(default_factory=list)
    order_id: uuid.UUID | None = None
    order_number: str | None = None
    fee_rule_version: str | None = None
    fee_rule_source: str | None = None
    refund_items: list[FeeItem] = Field(default_factory=list)
    refund_segments: list[RefundSegmentImpact] = Field(default_factory=list)
    refund_impact: RefundImpact | None = None
    change_items: list[ChangeQuoteTicket] = Field(default_factory=list)
    change_impact: ChangeImpact | None = None
    change_fee_fen: int | None = Field(default=None, ge=0)
    difference_refund_fee_fen: int | None = Field(default=None, ge=0)
    difference_fee_rule_version: str | None = None
    difference_fee_rule_source: str | None = None

    @field_validator("expires_at")
    @classmethod
    def _expiry_aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)


class PrepareBookingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    option_id: uuid.UUID
    passenger_ids: list[uuid.UUID] = Field(min_length=1, max_length=5)
    segment_positions: list[int] | None = None

    @field_validator("passenger_ids")
    @classmethod
    def _unique_passengers(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)

    @field_validator("segment_positions", mode="before")
    @classmethod
    def _valid_segment_positions(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, list) or not 1 <= len(value) <= 4:
            raise ValueError("segment_positions 必须包含 1 至 4 个行程段")
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 4:
                raise ValueError("segment_positions 必须是 1 至 4 的正整数")
        if len(set(value)) != len(value):
            raise ValueError("segment_positions 不能重复")
        return sorted(value)


class PrepareBookingOutput(ToolResult[QuoteData]):
    pass


class PrepareRefundOutput(ToolResult[QuoteData]):
    pass


class TicketDraft(BaseModel):
    """报价与确认复核使用的完整票据草稿（含站点快照与计划来源）。"""

    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    trip_title: str = Field(min_length=1, max_length=200)
    passenger_id: uuid.UUID
    passenger_name: str = Field(min_length=1, max_length=64)
    passenger_position: int = Field(ge=1, le=5)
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
    price_fen: int = Field(ge=0)
    source: DataSource
    queried_at: datetime

    @field_validator("departure_at", "arrival_at", "queried_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _validate_times(self) -> TicketDraft:
        if self.arrival_at <= self.departure_at:
            raise ValueError("到达时间必须晚于出发时间")
        if self.origin_station.station_code == self.destination_station.station_code:
            raise ValueError("出发站与到达站不能相同")
        return self


class BookingQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    revision: int = Field(ge=1)
    option_id: uuid.UUID
    result_set_id: uuid.UUID
    trip_title: str = Field(min_length=1, max_length=200)
    passengers: list[QuotePassenger] = Field(min_length=1, max_length=5)
    tickets: list[TicketDraft] = Field(min_length=1)
    total_amount_fen: int = Field(ge=0)
    sources: list[DataSource] = Field(min_length=1)
    impact: BookingImpact
    segment_positions: list[int] | None = None

    @field_validator("segment_positions")
    @classmethod
    def _quote_segment_positions(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 4 or len(set(value)) != len(value):
            raise ValueError("报价所选行程段不合法")
        if any(
            isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 4
            for item in value
        ):
            raise ValueError("报价所选行程段不合法")
        return sorted(value)

    @model_validator(mode="after")
    def _validate_consistency(self) -> BookingQuote:
        passenger_ids = [item.passenger_id for item in self.passengers]
        if len(set(passenger_ids)) != len(passenger_ids):
            raise ValueError("报价乘车人不能重复")
        expected = len(self.passengers) * self._leg_count()
        if len(self.tickets) != expected:
            raise ValueError("报价票据数量必须等于乘车人数乘以乘车区间数")
        if self.total_amount_fen != sum(item.price_fen for item in self.tickets):
            raise ValueError("报价总价与票面金额不一致")
        if any(item.passenger_id not in passenger_ids for item in self.tickets):
            raise ValueError("票据乘车人不在报价所选乘车人中")
        if self.impact.ticket_count != len(self.tickets):
            raise ValueError("报价影响票数不一致")
        actual_segments = sorted({item.segment_position for item in self.tickets})
        if self.segment_positions is not None and self.segment_positions != actual_segments:
            raise ValueError("报价所选行程段与票据不一致")
        return self

    def _leg_count(self) -> int:
        return len({(item.segment_position, item.leg_position) for item in self.tickets})


class TicketSnapshot(BaseModel):
    """出票时固化的不可变票面快照；计划或昵称后续变化不修改。"""

    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    trip_title: str = Field(min_length=1, max_length=200)
    passenger_id: uuid.UUID
    passenger_name: str = Field(min_length=1, max_length=64)
    passenger_position: int = Field(ge=1, le=5)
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
    price_fen: int = Field(ge=0)
    source: DataSource
    queried_at: datetime
    issued_at: datetime

    @field_validator("departure_at", "arrival_at", "queried_at", "issued_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


# ---- 订单摘要、票据记录、历史 ----


class OrderSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    order_number: str = Field(min_length=1, max_length=32)
    status: OrderStatus
    created_at: datetime
    trip_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=200)
    route_cities: list[str] = Field(default_factory=list)
    departure_date: date | None = None
    end_date: date | None = None
    passenger_names: list[str] = Field(default_factory=list)
    ticket_count: int = Field(ge=0)
    total_amount_fen: int = Field(ge=0)

    @field_validator("created_at")
    @classmethod
    def _created_aware(cls, value: datetime) -> datetime:
        return _utc(value)


class OrderTicketSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    order_id: uuid.UUID
    passenger_id: uuid.UUID
    passenger_name: str
    passenger_position: int = Field(ge=1, le=5)
    status: TicketStatus
    price_fen: int = Field(ge=0)
    issued_at: datetime
    replaces_ticket_id: uuid.UUID | None = None
    trip_id: uuid.UUID | None = None
    trip_title: str
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    candidate_id: uuid.UUID
    train_number: str
    train_type: TrainType
    origin_station: StationSnapshot
    destination_station: StationSnapshot
    departure_at: datetime
    arrival_at: datetime
    duration_minutes: int = Field(ge=0)
    seat_type: SeatType
    source: DataSource
    queried_at: datetime

    @field_validator("issued_at", "departure_at", "arrival_at", "queried_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


class OrderEventRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID
    order_id: uuid.UUID
    operation_id: uuid.UUID
    event_type: str = Field(min_length=1, max_length=32)
    ticket_ids: list[uuid.UUID] = Field(default_factory=list)
    amount_fen: int | None = Field(default=None, ge=0)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


class ListOrdersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus | None = None
    departure_date: date | None = None
    query: str | None = Field(default=None, max_length=200)

    @field_validator("query")
    @classmethod
    def _trim_query(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ListOrdersData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[OrderSummary] = Field(default_factory=list)


class ListOrdersOutput(ToolResult[ListOrdersData]):
    pass


class GetOrderDetailsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID


class GetOrderDetailsData(OrderSummary):
    tickets: list[OrderTicketSnapshot] = Field(default_factory=list)
    history: list[OrderEventRecord] = Field(default_factory=list)


class GetOrderDetailsOutput(ToolResult[GetOrderDetailsData]):
    pass


class PendingResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: uuid.UUID
    status: Literal["SUCCEEDED", "FAILED", "EXPIRED", "INVALIDATED", "CANCELLED"]
    order_id: uuid.UUID | None = None
    order_number: str | None = None
    ticket_count: int | None = Field(default=None, ge=0)
    total_amount_fen: int | None = Field(default=None, ge=0)
    fee_fen: int | None = Field(default=None, ge=0)
    rule_version: str | None = None
    reason_code: str | None = None
    message: str
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _utc(value)


class ConfirmationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: uuid.UUID
    status: PendingStatus
    succeeded: bool
    already_succeeded: bool = False
    order: GetOrderDetailsData | None = None
    reason_code: str | None = None
    message: str
    retryable: bool = False


__all__ = [
    "BookingImpact",
    "BookingQuote",
    "ConfirmationResult",
    "EstimateFeeData",
    "EstimateFeeInput",
    "EstimateFeeOutput",
    "FeeItem",
    "GetOrderDetailsData",
    "GetOrderDetailsInput",
    "GetOrderDetailsOutput",
    "InventoryDeduction",
    "InventoryRestoration",
    "ListOrdersData",
    "ListOrdersInput",
    "ListOrdersOutput",
    "OrderEventRecord",
    "OrderStatus",
    "OrderSummary",
    "OrderTicketSnapshot",
    "PendingResult",
    "PendingStatus",
    "PrepareBookingInput",
    "PrepareBookingOutput",
    "PrepareRefundInput",
    "PrepareRefundOutput",
    "QuoteData",
    "QuotePassenger",
    "QuoteTicket",
    "RefundImpact",
    "RefundQuote",
    "RefundQuotePassenger",
    "RefundQuoteTicket",
    "RefundSegmentImpact",
    "TicketDraft",
    "TicketSnapshot",
    "TicketStatus",
]
