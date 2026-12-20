from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from run_support import capture_railmind_logs
from test_speech_runtime import FIXTURE_BYTES, StubEngine, make_model_dir

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.speech.protocol import TranscriptionEngine
from app.speech.service import SpeechService


def test_transcription_failure_endpoint_returns_503_without_leaks(
    settings: Settings, tmp_path: Path
) -> None:
    secret = "C:\\private\\microphone-secret.wav"
    engine = StubEngine(error=RuntimeError(f"boom {secret}"))
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: engine,
        device_probe=lambda: False,
    )
    upgrade_database(settings.database_url)
    app = create_app(settings, speech_service=service)
    with capture_railmind_logs() as logs:
        with TestClient(app) as client:
            response = client.post(
                "/api/audio/transcriptions",
                files={"file": ("clip.wav", FIXTURE_BYTES, "audio/wav")},
            )

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == "SPEECH_TRANSCRIPTION_FAILED"
    assert error["retryable"] is True
    assert secret not in response.text
    assert str(tmp_path) not in response.text
    assert "Traceback" not in response.text
    assert secret not in "\n".join(logs)
    assert str(tmp_path) not in "\n".join(logs)

def test_corrupt_model_endpoint_returns_503(settings: Settings, tmp_path: Path) -> None:
    def factory(_device: str) -> TranscriptionEngine:
        raise RuntimeError(f"corrupt weights in {tmp_path}")

    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=factory,  # type: ignore[arg-type]
        device_probe=lambda: False,
    )
    upgrade_database(settings.database_url)
    app = create_app(settings, speech_service=service)
    with TestClient(app) as client:
        response = client.post(
            "/api/audio/transcriptions",
            files={"file": ("clip.wav", FIXTURE_BYTES, "audio/wav")},
        )

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == "SPEECH_MODEL_UNAVAILABLE"
    assert error["retryable"] is False
    assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
    assert str(tmp_path) not in response.text
    assert "Traceback" not in response.text

def test_audio_endpoint_does_not_modify_conversations(
    settings: Settings, tmp_path: Path
) -> None:
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: StubEngine(),
        device_probe=lambda: False,
    )
    upgrade_database(settings.database_url)
    app = create_app(settings, speech_service=service)
    with TestClient(app) as client:
        created = client.post("/api/conversations", json={"title": "语音测试"})
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        before = client.get(f"/api/conversations/{conversation_id}/messages").json()
        response = client.post(
            "/api/audio/transcriptions",
            files={"file": ("clip.wav", FIXTURE_BYTES, "audio/wav")},
        )
        after = client.get(f"/api/conversations/{conversation_id}/messages").json()
        listed = client.get("/api/conversations").json()["items"]

    assert response.status_code == 200, response.text
    assert before == {"items": []}
    assert after == before
    assert len(listed) == 1
    assert "source" not in response.json()
