from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.database.base import Base
from app.database.migrate import alembic_config, current_revision, head_revision, upgrade_database
from app.database.session import Database
from app.ticketing import models as _ticketing_models  # noqa: F401

NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
TABLES = ("orders", "tickets", "pending_operations", "order_events")
TICKET_SNAPSHOT = {
    "passenger_id": "00000000-0000-0000-0000-000000000001",
    "passenger_name": "本人",
    "passenger_position": 1,
    "trip_id": "00000000-0000-0000-0000-000000000002",
    "trip_title": "武汉至上海往返",
    "segment_position": 1,
    "leg_position": 1,
    "candidate_id": "00000000-0000-0000-0000-000000000003",
    "train_number": "G1",
    "train_type": "G",
    "origin_station": {
        "id": "00000000-0000-0000-0000-000000000004",
        "station_code": "HKN",
        "name": "汉口",
        "city": "武汉",
    },
    "destination_station": {
        "id": "00000000-0000-0000-0000-000000000005",
        "station_code": "AOH",
        "name": "上海虹桥",
        "city": "上海",
    },
    "departure_at": "2026-12-25T00:00:00Z",
    "arrival_at": "2026-12-25T04:00:00Z",
    "duration_minutes": 240,
    "seat_type": "SECOND_CLASS",
    "price_fen": 10000,
    "source": "LOCAL_SIMULATED",
    "queried_at": "2026-12-20T02:00:00Z",
    "issued_at": "2026-12-20T02:00:00Z",
}


def _hex() -> str:
    return uuid.uuid4().hex


def _insert_prerequisites(database: Database) -> dict[str, str]:
    ids = {
        "conversation": _hex(),
        "passenger": _hex(),
        "trip": _hex(),
    }
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES (:id, '订单测试', :now, :now)"
            ),
            {"id": ids["conversation"], "now": NOW},
        )
        connection.execute(
            text(
                "INSERT INTO passengers (id, display_name, position) "
                "VALUES (:id, '本人', 99)"
            ),
            {"id": ids["passenger"]},
        )
        connection.execute(
            text(
                "INSERT INTO trips (id, title, trip_type, status, budget_amount_fen, "
                "budget_scope, constraints, preferences, revision, created_at, updated_at) "
                "VALUES (:id, '武汉至上海往返', 'ROUND_TRIP', 'DRAFT', NULL, NULL, "
                "'{}', '{}', 1, :now, :now)"
            ),
            {"id": ids["trip"], "now": NOW},
        )
    return ids


def _insert_order(database: Database, ids: dict[str, str], number: str = "RM-TEST001") -> str:
    order_id = _hex()
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO orders (id, trip_id, order_number, created_at) "
                "VALUES (:id, :trip_id, :number, :now)"
            ),
            {
                "id": order_id,
                "trip_id": ids["trip"],
                "number": number,
                "now": NOW,
            },
        )
    return order_id


def test_migration_0007_creates_four_tables_constraints_and_indexes(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        assert head_revision() == "0007_orders_ticketing"
        assert current_revision(database.engine) == "0007_orders_ticketing"
        inspector = inspect(database.engine)
        table_names = set(inspector.get_table_names())
        assert set(TABLES) <= table_names
        assert set(TABLES) <= set(Base.metadata.tables)

        expected_columns = {
            "orders": {"id", "trip_id", "order_number", "created_at"},
            "tickets": {
                "id", "order_id", "passenger_id", "replaces_ticket_id", "status",
                "snapshot", "price_fen", "issued_at",
            },
            "pending_operations": {
                "id", "conversation_id", "order_id", "type", "status", "targets",
                "quote", "expected_revision", "created_at", "expires_at", "result",
            },
            "order_events": {
                "id", "order_id", "operation_id", "event_type", "ticket_ids",
                "amount_fen", "created_at",
            },
        }
        for table, columns in expected_columns.items():
            actual = {column["name"] for column in inspector.get_columns(table)}
            assert actual == columns, table

        foreign_keys = {
            (fk["constrained_columns"][0], fk["referred_table"], fk["options"].get("ondelete"))
            for table in TABLES
            for fk in inspector.get_foreign_keys(table)
        }
        assert ("trip_id", "trips", "SET NULL") in foreign_keys
        assert ("order_id", "orders", "CASCADE") in foreign_keys
        assert ("passenger_id", "passengers", "RESTRICT") in foreign_keys
        assert ("replaces_ticket_id", "tickets", "SET NULL") in foreign_keys
        assert ("conversation_id", "conversations", "SET NULL") in foreign_keys
        assert ("order_id", "orders", "SET NULL") in foreign_keys

        order_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("orders")
        }
        assert ("order_number",) in order_uniques
        ticket_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("tickets")
        }
        assert ("replaces_ticket_id",) in ticket_uniques
        event_uniques = {
            tuple(item["column_names"])
            for item in inspector.get_unique_constraints("order_events")
        }
        assert ("operation_id",) in event_uniques

        ticket_indexes = {index["name"] for index in inspector.get_indexes("tickets")}
        assert {"ix_tickets_order_id", "ix_tickets_passenger_id",
                "ix_tickets_order_passenger"} <= ticket_indexes
        event_indexes = {index["name"] for index in inspector.get_indexes("order_events")}
        assert "ix_order_events_order_created_at" in event_indexes

        with database.engine.connect() as connection:
            pending_sql = connection.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'index' "
                    "AND name = 'uq_pending_operations_pending_conversation'"
                )
            ).scalar_one()
        assert "UNIQUE" in pending_sql.upper()
        assert "WHERE status = 'PENDING'" in pending_sql
    finally:
        database.dispose()


def test_unique_partial_unique_and_check_constraints_are_enforced(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        ids = _insert_prerequisites(database)
        order_id = _insert_order(database, ids)
        ticket_id = _hex()
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tickets (id, order_id, passenger_id, replaces_ticket_id, "
                    "status, snapshot, price_fen, issued_at) VALUES "
                    "(:id, :order_id, :passenger_id, NULL, 'ISSUED', :snapshot, 10000, :now)"
                ),
                {
                    "id": ticket_id,
                    "order_id": order_id,
                    "passenger_id": ids["passenger"],
                    "snapshot": json.dumps(TICKET_SNAPSHOT, ensure_ascii=False),
                    "now": NOW,
                },
            )

        def pending_insert(
            connection: object,
            *,
            status: str = "PENDING",
            expected_revision: int = 1,
            kind: str = "BOOKING",
            expires_at: datetime = NOW,
        ) -> None:
            connection.execute(  # type: ignore[attr-defined]
                text(
                    "INSERT INTO pending_operations (id, conversation_id, order_id, type, "
                    "status, targets, quote, expected_revision, created_at, expires_at, result) "
                    "VALUES (:id, :conversation_id, NULL, :type, :status, '[]', '{}', "
                    ":revision, :now, :expires_at, NULL)"
                ),
                {
                    "id": _hex(),
                    "conversation_id": ids["conversation"],
                    "type": kind,
                    "status": status,
                    "revision": expected_revision,
                    "now": NOW,
                    "expires_at": expires_at,
                },
            )

        with database.engine.begin() as connection:
            pending_insert(connection)
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                pending_insert(connection)
        with database.engine.begin() as connection:
            pending_insert(connection, status="CANCELLED")
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE pending_operations SET status = 'PENDING' "
                        "WHERE conversation_id = :conversation_id AND status = 'CANCELLED'"
                    ),
                    {"conversation_id": ids["conversation"]},
                )
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                pending_insert(connection, status="UNKNOWN")
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                pending_insert(connection, kind="UNKNOWN")
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                pending_insert(connection, expected_revision=0, status="CANCELLED")

        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO orders (id, trip_id, order_number, created_at) "
                        "VALUES (:id, NULL, 'RM-TEST001', :now)"
                    ),
                    {"id": _hex(), "now": NOW},
                )
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tickets (id, order_id, passenger_id, replaces_ticket_id, "
                    "status, snapshot, price_fen, issued_at) VALUES "
                    "(:id, :order_id, :passenger_id, :replaces, 'ISSUED', '{}', 10000, :now)"
                ),
                {
                    "id": _hex(),
                    "order_id": order_id,
                    "passenger_id": ids["passenger"],
                    "replaces": ticket_id,
                    "now": NOW,
                },
            )
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO tickets (id, order_id, passenger_id, replaces_ticket_id, "
                        "status, snapshot, price_fen, issued_at) VALUES "
                        "(:id, :order_id, :passenger_id, :replaces, 'ISSUED', '{}', 10000, :now)"
                    ),
                    {
                        "id": _hex(),
                        "order_id": order_id,
                        "passenger_id": ids["passenger"],
                        "replaces": ticket_id,
                        "now": NOW,
                    },
                )
        for update_sql in (
            "UPDATE tickets SET status = 'UNKNOWN' WHERE id = :id",
            "UPDATE tickets SET price_fen = -1 WHERE id = :id",
            "UPDATE tickets SET price_fen = NULL WHERE id = :id",
        ):
            with pytest.raises(IntegrityError):
                with database.engine.begin() as connection:
                    connection.execute(text(update_sql), {"id": ticket_id})

        operation_id = _hex()
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                    "ticket_ids, amount_fen, created_at) VALUES "
                    "(:id, :order_id, :operation_id, 'BOOKING_ISSUED', :tickets, 10000, :now)"
                ),
                {
                    "id": _hex(),
                    "order_id": order_id,
                    "operation_id": operation_id,
                    "tickets": json.dumps([ticket_id]),
                    "now": NOW,
                },
            )
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                        "ticket_ids, amount_fen, created_at) VALUES "
                        "(:id, :order_id, :operation_id, 'BOOKING_ISSUED', '[]', 0, :now)"
                    ),
                    {
                        "id": _hex(),
                        "order_id": order_id,
                        "operation_id": operation_id,
                        "now": NOW,
                    },
                )
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                        "ticket_ids, amount_fen, created_at) VALUES "
                        "(:id, :order_id, :operation_id, 'BOOKING_ISSUED', '[]', -1, :now)"
                    ),
                    {
                        "id": _hex(),
                        "order_id": order_id,
                        "operation_id": _hex(),
                        "now": NOW,
                    },
                )
    finally:
        database.dispose()


def test_deleting_trip_and_conversation_preserves_order_records(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        ids = _insert_prerequisites(database)
        order_id = _insert_order(database, ids)
        ticket_id = _hex()
        operation_id = _hex()
        pending_id = _hex()
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tickets (id, order_id, passenger_id, replaces_ticket_id, "
                    "status, snapshot, price_fen, issued_at) VALUES "
                    "(:id, :order_id, :passenger_id, NULL, 'ISSUED', :snapshot, 10000, :now)"
                ),
                {
                    "id": ticket_id,
                    "order_id": order_id,
                    "passenger_id": ids["passenger"],
                    "snapshot": json.dumps(TICKET_SNAPSHOT, ensure_ascii=False),
                    "now": NOW,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                    "ticket_ids, amount_fen, created_at) VALUES "
                    "(:id, :order_id, :operation_id, 'BOOKING_ISSUED', :tickets, 10000, :now)"
                ),
                {
                    "id": _hex(),
                    "order_id": order_id,
                    "operation_id": operation_id,
                    "tickets": json.dumps([ticket_id]),
                    "now": NOW,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO pending_operations (id, conversation_id, order_id, type, "
                    "status, targets, quote, expected_revision, created_at, expires_at, result) "
                    "VALUES (:id, :conversation_id, :order_id, 'BOOKING', 'SUCCEEDED', '[]', "
                    "'{}', 1, :now, :now, '{}')"
                ),
                {
                    "id": pending_id,
                    "conversation_id": ids["conversation"],
                    "order_id": order_id,
                    "now": NOW,
                },
            )

        with database.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM trips WHERE id = :id"), {"id": ids["trip"]}
            )
            row = connection.execute(
                text("SELECT trip_id FROM orders WHERE id = :id"), {"id": order_id}
            ).one()
            assert row.trip_id is None
            assert connection.execute(
                text("SELECT COUNT(*) FROM tickets WHERE order_id = :id"), {"id": order_id}
            ).scalar_one() == 1
            assert connection.execute(
                text("SELECT COUNT(*) FROM order_events WHERE order_id = :id"),
                {"id": order_id},
            ).scalar_one() == 1

        with database.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM conversations WHERE id = :id"),
                {"id": ids["conversation"]},
            )
            pending = connection.execute(
                text(
                    "SELECT conversation_id, order_id, status FROM pending_operations "
                    "WHERE id = :id"
                ),
                {"id": pending_id},
            ).one()
            assert pending.conversation_id is None
            assert pending.order_id == order_id
            assert pending.status == "SUCCEEDED"
            assert connection.execute(
                text("SELECT COUNT(*) FROM orders WHERE id = :id"), {"id": order_id}
            ).scalar_one() == 1
            assert connection.execute(
                text("SELECT COUNT(*) FROM tickets WHERE order_id = :id"), {"id": order_id}
            ).scalar_one() == 1
            assert connection.execute(
                text("SELECT COUNT(*) FROM order_events WHERE order_id = :id"),
                {"id": order_id},
            ).scalar_one() == 1
    finally:
        database.dispose()


def test_migration_0007_downgrade_and_upgrade_round_trip(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    config = alembic_config(settings.database_url)
    command.downgrade(config, "0006_tool_executions")
    database = Database(settings)
    try:
        assert current_revision(database.engine) == "0006_tool_executions"
        tables = set(inspect(database.engine).get_table_names())
        assert not set(TABLES) & tables
    finally:
        database.dispose()
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        assert current_revision(database.engine) == "0007_orders_ticketing"
        assert set(TABLES) <= set(inspect(database.engine).get_table_names())
    finally:
        database.dispose()
