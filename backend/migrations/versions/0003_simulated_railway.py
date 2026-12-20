"""创建本地模拟铁路站点、车次实例与席别库存表

Revision ID: 0003_simulated_railway
Revises: 0002_conversation_state_runs
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_simulated_railway"
down_revision: str | None = "0002_conversation_state_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("station_code", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("city", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_stations"),
        sa.UniqueConstraint("station_code", name="uq_stations_station_code"),
    )
    op.create_index("ix_stations_city", "stations", ["city"], unique=False)

    op.create_table(
        "simulated_services",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("train_number", sa.String(length=16), nullable=False),
        sa.Column("origin_station_id", sa.Uuid(), nullable=False),
        sa.Column("destination_station_id", sa.Uuid(), nullable=False),
        sa.Column("departure_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("arrival_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stops", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["origin_station_id"],
            ["stations.id"],
            name="fk_simulated_services_origin_station_id_stations",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["destination_station_id"],
            ["stations.id"],
            name="fk_simulated_services_destination_station_id_stations",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_simulated_services"),
        sa.UniqueConstraint(
            "train_number",
            "origin_station_id",
            "destination_station_id",
            "departure_at",
            name="uq_simulated_services_train_origin_destination_departure",
        ),
    )
    op.create_index(
        "ix_simulated_services_origin_departure",
        "simulated_services",
        ["origin_station_id", "departure_at"],
        unique=False,
    )
    op.create_index(
        "ix_simulated_services_departure_at",
        "simulated_services",
        ["departure_at"],
        unique=False,
    )

    op.create_table(
        "simulated_inventory",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("seat_type", sa.String(length=32), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("remaining", sa.Integer(), nullable=True),
        sa.Column("price_fen", sa.Integer(), nullable=True),
        sa.CheckConstraint("capacity > 0", name="capacity_positive"),
        sa.CheckConstraint(
            "remaining IS NULL OR (remaining >= 0 AND remaining <= capacity)",
            name="remaining_range",
        ),
        sa.CheckConstraint("price_fen IS NULL OR price_fen >= 0", name="price_nonnegative"),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["simulated_services.id"],
            name="fk_simulated_inventory_service_id_simulated_services",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_simulated_inventory"),
        sa.UniqueConstraint(
            "service_id",
            "seat_type",
            name="uq_simulated_inventory_service_seat",
        ),
    )


def downgrade() -> None:
    op.drop_table("simulated_inventory")
    op.drop_index("ix_simulated_services_departure_at", table_name="simulated_services")
    op.drop_index("ix_simulated_services_origin_departure", table_name="simulated_services")
    op.drop_table("simulated_services")
    op.drop_index("ix_stations_city", table_name="stations")
    op.drop_table("stations")
