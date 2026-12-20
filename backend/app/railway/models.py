from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


class Station(Base):
    __tablename__ = "stations"
    __table_args__ = (
        UniqueConstraint("station_code", name="uq_stations_station_code"),
        Index("ix_stations_city", "city"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    station_code: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)


class SimulatedService(Base):
    __tablename__ = "simulated_services"
    __table_args__ = (
        UniqueConstraint(
            "train_number",
            "origin_station_id",
            "destination_station_id",
            "departure_at",
            name="uq_simulated_services_train_origin_destination_departure",
        ),
        Index(
            "ix_simulated_services_origin_departure",
            "origin_station_id",
            "departure_at",
        ),
        Index("ix_simulated_services_departure_at", "departure_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    train_number: Mapped[str] = mapped_column(String(16), nullable=False)
    origin_station_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("stations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    destination_station_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("stations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    arrival_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # 有序经停站的可空 JSON（写入前经 StoredStop 校验）；NULL 表示未知，禁止推导补齐。
    stops: Mapped[list[dict[str, object]] | None] = mapped_column(JSON, nullable=True)

    origin_station: Mapped[Station] = relationship(foreign_keys=[origin_station_id])
    destination_station: Mapped[Station] = relationship(foreign_keys=[destination_station_id])
    inventory_rows: Mapped[list[SimulatedInventory]] = relationship(
        back_populates="service",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class SimulatedInventory(Base):
    __tablename__ = "simulated_inventory"
    __table_args__ = (
        UniqueConstraint("service_id", "seat_type", name="uq_simulated_inventory_service_seat"),
        CheckConstraint("capacity > 0", name="capacity_positive"),
        CheckConstraint(
            "remaining IS NULL OR (remaining >= 0 AND remaining <= capacity)",
            name="remaining_range",
        ),
        CheckConstraint("price_fen IS NULL OR price_fen >= 0", name="price_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("simulated_services.id", ondelete="CASCADE"),
        nullable=False,
    )
    seat_type: Mapped[str] = mapped_column(String(32), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)

    service: Mapped[SimulatedService] = relationship(back_populates="inventory_rows")
