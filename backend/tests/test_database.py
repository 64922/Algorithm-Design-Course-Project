from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.conversation import models as _conversation_models  # noqa: F401
from app.core.config import Settings
from app.database.base import Base
from app.database.migrate import current_revision, head_revision, upgrade_database
from app.database.session import Database
from app.rag import models as _rag_models  # noqa: F401
from app.railway import models as _railway_models  # noqa: F401


def _insert_conversation(database: Database, title: str = "武汉往返上海") -> str:
    conversation_id = uuid.uuid4()
    now = datetime.now(UTC)
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES (:id, :title, :created_at, :updated_at)"
            ),
            {
                "id": conversation_id.hex,
                "title": title,
                "created_at": now,
                "updated_at": now,
            },
        )
    return conversation_id.hex


def test_migrations_create_contract_tables_indexes_and_revision(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        tables = set(inspector.get_table_names())
        assert {
            "alembic_version",
            "conversations",
            "messages",
            "conversation_states",
            "agent_runs",
        } <= tables
        assert current_revision(database.engine) == head_revision()

        conversation_indexes = {index["name"] for index in inspector.get_indexes("conversations")}
        assert "ix_conversations_updated_at" in conversation_indexes

        message_indexes = {index["name"] for index in inspector.get_indexes("messages")}
        assert "ix_messages_conversation_created_at" in message_indexes
        message_uniques = {
            constraint["name"] for constraint in inspector.get_unique_constraints("messages")
        }
        assert "uq_messages_conversation_client_message" in message_uniques

        message_columns = {column["name"] for column in inspector.get_columns("messages")}
        assert {
            "id",
            "conversation_id",
            "client_message_id",
            "role",
            "content",
            "citations",
            "status",
            "feedback",
            "created_at",
        } <= message_columns
    finally:
        database.dispose()


def test_repeated_migrations_preserve_existing_data(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        conversation_id = _insert_conversation(database)
        upgrade_database(settings.database_url)
        upgrade_database(settings.database_url)

        with database.engine.connect() as connection:
            row = connection.execute(
                text("SELECT id, title FROM conversations WHERE id = :id"),
                {"id": conversation_id},
            ).one()
        assert row.title == "武汉往返上海"
        assert current_revision(database.engine) == head_revision()
    finally:
        database.dispose()


def test_foreign_keys_are_enabled_on_every_connection(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.engine.connect() as first, database.engine.connect() as second:
            assert first.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            assert second.execute(text("PRAGMA foreign_keys")).scalar_one() == 1

        now = datetime.now(UTC)
        with pytest.raises(IntegrityError):
            with database.engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO messages (id, conversation_id, client_message_id, role, "
                        "content, citations, status, feedback, created_at) VALUES "
                        "(:id, :conversation_id, :client_message_id, 'user', '你好', '[]', "
                        "'COMPLETED', NULL, :created_at)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "conversation_id": uuid.uuid4().hex,
                        "client_message_id": "client-1",
                        "created_at": now,
                    },
                )

        conversation_id = _insert_conversation(database)
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO messages (id, conversation_id, client_message_id, role, content, "
                    "citations, status, feedback, created_at) VALUES "
                    "(:id, :conversation_id, :client_message_id, 'user', '你好', '[]', "
                    "'COMPLETED', NULL, :created_at)"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "conversation_id": conversation_id,
                    "client_message_id": "client-1",
                    "created_at": now,
                },
            )
        with database.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM conversations WHERE id = :id"), {"id": conversation_id}
            )
            remaining = connection.execute(
                text("SELECT COUNT(*) FROM messages WHERE conversation_id = :id"),
                {"id": conversation_id},
            ).scalar_one()
        assert remaining == 0
    finally:
        database.dispose()


def test_model_metadata_matches_created_contract_tables() -> None:
    assert set(Base.metadata.tables) == {
        "conversations",
        "messages",
        "conversation_states",
        "agent_runs",
        "tool_executions",
        "stations",
        "simulated_services",
        "simulated_inventory",
        "knowledge_documents",
        "knowledge_chunks",
        "passengers",
        "trips",
        "trip_segments",
        "trip_legs",
        "trip_passengers",
        "orders",
        "tickets",
        "pending_operations",
        "order_events",
    }
    updated_at_indexes = {index.name for index in Base.metadata.tables["conversations"].indexes}
    assert "ix_conversations_updated_at" in updated_at_indexes
    message_indexes = {index.name for index in Base.metadata.tables["messages"].indexes}
    assert "ix_messages_conversation_created_at" in message_indexes
    run_indexes = {index.name for index in Base.metadata.tables["agent_runs"].indexes}
    assert "ix_agent_runs_conversation_started_at" in run_indexes
