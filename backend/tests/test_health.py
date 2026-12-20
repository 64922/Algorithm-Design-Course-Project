from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app


def test_health_reports_missing_capabilities_without_leaking_secrets_or_paths(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "DEGRADED"
    assert body["checks"] == {
        "configuration": "OK",
        "database": "OK",
        "migrations": "OK",
        "models": "OK",
        "indexes": "OK",
    }
    capabilities = body["capabilities"]
    assert set(capabilities) == {
        "deepseek",
        "railway_query",
        "nlp_model",
        "knowledge_index",
        "speech",
    }
    assert capabilities["deepseek"] == {
        "available": False,
        "reason": "未配置 DEEPSEEK_API_KEY",
    }
    assert capabilities["railway_query"] == {
        "available": False,
        "reason": "未配置 RAILWAY_API_KEY",
    }
    assert set(body["missing_capabilities"]) == set(capabilities)
    assert "railmind-test.db" not in response.text
    assert ".db" not in response.text
    assert "C:" not in response.text
    assert "D:" not in response.text


def test_health_marks_configured_services_available_without_exposing_keys(
    tmp_path,
    database_url: str,
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        frontend_dist=tmp_path / "dist",
        nlp_model_dir=tmp_path / "missing" / "nlp",
        knowledge_index_dir=tmp_path / "missing" / "knowledge",
        speech_model_dir=tmp_path / "missing" / "speech",
        deepseek_api_key="sk-super-secret-health-value",
        railway_api_key="railway-super-secret-health-value",
    )
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["capabilities"]["deepseek"] == {"available": True, "reason": None}
    assert body["capabilities"]["railway_query"] == {"available": True, "reason": None}
    assert set(body["missing_capabilities"]) == {"nlp_model", "knowledge_index", "speech"}
    assert "sk-super-secret-health-value" not in response.text
    assert "railway-super-secret-health-value" not in response.text


def test_health_fails_with_503_when_database_is_not_migrated(settings: Settings) -> None:
    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    settings.sqlite_path.touch()
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "UNAVAILABLE"
    assert body["checks"]["migrations"] == "FAILED"
    assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert body["error"]["retryable"] is True
    assert "request_id" in body["error"]
    codes = {issue["code"] for issue in body["issues"]}
    assert "migrations_pending" in codes
    assert "railmind-test.db" not in response.text
    assert "C:" not in response.text
    assert "D:" not in response.text


def test_health_fails_with_503_when_a_required_index_is_missing(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)
    with app.state.database.engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_messages_conversation_created_at")

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["indexes"] == "FAILED"
    assert "indexes_missing" in {issue["code"] for issue in body["issues"]}
