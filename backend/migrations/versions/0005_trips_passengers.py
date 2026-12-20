"""创建行程计划、行程段、乘车区间、计划乘车人关联与模拟乘车人表

Revision ID: 0005_trips_passengers
Revises: 0004_knowledge_base
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_trips_passengers"
down_revision: str | None = "0004_knowledge_base"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "passengers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("position >= 0", name="position_nonnegative"),
        sa.PrimaryKeyConstraint("id", name="pk_passengers"),
        sa.UniqueConstraint("position", name="uq_passengers_position"),
    )

    op.create_table(
        "trips",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("trip_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("budget_amount_fen", sa.Integer(), nullable=True),
        sa.Column("budget_scope", sa.String(length=32), nullable=True),
        sa.Column("constraints", sa.JSON(), nullable=False),
        sa.Column("preferences", sa.JSON(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 1", name="revision_positive"),
        sa.CheckConstraint(
            "budget_amount_fen IS NULL OR budget_amount_fen >= 0",
            name="budget_nonnegative",
        ),
        sa.CheckConstraint(
            "trip_type IN ('ONE_WAY', 'ROUND_TRIP', 'MULTI_CITY')",
            name="trip_type_valid",
        ),
        sa.CheckConstraint("status IN ('DRAFT', 'SAVED')", name="status_valid"),
        sa.CheckConstraint(
            "budget_scope IS NULL OR budget_scope IN "
            "('TRIP_TOTAL', 'TRIP_PER_PERSON', 'SEGMENT_TOTAL', 'SEGMENT_PER_PERSON')",
            name="budget_scope_valid",
        ),
        sa.CheckConstraint(
            "(budget_amount_fen IS NULL AND budget_scope IS NULL) OR "
            "(budget_amount_fen IS NOT NULL AND budget_scope IS NOT NULL)",
            name="budget_pair",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trips"),
    )

    op.create_table(
        "trip_segments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("origin", sa.JSON(), nullable=False),
        sa.Column("destination", sa.JSON(), nullable=False),
        sa.Column("constraints", sa.JSON(), nullable=False),
        sa.CheckConstraint("position >= 1 AND position <= 4", name="position_range"),
        sa.ForeignKeyConstraint(
            ["trip_id"],
            ["trips.id"],
            name="fk_trip_segments_trip_id_trips",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trip_segments"),
        sa.UniqueConstraint(
            "trip_id", "position", name="uq_trip_segments_trip_id_position"
        ),
    )

    op.create_table(
        "trip_legs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("segment_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("service_snapshot", sa.JSON(), nullable=False),
        sa.Column("seat_type", sa.String(length=32), nullable=False),
        sa.Column("price_fen", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.CheckConstraint("position >= 1 AND position <= 2", name="position_range"),
        sa.CheckConstraint("price_fen IS NULL OR price_fen >= 0", name="price_nonnegative"),
        sa.ForeignKeyConstraint(
            ["segment_id"],
            ["trip_segments.id"],
            name="fk_trip_legs_segment_id_trip_segments",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trip_legs"),
        sa.UniqueConstraint(
            "segment_id", "position", name="uq_trip_legs_segment_id_position"
        ),
    )

    op.create_table(
        "trip_passengers",
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("passenger_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["trip_id"],
            ["trips.id"],
            name="fk_trip_passengers_trip_id_trips",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["passenger_id"],
            ["passengers.id"],
            name="fk_trip_passengers_passenger_id_passengers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("trip_id", "passenger_id", name="pk_trip_passengers"),
    )


def downgrade() -> None:
    op.drop_table("trip_passengers")
    op.drop_table("trip_legs")
    op.drop_table("trip_segments")
    op.drop_table("trips")
    op.drop_table("passengers")
