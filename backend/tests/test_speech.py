from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.speech.models import EngineTranscript
from app.speech.protocol import TranscriptionEngine
from app.speech.service import SpeechService

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "audio" / "wuhan_shanghai.wav"
MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")


class FakeEngine:
    def __init__(
        self,
        transcript: EngineTranscript | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.transcript = transcript or EngineTranscript(
            text="两个人从武汉去上海，坐高铁二等座。",
            language="zh",
            duration_seconds=4.953,
        )
        self.error = error
        self.calls: list[tuple[bytes, str]] = []

    def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript:
        self.calls.append((audio, language))
        if self.error is not None:
            raise self.error
        return self.transcript


def make_model_dir(tmp_path: Path) -> Path:
    model_dir = tmp_path / "speech-model"
    model_dir.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        (model_dir / name).write_bytes(b"placeholder")
    return model_dir


def make_service(
    tmp_path: Path,
    engine: TranscriptionEngine,
    *,
    model_dir: Path | None = None,
    **overrides: object,
) -> SpeechService:
    options: dict[str, object] = {
        "engine_factory": lambda _device: engine,
        "device_probe": lambda: False,
    }
    options.update(overrides)
    return SpeechService(model_dir or make_model_dir(tmp_path), **options)  # type: ignore[arg-type]


def app_client(settings: Settings, service: SpeechService) -> TestClient:
    upgrade_database(settings.database_url)
    app = create_app(settings, speech_service=service)
    return TestClient(app)


def _error_assert(response, status: int, code: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error["retryable"] in (True, False)
    assert error["request_id"]
    assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
    return dict(error)


def test_audio_transcription_returns_editable_text_and_metadata(
    settings: Settings, tmp_path: Path
) -> None:
    engine = FakeEngine()
    service = make_service(tmp_path, engine)
    with app_client(settings, service) as client:
        assert client.app.state.speech_service is service
        response = client.post(
            "/api/audio/transcriptions",
            files={"file": ("wuhan_shanghai.wav", FIXTURE.read_bytes(), "audio/wav")},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "text": "两个人从武汉去上海，坐高铁二等座。",
        "language": "zh",
        "duration_seconds": 4.953,
        "model": "faster-whisper-small",
        "device": "cpu",
        "degraded": True,
        "degraded_reason": "未检测到可用的 CUDA GPU，当前已降级到 CPU 转写",
    }
    assert len(engine.calls) == 1
    assert engine.calls[0][0] == FIXTURE.read_bytes()
    assert engine.calls[0][1] == "zh"


def test_audio_transcription_unknown_metadata_is_null(settings: Settings, tmp_path: Path) -> None:
    engine = FakeEngine(
        EngineTranscript(text="你好", language=None, duration_seconds=None)
    )
    service = make_service(tmp_path, engine)
    with app_client(settings, service) as client:
        response = client.post(
            "/api/audio/transcriptions",
            files={"file": ("clip.webm", FIXTURE.read_bytes(), "audio/webm;codecs=opus")},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == "你好"
    assert body["language"] is None
    assert body["duration_seconds"] is None


def test_audio_validation_rejects_invalid_uploads(settings: Settings, tmp_path: Path) -> None:
    engine = FakeEngine()
    service = make_service(tmp_path, engine, max_audio_bytes=2048)
    payload = FIXTURE.read_bytes()
    with app_client(settings, service) as client:
        empty = client.post(
            "/api/audio/transcriptions",
            files={"file": ("empty.wav", b"", "audio/wav")},
        )
        too_large = client.post(
            "/api/audio/transcriptions",
            files={"file": ("big.wav", payload, "audio/wav")},
        )
        bad_mime = client.post(
            "/api/audio/transcriptions",
            files={"file": ("note.txt", b"hello", "text/plain")},
        )
        corrupt = client.post(
            "/api/audio/transcriptions",
            files={"file": ("broken.wav", b"RIFF" + b"\x00" * 128, "audio/wav")},
        )
        missing = client.post("/api/audio/transcriptions", data={"other": "value"})
        random_body = client.post(
            "/api/audio/transcriptions",
            files={"file": ("noise.webm", b"not an audio stream" * 8, "audio/webm")},
        )

    _error_assert(empty, 422, "AUDIO_EMPTY")
    _error_assert(too_large, 422, "AUDIO_TOO_LARGE")
    _error_assert(bad_mime, 422, "AUDIO_TYPE_UNSUPPORTED")
    _error_assert(corrupt, 422, "AUDIO_INVALID")
    _error_assert(missing, 422, "AUDIO_MISSING")
    _error_assert(random_body, 422, "AUDIO_INVALID")
    assert engine.calls == []


def test_audio_transcription_reports_missing_model_without_leaking_paths(
    settings: Settings, tmp_path: Path
) -> None:
    missing_dir = tmp_path / "private-user" / "absent-speech-model"
    service = SpeechService(
        missing_dir,
        engine_factory=lambda _device: FakeEngine(),
        device_probe=lambda: False,
    )
    with app_client(settings, service) as client:
        response = client.post(
            "/api/audio/transcriptions",
            files={"file": ("clip.wav", FIXTURE.read_bytes(), "audio/wav")},
        )

    error = _error_assert(response, 503, "SPEECH_MODEL_MISSING")
    assert error["retryable"] is False
    assert str(tmp_path) not in response.text
    assert "absent-speech-model" not in response.text
    assert "Traceback" not in response.text
