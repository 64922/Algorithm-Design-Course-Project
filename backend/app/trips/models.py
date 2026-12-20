from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Passenger(Base):
    __tablename__ = "passengers"
    __table_args__ = (
        UniqueConstraint("position", name="uq_passengers_position"),
        CheckConstraint("position >= 0", name="position_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint(
            "budget_amount_fen IS NULL OR budget_amount_fen >= 0",
            name="budget_nonnegative",
        ),
        CheckConstraint(
            "trip_type IN ('ONE_WAY', 'ROUND_TRIP', 'MULTI_CITY')",
            name="trip_type_valid",
        ),
        CheckConstraint("status IN ('DRAFT', 'SAVED')", name="status_valid"),
        CheckConstraint(
            "budget_scope IS NULL OR budget_scope IN "
            "('TRIP_TOTAL', 'TRIP_PER_PERSON', 'SEGMENT_TOTAL', 'SEGMENT_PER_PERSON')",
            name="budget_scope_valid",
        ),
        CheckConstraint(
            "(budget_amount_fen IS NULL AND budget_scope IS NULL) OR "
            "(budget_amount_fen IS NOT NULL AND budget_scope IS NOT NULL)",
            name="budget_pair",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    trip_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    budget_amount_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    budget_scope: Mapped[str | None] = mapped_column(String(32), nullable=True)
    constraints: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    preferences: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    segments: Mapped[list[TripSegment]] = relationship(
        back_populates="trip",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TripSegment.position",
    )
    passenger_links: Mapped[list[TripPassenger]] = relationship(
        back_populates="trip",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class TripSegment(Base):
    __tablename__ = "trip_segments"
    __table_args__ = (
        UniqueConstraint("trip_id", "position", name="uq_trip_segments_trip_id_position"),
        CheckConstraint("position >= 1 AND position <= 4", name="position_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    trip_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trips.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    destination: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    constraints: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)

    trip: Mapped[Trip] = relationship(back_populates="segments")
    legs: Mapped[list[TripLeg]] = relationship(
        back_populates="segment",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TripLeg.position",
    )


class TripLeg(Base):
    __tablename__ = "trip_legs"
    __table_args__ = (
        UniqueConstraint("segment_id", "position", name="uq_trip_legs_segment_id_position"),
        CheckConstraint("position >= 1 AND position <= 2", name="position_range"),
        CheckConstraint("price_fen IS NULL OR price_fen >= 0", name="price_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_segments.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    service_snapshot: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    seat_type: Mapped[str] = mapped_column(String(32), nullable=False)
    price_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)

    segment: Mapped[TripSegment] = relationship(back_populates="legs")


class TripPassenger(Base):
    __tablename__ = "trip_passengers"

    trip_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trips.id", ondelete="CASCADE"),
        primary_key=True,
    )
    passenger_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("passengers.id", ondelete="RESTRICT"),
        primary_key=True,
    )

    trip: Mapped[Trip] = relationship(back_populates="passenger_links")
    passenger: Mapped[Passenger] = relationship()
