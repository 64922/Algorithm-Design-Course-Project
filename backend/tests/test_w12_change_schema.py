from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_w10_ticketing_schema import (
    NOW,
    _hex,
    _insert_order,
    _insert_prerequisites,
)

from app.core.config import Settings
from app.database.migrate import current_revision, head_revision, upgrade_database
from app.database.session import Database


def test_change_events_pending_and_ticket_status_use_existing_0007_constraints(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        assert head_revision() == "0007_orders_ticketing"
        assert current_revision(database.engine) == "0007_orders_ticketing"
        ids = _insert_prerequisites(database)
        order_id = _insert_order(database, ids, number="RM-CHANGE01")
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                    "ticket_ids, amount_fen, created_at) VALUES "
                    "(:id, :order_id, :operation_id, 'CHANGE_SUCCEEDED', '[]', 900, :now)"
                ),
                {
                    "id": _hex(),
                    "order_id": order_id,
                    "operation_id": _hex(),
                    "now": NOW,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO pending_operations (id, conversation_id, order_id, type, "
                    "status, targets, quote, expected_revision, created_at, expires_at, result) "
                    "VALUES (:id, :conversation_id, :order_id, 'CHANGE', 'PENDING', '[]', "
                    "'{}', 1, :now, :now, NULL)"
                ),
                {
                    "id": _hex(),
                    "conversation_id": ids["conversation"],
                    "order_id": order_id,
                    "now": NOW,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO tickets (id, order_id, passenger_id, replaces_ticket_id, "
                    "status, snapshot, price_fen, issued_at) VALUES "
                    "(:id, :order_id, :passenger_id, NULL, 'CHANGED', '{}', 100, :now)"
                ),
                {
                    "id": _hex(),
                    "order_id": order_id,
                    "passenger_id": ids["passenger"],
                    "now": NOW,
                },
            )
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO order_events (id, order_id, operation_id, event_type, "
                        "ticket_ids, amount_fen, created_at) VALUES "
                        "(:id, :order_id, :operation_id, 'UNKNOWN_EVENT', '[]', NULL, :now)"
                    ),
                    {
                        "id": _hex(),
                        "order_id": order_id,
                        "operation_id": _hex(),
                        "now": NOW,
                    },
                )
        assert uuid.UUID(ids["trip"])
    finally:
        database.dispose()
