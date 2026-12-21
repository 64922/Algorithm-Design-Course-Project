"""模拟票务 SQLAlchemy 模型：orders、tickets、pending_operations、order_events。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_number", name="uq_orders_order_number"),
        Index("ix_orders_created_at", "created_at"),
        Index("ix_orders_trip_id", "trip_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    trip_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trips.id", ondelete="SET NULL"),
        nullable=True,
    )
    order_number: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint("replaces_ticket_id", name="uq_tickets_replaces_ticket_id"),
        CheckConstraint(
            "status IN ('ISSUED', 'REFUNDED', 'CHANGED', 'COMPLETED')",
            name="ticket_status_valid",
        ),
        CheckConstraint("price_fen >= 0", name="ticket_price_nonnegative"),
        Index("ix_tickets_order_id", "order_id"),
        Index("ix_tickets_passenger_id", "passenger_id"),
        Index("ix_tickets_order_passenger", "order_id", "passenger_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    passenger_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("passengers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    replaces_ticket_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tickets.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ISSUED")
    snapshot: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    price_fen: Mapped[int] = mapped_column(Integer, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )


class PendingOperationRecord(Base):
    __tablename__ = "pending_operations"
    __table_args__ = (
        CheckConstraint(
            "type IN ('BOOKING', 'REFUND', 'CHANGE')", name="pending_operation_type_valid"
        ),
        CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'SUCCEEDED', 'FAILED', "
            "'CANCELLED', 'EXPIRED', 'INVALIDATED')",
            name="pending_operation_status_valid",
        ),
        CheckConstraint("expected_revision >= 1", name="pending_operation_revision_positive"),
        Index(
            "uq_pending_operations_pending_conversation",
            "conversation_id",
            unique=True,
            sqlite_where=text("status = 'PENDING'"),
        ),
        Index("ix_pending_operations_conversation_status", "conversation_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    targets: Mapped[list[object]] = mapped_column(JSON, nullable=False, default=list)
    quote: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    expected_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (
        UniqueConstraint("operation_id", name="uq_order_events_operation_id"),
        CheckConstraint(
            "event_type IN ('BOOKING_ISSUED', 'REFUND_SUCCEEDED', 'CHANGE_SUCCEEDED')",
            name="order_event_type_valid",
        ),
        CheckConstraint(
            "amount_fen IS NULL OR amount_fen >= 0", name="order_event_amount_nonnegative"
        ),
        Index("ix_order_events_order_created_at", "order_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=_new_uuid
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    ticket_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    amount_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )


__all__ = ["Order", "OrderEvent", "PendingOperationRecord", "Ticket"]
