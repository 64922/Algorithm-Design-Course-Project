"""出行计划持久化行与领域 Plan 之间的转换与读取辅助。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.time import to_utc
from app.railway.enums import DataSource, SeatType
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.errors import TripNotFound, TripValidationError
from app.trips.models import Passenger, Trip, TripLeg, TripPassenger, TripSegment
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    PlanConstraints,
    PlanLeg,
    PlanPreferences,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    ServiceSnapshot,
    TripPlan,
)


class TripSummaryRecord(BaseModel):
    """已持久化计划摘要（REST 列表与领域查询共用，严格拒绝未知字段）。"""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    title: str
    status: TripStatus
    trip_type: TripType
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime
    origin_city: str | None = None
    destination_city: str | None = None
    cities: list[str] = Field(default_factory=list)
    departure_date: date | None = None
    end_date: date | None = None
    passenger_count: int = Field(ge=1)
    passenger_names: list[str] = Field(default_factory=list)
    segment_count: int = Field(ge=1)
    total_price_fen: int | None = Field(default=None, ge=0)


def passenger_record(passenger: Passenger) -> PassengerRecord:
    return PassengerRecord(
        id=passenger.id,
        display_name=passenger.display_name,
        position=passenger.position,
    )


def resolve_passengers(
    session: Any, passenger_ids: list[uuid.UUID]
) -> list[Passenger]:
    rows = list(
        session.scalars(select(Passenger).where(Passenger.id.in_(passenger_ids)))
    )
    by_id = {row.id: row for row in rows}
    missing = [passenger_id for passenger_id in passenger_ids if passenger_id not in by_id]
    if missing:
        raise TripValidationError("乘车人不存在或已被删除")
    return sorted(rows, key=lambda row: row.position)


def preferences_json(preferred_budget: BudgetSpec | None) -> dict[str, object]:
    if preferred_budget is None:
        return {}
    preferences = PlanPreferences(preferred_budget=preferred_budget)
    return preferences.model_dump(mode="json", exclude_none=True)


def build_segment_rows(segments: list[PlanSegment]) -> list[TripSegment]:
    rows: list[TripSegment] = []
    for segment in segments:
        segment_row = TripSegment(
            id=uuid.uuid4(),
            position=segment.position,
            origin=segment.origin.model_dump(mode="json"),
            destination=segment.destination.model_dump(mode="json"),
            constraints=segment.constraints.model_dump(mode="json"),
        )
        segment_row.legs = [
            TripLeg(
                id=uuid.uuid4(),
                position=leg.position,
                service_snapshot=leg.service_snapshot.model_dump(mode="json"),
                seat_type=leg.seat_type.value,
                price_fen=leg.price_fen,
                source=leg.source.value,
            )
            for leg in segment.legs
        ]
        rows.append(segment_row)
    return rows


def plan_from_trip(trip: Trip, passengers: list[Passenger]) -> TripPlan:
    try:
        constraints = PlanConstraints.model_validate(trip.constraints)
        preferences = PlanPreferences.model_validate(trip.preferences or {})
        if trip.budget_amount_fen is not None and trip.budget_scope is not None:
            hard_budget: BudgetSpec | None = BudgetSpec(
                amount_fen=trip.budget_amount_fen,
                scope=BudgetScope(trip.budget_scope),
                mode=BudgetMode.HARD,
            )
        else:
            hard_budget = None
        segments = [
            PlanSegment(
                id=segment.id,
                position=segment.position,
                origin=SegmentLocation.model_validate(segment.origin),
                destination=SegmentLocation.model_validate(segment.destination),
                constraints=SegmentConstraints.model_validate(segment.constraints),
                legs=[
                    PlanLeg(
                        id=leg.id,
                        position=leg.position,
                        service_snapshot=ServiceSnapshot.model_validate(leg.service_snapshot),
                        seat_type=SeatType(leg.seat_type),
                        price_fen=leg.price_fen,
                        source=DataSource(leg.source),
                    )
                    for leg in sorted(segment.legs, key=lambda item: item.position)
                ],
            )
            for segment in sorted(trip.segments, key=lambda item: item.position)
        ]
        return TripPlan(
            id=trip.id,
            title=trip.title,
            trip_type=TripType(trip.trip_type),
            status=TripStatus(trip.status),
            passengers=[
                passenger_record(passenger)
                for passenger in sorted(passengers, key=lambda item: item.position)
            ],
            segments=segments,
            hard_budget=hard_budget,
            preferred_budget=preferences.preferred_budget,
            constraints=constraints,
            revision=trip.revision,
            created_at=to_utc(trip.created_at),
            updated_at=to_utc(trip.updated_at),
        )
    except (ValidationError, ValueError) as error:
        raise TripValidationError("行程计划结构化数据校验失败") from error


def timestamp(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return to_utc(now)


def load_trip_plan(session: Any, trip_id: uuid.UUID) -> TripPlan:
    trip = session.scalar(
        select(Trip)
        .options(
            selectinload(Trip.segments).selectinload(TripSegment.legs),
            selectinload(Trip.passenger_links).selectinload(TripPassenger.passenger),
        )
        .where(Trip.id == trip_id)
        .execution_options(populate_existing=True)
    )
    if trip is None:
        raise TripNotFound("行程计划不存在或已被删除")
    return plan_from_trip(trip, [link.passenger for link in trip.passenger_links])


__all__ = [
    "TripSummaryRecord",
    "build_segment_rows",
    "load_trip_plan",
    "passenger_record",
    "plan_from_trip",
    "preferences_json",
    "resolve_passengers",
    "timestamp",
]
