"""出行计划保存、重命名、复制、删除与列表查询领域用例。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import selectinload

from app.trips.enums import TripStatus
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.models import Trip, TripPassenger, TripSegment
from app.trips.plan_mapping import (
    TripSummaryRecord,
    build_segment_rows,
    load_trip_plan,
    plan_from_trip,
    timestamp,
)
from app.trips.schemas import TripPlan, validate_trip_title


def _conflict_or_not_found(session: Any, trip_id: uuid.UUID, expected_revision: int) -> None:
    current = session.scalar(select(Trip.revision).where(Trip.id == trip_id))
    if current is None:
        raise TripNotFound("行程计划不存在或已被删除")
    raise TripRevisionConflict(expected_revision, int(current))


def _summary(plan: TripPlan) -> TripSummaryRecord:
    cities: list[str] = []
    for segment in plan.segments:
        if not cities:
            cities.append(segment.origin.city)
        cities.append(segment.destination.city)
    total = 0
    unknown_price = False
    for segment in plan.segments:
        if not segment.legs:
            unknown_price = True
            break
        segment_total = 0
        for leg in segment.legs:
            if leg.price_fen is None:
                unknown_price = True
                break
            segment_total += leg.price_fen
        if unknown_price:
            break
        total += segment_total * len(plan.passengers)
    total_price_fen: int | None = None if unknown_price else total
    return TripSummaryRecord(
        id=plan.id,
        title=plan.title,
        status=plan.status,
        trip_type=plan.trip_type,
        revision=plan.revision,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
        origin_city=plan.segments[0].origin.city if plan.segments else None,
        destination_city=plan.segments[-1].destination.city if plan.segments else None,
        cities=cities,
        departure_date=(
            plan.segments[0].constraints.departure_date if plan.segments else None
        ),
        end_date=(
            plan.segments[-1].constraints.departure_date if plan.segments else None
        ),
        passenger_count=len(plan.passengers),
        passenger_names=[item.display_name for item in plan.passengers],
        segment_count=len(plan.segments),
        total_price_fen=total_price_fen,
    )


def list_trip_summaries(
    session: Any, query: str | None = None
) -> list[TripSummaryRecord]:
    rows = list(
        session.scalars(
            select(Trip)
            .options(
                selectinload(Trip.segments).selectinload(TripSegment.legs),
                selectinload(Trip.passenger_links).selectinload(TripPassenger.passenger),
            )
            .order_by(Trip.updated_at.desc(), Trip.created_at.desc(), Trip.id)
        ).unique()
    )
    needle = query.strip().casefold() if isinstance(query, str) and query.strip() else None
    items: list[TripSummaryRecord] = []
    for row in rows:
        plan = plan_from_trip(row, [link.passenger for link in row.passenger_links])
        if needle is not None:
            haystack = [plan.title, *(segment.origin.city for segment in plan.segments),
                        *(segment.destination.city for segment in plan.segments)]
            if not any(needle in value.casefold() for value in haystack):
                continue
        items.append(_summary(plan))
    return items


def mark_trip_saved(
    session: Any,
    trip_id: uuid.UUID,
    *,
    expected_revision: int,
    title: str | None = None,
    now: datetime | None = None,
) -> TripPlan:
    normalized_title: str | None = None
    if title is not None:
        try:
            normalized_title = validate_trip_title(title)
        except ValueError as error:
            raise TripValidationError(str(error)) from error
    values: dict[str, Any] = {
        "status": TripStatus.SAVED.value,
        "revision": Trip.revision + 1,
        "updated_at": timestamp(now),
    }
    if normalized_title is not None:
        values["title"] = normalized_title
    result = session.execute(
        update(Trip)
        .where(Trip.id == trip_id, Trip.revision == expected_revision)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        _conflict_or_not_found(session, trip_id, expected_revision)
    session.flush()
    return load_trip_plan(session, trip_id)


def rename_trip(
    session: Any,
    trip_id: uuid.UUID,
    *,
    expected_revision: int,
    title: str,
    now: datetime | None = None,
) -> TripPlan:
    try:
        normalized = validate_trip_title(title)
    except ValueError as error:
        raise TripValidationError(str(error)) from error
    result = session.execute(
        update(Trip)
        .where(Trip.id == trip_id, Trip.revision == expected_revision)
        .values(
            title=normalized,
            revision=Trip.revision + 1,
            updated_at=timestamp(now),
        )
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        _conflict_or_not_found(session, trip_id, expected_revision)
    session.flush()
    return load_trip_plan(session, trip_id)


def copy_trip(
    session: Any,
    trip_id: uuid.UUID,
    *,
    expected_revision: int,
    title: str | None = None,
    now: datetime | None = None,
) -> TripPlan:
    source = load_trip_plan(session, trip_id)
    if source.revision != expected_revision:
        raise TripRevisionConflict(expected_revision, source.revision)
    if title is not None:
        try:
            copy_title = validate_trip_title(title)
        except ValueError as error:
            raise TripValidationError(str(error)) from error
    else:
        suffix = " · 副本"
        base = source.title[: max(1, 200 - len(suffix))]
        copy_title = validate_trip_title(f"{base}{suffix}")
    created_at = timestamp(now)
    copied = Trip(
        id=uuid.uuid4(),
        title=copy_title,
        trip_type=source.trip_type.value,
        # 复制不携带已办理状态/订单，按离线行程库语义回到规划中。
        status=TripStatus.DRAFT.value,
        budget_amount_fen=source.hard_budget.amount_fen if source.hard_budget else None,
        budget_scope=source.hard_budget.scope.value if source.hard_budget else None,
        constraints=source.constraints.model_dump(mode="json"),
        preferences=(
            source.preferred_budget.model_dump(mode="json", exclude_none=True)
            if source.preferred_budget is not None
            else {}
        ),
        revision=1,
        created_at=created_at,
        updated_at=created_at,
    )
    copied.segments = build_segment_rows(source.segments)
    copied.passenger_links = [
        TripPassenger(passenger_id=item.id) for item in source.passengers
    ]
    session.add(copied)
    session.flush()
    return load_trip_plan(session, copied.id)


def delete_trip(
    session: Any,
    trip_id: uuid.UUID,
    *,
    expected_revision: int,
) -> uuid.UUID:
    result = session.execute(
        delete(Trip)
        .where(Trip.id == trip_id, Trip.revision == expected_revision)
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        _conflict_or_not_found(session, trip_id, expected_revision)
    session.flush()
    return trip_id


__all__ = [
    "copy_trip",
    "delete_trip",
    "list_trip_summaries",
    "mark_trip_saved",
    "rename_trip",
]
