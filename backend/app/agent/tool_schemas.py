"""22 项内部工具的输入/输出 Pydantic 契约（每项独立类型，拒绝未知字段）。

已交付的 4 个铁路查询工具直接复用 ``app.railway.schemas`` 中的独立类型；
其余工具在本模块定义独立类型；未交付工具仅保留契约类型，注册表中标记不可用。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.planning.schemas import PlanningResult
from app.railway.enums import SeatType
from app.railway.schemas import (  # noqa: F401  # 复用已交付铁路工具契约
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTrainDetailsInput,
    GetTrainDetailsOutput,
    ResolveStationInput,
    ResolveStationOutput,
    SearchTrainsInput,
    SearchTrainsOutput,
    ToolResult,
)
from app.trips.schemas import TripPlan


def _unique_ids(values: list[uuid.UUID]) -> list[uuid.UUID]:
    if len(set(values)) != len(values):
        raise ValueError("ID 列表不能重复")
    return values


# ---- 行程规划 ----


class PlanTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: TripPlan


class PlanTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    planning_result: PlanningResult


class PlanTripOutput(ToolResult[PlanTripData]):
    pass


class ModifyTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    changes: dict[str, object] = Field(default_factory=dict)


class ModifyTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    changes: dict[str, object] = Field(default_factory=dict)


class ModifyTripOutput(ToolResult[ModifyTripData]):
    pass


class CompareTripsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID] = Field(min_length=2)

    @field_validator("option_ids")
    @classmethod
    def _unique_option_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)


class CompareTripsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID]
    price_differences_fen: list[int | None] = Field(default_factory=list)
    duration_differences_minutes: list[int | None] = Field(default_factory=list)


class CompareTripsOutput(ToolResult[CompareTripsData]):
    pass


class RecommendTripsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    preferences: dict[str, object] | None = None


class RecommendTripsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_set_id: uuid.UUID
    option_ids: list[uuid.UUID] = Field(default_factory=list, max_length=3)
    reasons: list[str] = Field(default_factory=list)


class RecommendTripsOutput(ToolResult[RecommendTripsData]):
    pass


# ---- 行程管理 ----


class TripSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    status: Literal["DRAFT", "SAVED"]
    revision: int = Field(ge=1)
    updated_at: datetime


class ListTripsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = None


class ListTripsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TripSummary] = Field(default_factory=list)


class ListTripsOutput(ToolResult[ListTripsData]):
    pass


class GetTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID


class GetTripOutput(ToolResult[TripPlan]):
    pass


class SaveTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    title: str | None = None


class SaveTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)


class SaveTripOutput(ToolResult[SaveTripData]):
    pass


class RenameTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def _non_blank_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("标题不能为空")
        return stripped


class RenameTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    title: str
    revision: int = Field(ge=1)


class RenameTripOutput(ToolResult[RenameTripData]):
    pass


class CopyTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    title: str | None = None


class CopyTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)


class CopyTripOutput(ToolResult[CopyTripData]):
    pass


class DeleteTripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)


class DeleteTripData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID


class DeleteTripOutput(ToolResult[DeleteTripData]):
    pass


# ---- 订单与票务 ----


class OrderSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    order_number: str
    status: str
    created_at: datetime | None = None


class ListOrdersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str | None = None
    departure_date: date | None = None


class ListOrdersData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[OrderSummary] = Field(default_factory=list)


class ListOrdersOutput(ToolResult[ListOrdersData]):
    pass


class GetOrderDetailsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID


class OrderTicketSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    passenger_name: str
    status: str
    price_fen: int | None = Field(default=None, ge=0)


class OrderEventRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    amount_fen: int | None = None
    created_at: datetime


class GetOrderDetailsData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    order_number: str
    status: str
    tickets: list[OrderTicketSnapshot] = Field(default_factory=list)
    history: list[OrderEventRecord] = Field(default_factory=list)


class GetOrderDetailsOutput(ToolResult[GetOrderDetailsData]):
    pass


class EstimateFeeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    action: Literal["REFUND", "CHANGE"]
    replacement_id: uuid.UUID | None = None

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)

    @model_validator(mode="after")
    def _require_replacement_for_change(self) -> EstimateFeeInput:
        if self.action == "CHANGE" and self.replacement_id is None:
            raise ValueError("改签试算必须指定替代车次")
        return self


class FeeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    fee_fen: int | None = Field(default=None, ge=0)
    rule_version: str | None = None


class EstimateFeeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    action: Literal["REFUND", "CHANGE"]
    items: list[FeeItem] = Field(default_factory=list)
    total_fee_fen: int | None = Field(default=None, ge=0)


class EstimateFeeOutput(ToolResult[EstimateFeeData]):
    pass


class QuoteData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: uuid.UUID
    quote_type: Literal["BOOKING", "REFUND", "CHANGE"]
    targets: list[uuid.UUID] = Field(default_factory=list)
    fee_fen: int | None = Field(default=None, ge=0)
    difference_fen: int | None = None
    expires_at: datetime | None = None
    status: Literal["PENDING", "CANCELLED", "EXPIRED", "INVALIDATED"] = "PENDING"


class PrepareBookingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: uuid.UUID
    revision: int = Field(ge=1)
    option_id: uuid.UUID
    passenger_ids: list[uuid.UUID] = Field(min_length=1, max_length=5)

    @field_validator("passenger_ids")
    @classmethod
    def _unique_passengers(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)


class PrepareBookingOutput(ToolResult[QuoteData]):
    pass


class PrepareRefundInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)


class PrepareRefundOutput(ToolResult[QuoteData]):
    pass


class TicketReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType


class PrepareChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    ticket_ids: list[uuid.UUID] = Field(min_length=1)
    replacements: list[TicketReplacement] = Field(min_length=1)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_tickets(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _unique_ids(value)

    @model_validator(mode="after")
    def _match_replacements(self) -> PrepareChangeInput:
        replaced = {item.ticket_id for item in self.replacements}
        if replaced != set(self.ticket_ids) or len(self.replacements) != len(self.ticket_ids):
            raise ValueError("逐票替换对象必须与目标票集一一对应")
        return self


class PrepareChangeOutput(ToolResult[QuoteData]):
    pass


# ---- 铁路知识 ----


class KnowledgeCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    value: str


class SearchKnowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: str = Field(min_length=1)
    resolved_query: str = Field(min_length=1)
    category: str | None = None
    conditions: dict[str, str] | None = None

    @field_validator("original_query", "resolved_query", "category")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("文本不能为空")
        return stripped


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: uuid.UUID
    content: str
    section: str
    location: str
    source_url: str
    title: str
    version: str
    verified_at: date | None = None
    effective_at: date | None = None
    expires_at: date | None = None
    score: float | None = None
    verification_status: str = "VERIFIED"


class SearchKnowledgeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: str
    resolved_query: str
    items: list[EvidenceItem] = Field(default_factory=list)
    sufficient: bool = False
    degraded: bool = False


class SearchKnowledgeOutput(ToolResult[SearchKnowledgeData]):
    pass


class GetKnowledgeSourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: uuid.UUID
    version: str = Field(min_length=1)


class KnowledgeSourceData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: uuid.UUID
    version: str
    content: str
    section: str
    location: str
    source_url: str
    title: str
    publisher: str
    related_ids: list[uuid.UUID] = Field(default_factory=list)


class GetKnowledgeSourceOutput(ToolResult[KnowledgeSourceData]):
    pass


__all__ = [
    "CheckAvailabilityInput",
    "CheckAvailabilityOutput",
    "CompareTripsData",
    "CompareTripsInput",
    "CompareTripsOutput",
    "CopyTripData",
    "CopyTripInput",
    "CopyTripOutput",
    "DeleteTripData",
    "DeleteTripInput",
    "DeleteTripOutput",
    "EstimateFeeData",
    "EstimateFeeInput",
    "EstimateFeeOutput",
    "EvidenceItem",
    "FeeItem",
    "GetKnowledgeSourceInput",
    "GetKnowledgeSourceOutput",
    "GetOrderDetailsData",
    "GetOrderDetailsInput",
    "GetOrderDetailsOutput",
    "GetTrainDetailsInput",
    "GetTrainDetailsOutput",
    "GetTripInput",
    "GetTripOutput",
    "KnowledgeCondition",
    "KnowledgeSourceData",
    "ListOrdersData",
    "ListOrdersInput",
    "ListOrdersOutput",
    "ListTripsData",
    "ListTripsInput",
    "ListTripsOutput",
    "ModifyTripData",
    "ModifyTripInput",
    "ModifyTripOutput",
    "OrderEventRecord",
    "OrderSummary",
    "OrderTicketSnapshot",
    "PlanTripData",
    "PlanTripInput",
    "PlanTripOutput",
    "PrepareBookingInput",
    "PrepareBookingOutput",
    "PrepareChangeInput",
    "PrepareChangeOutput",
    "PrepareRefundInput",
    "PrepareRefundOutput",
    "QuoteData",
    "RecommendTripsData",
    "RecommendTripsInput",
    "RecommendTripsOutput",
    "RenameTripData",
    "RenameTripInput",
    "RenameTripOutput",
    "ResolveStationInput",
    "ResolveStationOutput",
    "SaveTripData",
    "SaveTripInput",
    "SaveTripOutput",
    "SearchKnowledgeData",
    "SearchKnowledgeInput",
    "SearchKnowledgeOutput",
    "SearchTrainsInput",
    "SearchTrainsOutput",
    "TicketReplacement",
    "TripSummary",
]
