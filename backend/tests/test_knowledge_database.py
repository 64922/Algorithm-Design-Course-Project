from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.startup import inspect_runtime
from app.database.migrate import current_revision, head_revision, upgrade_database
from app.database.session import Database
from app.rag.models import KnowledgeChunk, KnowledgeDocument


def _insert_document(
    database: Database,
    source_url: str = "https://example.test/a",
    version: str = "v1",
) -> uuid.UUID:
    document_id = uuid.uuid4()
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO knowledge_documents (id, source_url, title, publisher, scope, "
                "version, effective_at, expires_at, verified_at, category, keywords, "
                "content_hash, enabled, unavailable_reason) VALUES (:id, :source_url, "
                "'标题', '机构', '范围', :version, NULL, NULL, '2026-12-20', '购票服务', "
                "'[\"测试\"]', 'hash-1', 1, NULL)"
            ),
            {"id": document_id.hex, "source_url": source_url, "version": version},
        )
    return document_id


def _insert_chunk(
    database: Database,
    document_id: uuid.UUID,
    position: int = 1,
    *,
    parent_id: uuid.UUID | None = None,
) -> uuid.UUID:
    chunk_id = uuid.uuid4()
    with database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO knowledge_chunks (id, document_id, parent_id, section, position, "
                "content, related_ids, location) VALUES (:id, :document_id, :parent_id, "
                "'章节', :position, '原文', '[]', '问答 1')"
            ),
            {
                "id": chunk_id.hex,
                "document_id": document_id.hex,
                "parent_id": parent_id.hex if parent_id else None,
                "position": position,
            },
        )
    return chunk_id


def test_migration_0004_creates_knowledge_tables_columns_constraints_and_fks(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        inspector = inspect(database.engine)
        assert current_revision(database.engine) == head_revision()
        assert head_revision() == "0007_orders_ticketing"
        assert {"knowledge_documents", "knowledge_chunks"} <= set(inspector.get_table_names())

        document_columns = {
            column["name"] for column in inspector.get_columns("knowledge_documents")
        }
        assert {
            "id",
            "source_url",
            "title",
            "publisher",
            "scope",
            "version",
            "effective_at",
            "expires_at",
            "verified_at",
            "category",
            "keywords",
            "content_hash",
            "enabled",
            "unavailable_reason",
        } <= document_columns
        document_uniques = {
            item["name"] for item in inspector.get_unique_constraints("knowledge_documents")
        }
        assert "uq_knowledge_documents_source_url_version" in document_uniques

        chunk_columns = {column["name"] for column in inspector.get_columns("knowledge_chunks")}
        assert {
            "id",
            "document_id",
            "parent_id",
            "section",
            "position",
            "content",
            "related_ids",
            "location",
        } <= chunk_columns
        chunk_uniques = {
            item["name"] for item in inspector.get_unique_constraints("knowledge_chunks")
        }
        assert "uq_knowledge_chunks_document_id_position" in chunk_uniques

        document_fks = inspector.get_foreign_keys("knowledge_chunks")
        by_column = {fk["constrained_columns"][0]: fk for fk in document_fks}
        assert by_column["document_id"]["referred_table"] == "knowledge_documents"
        assert by_column["document_id"]["options"].get("ondelete") == "CASCADE"
        assert by_column["parent_id"]["referred_table"] == "knowledge_chunks"
        assert by_column["parent_id"]["options"].get("ondelete") == "SET NULL"
    finally:
        database.dispose()


def test_knowledge_document_unique_source_version_position_and_foreign_keys(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        document_id = _insert_document(database)
        with pytest.raises(IntegrityError):
            _insert_document(database)
        other_id = _insert_document(database, source_url="https://example.test/b", version="v1")
        assert other_id != document_id
        with pytest.raises(IntegrityError):
            _insert_document(database, source_url="https://example.test/b", version="v1")

        parent_id = _insert_chunk(database, document_id, 1)
        with pytest.raises(IntegrityError):
            _insert_chunk(database, document_id, 1)
        with pytest.raises(IntegrityError):
            _insert_chunk(database, uuid.uuid4(), 2)
        with pytest.raises(IntegrityError):
            _insert_chunk(database, document_id, 2, parent_id=uuid.uuid4())

        child_id = _insert_chunk(database, document_id, 2, parent_id=parent_id)
        with database.session() as session:
            assert session.get(KnowledgeChunk, child_id) is not None

        with database.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM knowledge_documents WHERE id = :id"),
                {"id": document_id.hex},
            )
        with database.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM knowledge_chunks WHERE document_id = :id"),
                    {"id": document_id.hex},
                ).scalar_one()
                == 0
            )
    finally:
        database.dispose()


def test_knowledge_document_model_roundtrip_and_startup_checks(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        document_id = uuid.uuid4()
        with database.session() as session:
            session.add(
                KnowledgeDocument(
                    id=document_id,
                    source_url="https://example.test/model",
                    title="模型测试",
                    publisher="中国铁路12306网站",
                    scope="范围",
                    version="2026-12-20",
                    effective_at=None,
                    expires_at=None,
                    verified_at=datetime(2026, 12, 20, tzinfo=UTC).date(),
                    category="进站与乘车",
                    keywords=["进站", "安检"],
                    content_hash="abc",
                    enabled=True,
                    unavailable_reason=None,
                )
            )
        with database.session() as session:
            stored = session.get(KnowledgeDocument, document_id)
            assert stored is not None
            assert stored.keywords == ["进站", "安检"]
            assert stored.enabled is True

        report = inspect_runtime(database, settings)
        assert report.ready is True
        assert report.checks["models"] == "OK"
        assert report.checks["indexes"] == "OK"
    finally:
        database.dispose()
