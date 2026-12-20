from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import PROJECT_ROOT, Settings


def test_defaults_are_local_and_safe() -> None:
    settings = Settings(_env_file=None)

    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.deepseek_model == "deepseek-flash"
    assert settings.deepseek_base_url == "https://api.deepseek.com"
    assert settings.deepseek_timeout_seconds == 60.0
    assert settings.database_url.startswith("sqlite:///")
    assert settings.database_url.endswith("artifacts/database/railmind.db")
    assert Path(settings.frontend_dist) == PROJECT_ROOT / "frontend" / "dist"
    assert Path(settings.nlp_model_dir) == PROJECT_ROOT / "artifacts" / "models" / "nlp"
    assert (
        Path(settings.knowledge_index_dir)
        == PROJECT_ROOT / "artifacts" / "indexes" / "knowledge"
    )
    assert Path(settings.speech_model_dir) == PROJECT_ROOT / "artifacts" / "models" / "speech"


def test_loads_artifact_directory_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RAILMIND_NLP_MODEL_DIR", str(tmp_path / "nlp"))
    monkeypatch.setenv("RAILMIND_KNOWLEDGE_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("RAILMIND_SPEECH_MODEL_DIR", str(tmp_path / "speech"))

    settings = Settings(_env_file=None)

    assert settings.nlp_model_dir == tmp_path / "nlp"
    assert settings.knowledge_index_dir == tmp_path / "index"
    assert settings.speech_model_dir == tmp_path / "speech"


def test_loads_documented_environment_variables_without_exposing_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-secret-value")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-chat")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("DEEPSEEK_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("RAILWAY_API_KEY", "railway-secret-value")
    monkeypatch.setenv("RAILMIND_PORT", "8010")

    settings = Settings(_env_file=None)

    assert settings.port == 8010
    assert settings.deepseek_model == "deepseek-chat"
    assert settings.deepseek_base_url == "http://127.0.0.1:9999"
    assert settings.deepseek_timeout_seconds == 12.5
    assert settings.deepseek_api_key is not None
    assert settings.deepseek_api_key.get_secret_value() == "sk-test-secret-value"
    assert settings.railway_api_key is not None
    assert settings.railway_api_key.get_secret_value() == "railway-secret-value"
    assert "sk-test-secret-value" not in repr(settings)
    assert "railway-secret-value" not in str(settings)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "example.com"])
def test_rejects_non_loopback_host(host: str) -> None:
    with pytest.raises(ValidationError, match="127.0.0.1"):
        Settings(_env_file=None, host=host)


def test_rejects_invalid_port_and_database_url() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, port=70000)
    with pytest.raises(ValidationError, match="SQLite"):
        Settings(_env_file=None, database_url="postgresql://localhost/railmind")
    with pytest.raises(ValidationError, match="SQLite"):
        Settings(_env_file=None, database_url="sqlite:///:memory:")


def test_rejects_blank_model_and_blank_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, deepseek_model="   ")
    settings = Settings(_env_file=None, deepseek_api_key="   ")
    assert settings.deepseek_api_key is None


def test_rejects_invalid_deepseek_endpoint_and_timeout() -> None:
    with pytest.raises(ValidationError, match="DEEPSEEK_BASE_URL"):
        Settings(_env_file=None, deepseek_base_url="ftp://example.com")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, deepseek_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, deepseek_timeout_seconds=-1)
