from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.time import to_utc
from app.railway.enums import DataSource, SeatType
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.errors import (
    PassengerNotFound,
    PassengerValidationError,
    TripNotFound,
    TripRevisionConflict,
    TripValidationError,
)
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
    TripDraft,
    TripPlan,
    validate_display_name,
)


def _passenger_record(passenger: Passenger) -> PassengerRecord:
    return PassengerRecord(
        id=passenger.id,
        display_name=passenger.display_name,
        position=passenger.position,
    )


def list_passengers(session: Session) -> list[PassengerRecord]:
    rows = session.scalars(select(Passenger).order_by(Passenger.position))
    return [_passenger_record(row) for row in rows]


def rename_passenger(
    session: Session,
    passenger_id: uuid.UUID,
    display_name: str,
) -> PassengerRecord:
    try:
        normalized = validate_display_name(display_name)
    except ValueError as error:
        raise PassengerValidationError(str(error)) from error
    passenger = session.get(Passenger, passenger_id)
    if passenger is None:
        raise PassengerNotFound("乘车人不存在")
    passenger.display_name = normalized
    session.flush()
    return _passenger_record(passenger)


def _resolve_passengers(session: Session, passenger_ids: list[uuid.UUID]) -> list[Passenger]:
    rows = list(session.scalars(select(Passenger).where(Passenger.id.in_(passenger_ids))))
    by_id = {row.id: row for row in rows}
    missing = [passenger_id for passenger_id in passenger_ids if passenger_id not in by_id]
    if missing:
        raise TripValidationError("乘车人不存在或已被删除")
    return sorted(rows, key=lambda row: row.position)


def _preferences_json(preferred_budget: BudgetSpec | None) -> dict[str, object]:
    if preferred_budget is None:
        return {}
    preferences = PlanPreferences(preferred_budget=preferred_budget)
    return preferences.model_dump(mode="json", exclude_none=True)


def _build_segment_rows(segments: list[PlanSegment]) -> list[TripSegment]:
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


def _plan_from_trip(trip: Trip, passengers: list[Passenger]) -> TripPlan:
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
                _passenger_record(passenger)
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


def _timestamp(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return to_utc(now)


def create_trip(
    session: Session,
    draft: TripDraft,
    *,
    trip_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> TripPlan:
    timestamp = _timestamp(now)
    passengers = _resolve_passengers(session, draft.passenger_ids)
    hard_budget = draft.hard_budget
    trip = Trip(
        id=trip_id or uuid.uuid4(),
        title=draft.title,
        trip_type=draft.trip_type.value,
        status=draft.status.value,
        budget_amount_fen=hard_budget.amount_fen if hard_budget is not None else None,
        budget_scope=hard_budget.scope.value if hard_budget is not None else None,
        constraints=draft.constraints.model_dump(mode="json"),
        preferences=_preferences_json(draft.preferred_budget),
        revision=1,
        created_at=timestamp,
        updated_at=timestamp,
    )
    trip.segments = _build_segment_rows(draft.segments)
    trip.passenger_links = [TripPassenger(passenger_id=row.id) for row in passengers]
    session.add(trip)
    session.flush()
    return _plan_from_trip(trip, passengers)


def get_trip(session: Session, trip_id: uuid.UUID) -> TripPlan:
    trip = session.scalar(
        select(Trip)
        .options(
            selectinload(Trip.segments).selectinload(TripSegment.legs),
            selectinload(Trip.passenger_links).selectinload(TripPassenger.passenger),
        )
        .where(Trip.id == trip_id)
    )
    if trip is None:
        raise TripNotFound("行程计划不存在或已被删除")
    passengers = [link.passenger for link in trip.passenger_links]
    return _plan_from_trip(trip, passengers)


def save_trip(
    session: Session,
    trip_id: uuid.UUID,
    draft: TripDraft,
    *,
    expected_revision: int,
    now: datetime | None = None,
) -> TripPlan:
    passengers = _resolve_passengers(session, draft.passenger_ids)
    timestamp = _timestamp(now)
    hard_budget = draft.hard_budget
    result = session.execute(
        update(Trip)
        .where(Trip.id == trip_id, Trip.revision == expected_revision)
        .values(
            title=draft.title,
            trip_type=draft.trip_type.value,
            status=draft.status.value,
            budget_amount_fen=hard_budget.amount_fen if hard_budget is not None else None,
            budget_scope=hard_budget.scope.value if hard_budget is not None else None,
            constraints=draft.constraints.model_dump(mode="json"),
            preferences=_preferences_json(draft.preferred_budget),
            revision=Trip.revision + 1,
            updated_at=timestamp,
        )
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        current = session.scalar(select(Trip.revision).where(Trip.id == trip_id))
        if current is None:
            raise TripNotFound("行程计划不存在或已被删除")
        raise TripRevisionConflict(expected_revision, int(current))

    session.execute(delete(TripSegment).where(TripSegment.trip_id == trip_id))
    session.execute(delete(TripPassenger).where(TripPassenger.trip_id == trip_id))
    for segment_row in _build_segment_rows(draft.segments):
        segment_row.trip_id = trip_id
        session.add(segment_row)
    for passenger in passengers:
        session.add(TripPassenger(trip_id=trip_id, passenger_id=passenger.id))
    session.flush()
    saved = session.scalar(
        select(Trip)
        .options(
            selectinload(Trip.segments).selectinload(TripSegment.legs),
            selectinload(Trip.passenger_links).selectinload(TripPassenger.passenger),
        )
        .where(Trip.id == trip_id)
        .execution_options(populate_existing=True)
    )
    if saved is None:
        raise TripNotFound("行程计划不存在或已被删除")
    return _plan_from_trip(saved, passengers)


__all__ = [
    "create_trip",
    "get_trip",
    "list_passengers",
    "rename_passenger",
    "save_trip",
]
