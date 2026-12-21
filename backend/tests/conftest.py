from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app

ENV_KEYS = (
    "RAILMIND_APP_MODE",
    "RAILMIND_HOST",
    "RAILMIND_PORT",
    "RAILMIND_DATABASE_URL",
    "RAILMIND_FRONTEND_DIST",
    "RAILMIND_NLP_MODEL_DIR",
    "RAILMIND_KNOWLEDGE_INDEX_DIR",
    "RAILMIND_SPEECH_MODEL_DIR",
    "RAILMIND_EXPERIMENTS_DIR",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_MODEL",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_TIMEOUT_SECONDS",
    "RAILWAY_API_KEY",
    "RAILWAY_JISU_APPKEY",
    "JISU_API_KEY",
    "JISU_APPKEY",
    "RAILWAY_TIMEOUT_SECONDS",
    "RAILWAY_JISU_BASE_URL",
)


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'railmind-test.db').as_posix()}"


@pytest.fixture
def settings(tmp_path: Path, database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        app_mode="production",
        host="127.0.0.1",
        port=8000,
        database_url=database_url,
        frontend_dist=tmp_path / "dist",
        nlp_model_dir=tmp_path / "artifacts" / "models" / "nlp",
        knowledge_index_dir=tmp_path / "artifacts" / "indexes" / "knowledge",
        speech_model_dir=tmp_path / "artifacts" / "models" / "speech",
        deepseek_api_key=None,
        railway_api_key=None,
    )


@pytest.fixture
def api_app(settings: Settings):  # type: ignore[no-untyped-def]
    upgrade_database(settings.database_url)
    app = create_app(settings)
    try:
        yield app
    finally:
        app.state.database.dispose()


@pytest.fixture
def client(api_app) -> Iterator[TestClient]:  # type: ignore[no-untyped-def]
    with TestClient(api_app) as test_client:
        yield test_client
