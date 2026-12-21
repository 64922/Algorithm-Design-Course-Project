"""出行计划与乘车人领域服务（保存/查询/管理共用单一事务路径）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.trips.errors import (
    PassengerNotFound,
    PassengerValidationError,
    TripNotFound,
    TripRevisionConflict,
)
from app.trips.management import (
    copy_trip,
    delete_trip,
    list_trip_summaries,
    mark_trip_saved,
    rename_trip,
)
from app.trips.models import Passenger, Trip, TripPassenger, TripSegment
from app.trips.plan_mapping import build_segment_rows as _build_segment_rows
from app.trips.plan_mapping import load_trip_plan
from app.trips.plan_mapping import passenger_record as _passenger_record
from app.trips.plan_mapping import plan_from_trip as _plan_from_trip
from app.trips.plan_mapping import preferences_json as _preferences_json
from app.trips.plan_mapping import resolve_passengers as _resolve_passengers
from app.trips.plan_mapping import timestamp as _timestamp
from app.trips.schemas import (
    PassengerRecord,
    TripDraft,
    TripPlan,
    validate_display_name,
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
    return load_trip_plan(session, trip_id)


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
    "copy_trip",
    "create_trip",
    "delete_trip",
    "get_trip",
    "list_passengers",
    "list_trip_summaries",
    "mark_trip_saved",
    "rename_passenger",
    "rename_trip",
    "save_trip",
]
