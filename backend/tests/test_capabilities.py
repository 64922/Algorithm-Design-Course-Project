from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.capabilities import evaluate_capabilities
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app


def _settings(tmp_path: Path, database_url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "database_url": database_url,
        "frontend_dist": tmp_path / "dist",
        "nlp_model_dir": tmp_path / "artifacts" / "nlp",
        "knowledge_index_dir": tmp_path / "artifacts" / "knowledge",
        "speech_model_dir": tmp_path / "artifacts" / "speech",
        "deepseek_api_key": None,
        "railway_api_key": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_missing_artifact_directories_are_unavailable(tmp_path: Path, database_url: str) -> None:
    capabilities = evaluate_capabilities(_settings(tmp_path, database_url))

    for name in ("nlp_model", "knowledge_index", "speech"):
        assert capabilities[name].available is False
        assert capabilities[name].reason


def test_empty_artifact_directories_are_unavailable(tmp_path: Path, database_url: str) -> None:
    settings = _settings(tmp_path, database_url)
    for directory in (
        settings.nlp_model_dir,
        settings.knowledge_index_dir,
        settings.speech_model_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "nested").mkdir()

    capabilities = evaluate_capabilities(settings)

    for name in ("nlp_model", "knowledge_index", "speech"):
        assert capabilities[name].available is False
        assert capabilities[name].reason


def test_populated_artifact_directories_are_available_and_health_hides_paths(
    tmp_path: Path, database_url: str
) -> None:
    settings = _settings(tmp_path, database_url)
    (settings.nlp_model_dir / "nested").mkdir(parents=True)
    (settings.nlp_model_dir / "nested" / "model.bin").write_bytes(b"model")
    settings.knowledge_index_dir.mkdir(parents=True)
    (settings.knowledge_index_dir / "index.json").write_text("{}", encoding="utf-8")
    settings.speech_model_dir.mkdir(parents=True)
    (settings.speech_model_dir / "weights.bin").write_bytes(b"weights")

    capabilities = evaluate_capabilities(settings)
    for name in ("nlp_model", "knowledge_index", "speech"):
        assert capabilities[name].available is True
        assert capabilities[name].reason is None

    upgrade_database(settings.database_url)
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "DEGRADED"
    for name in ("nlp_model", "knowledge_index", "speech"):
        assert body["capabilities"][name] == {"available": True, "reason": None}
    assert set(body["missing_capabilities"]) == {"deepseek", "railway_query"}
    assert str(tmp_path) not in response.text
    assert "artifacts" not in response.text
