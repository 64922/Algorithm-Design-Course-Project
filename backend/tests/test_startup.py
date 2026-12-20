from __future__ import annotations

from app.core.config import Settings
from app.core.startup import inspect_runtime
from app.database.migrate import upgrade_database
from app.database.session import Database


def test_unmigrated_database_is_not_ready(settings: Settings) -> None:
    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    settings.sqlite_path.touch()
    database = Database(settings)
    try:
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["database"] == "OK"
    assert report.checks["migrations"] == "FAILED"
    assert "migrations_pending" in {issue.code for issue in report.issues}


def test_first_startup_after_migration_is_ready_and_lists_missing_capabilities(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is True
    assert report.checks == {
        "configuration": "OK",
        "database": "OK",
        "migrations": "OK",
        "models": "OK",
        "indexes": "OK",
    }
    assert report.issues == []
    assert set(report.missing_capabilities) == {
        "deepseek",
        "railway_query",
        "nlp_model",
        "knowledge_index",
        "speech",
    }


def test_repeated_startup_reports_ready(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        first = inspect_runtime(database, settings)
        second = inspect_runtime(database, settings)
    finally:
        database.dispose()
    assert first.ready and second.ready


def test_missing_database_file_is_not_ready_and_not_created(settings: Settings) -> None:
    database = Database(settings)
    try:
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["database"] == "FAILED"
    assert report.issues[0].code == "database_missing"
    assert not settings.sqlite_path.exists()


def test_wrong_migration_revision_is_not_ready(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("UPDATE alembic_version SET version_num = '9999_future'")
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["migrations"] == "FAILED"
    assert "migration_version_mismatch" in {issue.code for issue in report.issues}


def test_missing_index_is_reported(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX ix_conversations_updated_at")
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["indexes"] == "FAILED"
    assert "indexes_missing" in {issue.code for issue in report.issues}


def test_missing_model_table_is_reported(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE messages")
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["models"] == "FAILED"
    assert "models_missing" in {issue.code for issue in report.issues}


def test_missing_columns_are_reported(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE conversations RENAME COLUMN title TO name")
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    assert report.ready is False
    assert report.checks["models"] == "FAILED"
    assert "model_schema_mismatch" in {issue.code for issue in report.issues}
