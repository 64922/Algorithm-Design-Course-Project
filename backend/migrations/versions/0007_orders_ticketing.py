"""创建订单、票据、待确认操作与订单历史表

Revision ID: 0007_orders_ticketing
Revises: 0006_tool_executions
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_orders_ticketing"
down_revision: str | None = "0006_tool_executions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=True),
        sa.Column("order_number", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["trip_id"],
            ["trips.id"],
            name="fk_orders_trip_id_trips",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_orders"),
        sa.UniqueConstraint("order_number", name="uq_orders_order_number"),
    )
    op.create_index("ix_orders_created_at", "orders", ["created_at"], unique=False)
    op.create_index("ix_orders_trip_id", "orders", ["trip_id"], unique=False)

    op.create_table(
        "tickets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("passenger_id", sa.Uuid(), nullable=False),
        sa.Column("replaces_ticket_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("price_fen", sa.Integer(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('ISSUED', 'REFUNDED', 'CHANGED', 'COMPLETED')",
            name="ticket_status_valid",
        ),
        sa.CheckConstraint("price_fen >= 0", name="ticket_price_nonnegative"),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_tickets_order_id_orders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["passenger_id"],
            ["passengers.id"],
            name="fk_tickets_passenger_id_passengers",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["replaces_ticket_id"],
            ["tickets.id"],
            name="fk_tickets_replaces_ticket_id_tickets",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tickets"),
        sa.UniqueConstraint(
            "replaces_ticket_id", name="uq_tickets_replaces_ticket_id"
        ),
    )
    op.create_index("ix_tickets_order_id", "tickets", ["order_id"], unique=False)
    op.create_index("ix_tickets_passenger_id", "tickets", ["passenger_id"], unique=False)
    op.create_index(
        "ix_tickets_order_passenger",
        "tickets",
        ["order_id", "passenger_id"],
        unique=False,
    )

    op.create_table(
        "pending_operations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("targets", sa.JSON(), nullable=False),
        sa.Column("quote", sa.JSON(), nullable=False),
        sa.Column("expected_revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.CheckConstraint(
            "type IN ('BOOKING', 'REFUND', 'CHANGE')",
            name="pending_operation_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'SUCCEEDED', 'FAILED', "
            "'CANCELLED', 'EXPIRED', 'INVALIDATED')",
            name="pending_operation_status_valid",
        ),
        sa.CheckConstraint(
            "expected_revision >= 1",
            name="pending_operation_revision_positive",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name="fk_pending_operations_conversation_id_conversations",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_pending_operations_order_id_orders",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pending_operations"),
    )
    op.create_index(
        "uq_pending_operations_pending_conversation",
        "pending_operations",
        ["conversation_id"],
        unique=True,
        sqlite_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_pending_operations_conversation_status",
        "pending_operations",
        ["conversation_id", "status"],
        unique=False,
    )

    op.create_table(
        "order_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("ticket_ids", sa.JSON(), nullable=False),
        sa.Column("amount_fen", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('BOOKING_ISSUED', 'REFUND_SUCCEEDED', 'CHANGE_SUCCEEDED')",
            name="order_event_type_valid",
        ),
        sa.CheckConstraint(
            "amount_fen IS NULL OR amount_fen >= 0",
            name="order_event_amount_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_order_events_order_id_orders",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_order_events"),
        sa.UniqueConstraint("operation_id", name="uq_order_events_operation_id"),
    )
    op.create_index(
        "ix_order_events_order_created_at",
        "order_events",
        ["order_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_order_events_order_created_at", table_name="order_events")
    op.drop_table("order_events")
    op.drop_index(
        "ix_pending_operations_conversation_status",
        table_name="pending_operations",
    )
    op.drop_index(
        "uq_pending_operations_pending_conversation",
        table_name="pending_operations",
    )
    op.drop_table("pending_operations")
    op.drop_index("ix_tickets_order_passenger", table_name="tickets")
    op.drop_index("ix_tickets_passenger_id", table_name="tickets")
    op.drop_index("ix_tickets_order_id", table_name="tickets")
    op.drop_table("tickets")
    op.drop_index("ix_orders_trip_id", table_name="orders")
    op.drop_index("ix_orders_created_at", table_name="orders")
    op.drop_table("orders")
