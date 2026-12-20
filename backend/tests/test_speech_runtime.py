from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from run_support import capture_railmind_logs

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.speech.errors import AudioValidationError, SpeechTranscriptionError
from app.speech.models import EngineTranscript, TranscriptionResult
from app.speech.protocol import TranscriptionEngine
from app.speech.service import SpeechService

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "audio" / "wuhan_shanghai.wav"
FIXTURE_BYTES = FIXTURE.read_bytes()
MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")


class StubEngine:
    def __init__(
        self,
        *,
        transcript: EngineTranscript | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
        on_start: threading.Event | None = None,
        release: threading.Event | None = None,
    ) -> None:
        self.transcript = transcript or EngineTranscript(
            text="两个人从武汉去上海，坐高铁二等座。",
            language="zh",
            duration_seconds=4.953,
        )
        self.error = error
        self.delay = delay
        self.on_start = on_start
        self.release = release
        self.calls = 0

    def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript:
        self.calls += 1
        if self.on_start is not None:
            self.on_start.set()
        if self.release is not None:
            if not self.release.wait(timeout=3.0):
                raise TimeoutError("test release gate timed out")
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.transcript


def make_model_dir(tmp_path: Path) -> Path:
    model_dir = tmp_path / "speech-model"
    model_dir.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        (model_dir / name).write_bytes(b"placeholder")
    return model_dir


def run_transcribe(
    service: SpeechService,
    *,
    audio: bytes = FIXTURE_BYTES,
    content_type: str = "audio/wav",
) -> TranscriptionResult:
    return asyncio.run(service.transcribe(audio, content_type=content_type))


def test_gpu_available_uses_cuda_without_degradation(tmp_path: Path) -> None:
    cuda_engine = StubEngine()
    factory_calls: list[str] = []

    def factory(device: str) -> TranscriptionEngine:
        factory_calls.append(device)
        return cuda_engine

    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=factory,  # type: ignore[arg-type]
        device_probe=lambda: True,
    )
    result = run_transcribe(service)

    assert result.device == "cuda"
    assert result.degraded is False
    assert result.degraded_reason is None
    assert factory_calls == ["cuda"]


def test_gpu_load_failure_falls_back_to_cpu_with_degraded_reason(tmp_path: Path) -> None:
    cpu_engine = StubEngine()
    factory_calls: list[str] = []

    def factory(device: str) -> TranscriptionEngine:
        factory_calls.append(device)
        if device == "cuda":
            raise RuntimeError("CUDA driver initialization failed")
        return cpu_engine

    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=factory,  # type: ignore[arg-type]
        device_probe=lambda: True,
    )
    result = run_transcribe(service)

    assert factory_calls == ["cuda", "cpu"]
    assert result.device == "cpu"
    assert result.degraded is True
    assert result.degraded_reason is not None
    assert "已降级到 CPU" in result.degraded_reason
    assert cpu_engine.calls == 1


def test_gpu_inference_failure_falls_back_to_cpu(tmp_path: Path) -> None:
    cpu_engine = StubEngine()
    factory_calls: list[str] = []

    def factory(device: str) -> TranscriptionEngine:
        factory_calls.append(device)
        if device == "cuda":
            return StubEngine(error=RuntimeError("CUDA out of memory"))
        return cpu_engine

    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=factory,  # type: ignore[arg-type]
        device_probe=lambda: True,
    )
    result = run_transcribe(service)

    assert factory_calls == ["cuda", "cpu"]
    assert result.device == "cpu"
    assert result.degraded is True
    assert result.degraded_reason is not None
    assert "显存" in result.degraded_reason
    assert cpu_engine.calls == 1


def test_explicit_cpu_preference_is_not_marked_degraded(tmp_path: Path) -> None:
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: StubEngine(),  # type: ignore[arg-type]
        device_probe=lambda: True,
        prefer_gpu=False,
    )
    result = run_transcribe(service)

    assert result.device == "cpu"
    assert result.degraded is False
    assert result.degraded_reason is None


def test_corrupt_model_directory_returns_model_unavailable(tmp_path: Path) -> None:
    def factory(_device: str) -> TranscriptionEngine:
        raise RuntimeError(f"failed to read {tmp_path / 'broken-model.bin'}")

    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=factory,  # type: ignore[arg-type]
        device_probe=lambda: False,
    )
    try:
        run_transcribe(service)
    except Exception as error:  # noqa: BLE001
        assert type(error).__name__ == "SpeechModelUnavailableError"
        assert "无法加载" in str(error)
        assert str(tmp_path) not in str(error)
    else:  # pragma: no cover
        raise AssertionError("expected SpeechModelUnavailableError")


def test_transcription_failure_maps_to_retryable_error_without_leaking_details(
    tmp_path: Path,
) -> None:
    secret = "C:\\private\\secret-audio.wav"
    engine = StubEngine(error=RuntimeError(f"inference failed at {secret}"))
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: engine,  # type: ignore[arg-type]
        device_probe=lambda: False,
    )
    with capture_railmind_logs() as logs:
        try:
            run_transcribe(service)
        except SpeechTranscriptionError as error:
            assert error.code == "SPEECH_TRANSCRIPTION_FAILED"
            assert error.retryable is True
            assert secret not in error.message
            assert str(tmp_path) not in error.message
        else:  # pragma: no cover
            raise AssertionError("expected SpeechTranscriptionError")

    joined = "\n".join(logs)
    assert "Traceback" not in joined
    assert secret not in joined
    assert str(tmp_path) not in joined
    assert "speech-model" not in joined


def test_engine_decode_error_maps_to_audio_validation_error(tmp_path: Path) -> None:
    class InvalidDataError(Exception):
        pass

    InvalidDataError.__module__ = "av.error"
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: StubEngine(error=InvalidDataError("bad")),
        device_probe=lambda: False,  # type: ignore[arg-type]
    )
    try:
        run_transcribe(service)
    except AudioValidationError as error:
        assert error.code == "AUDIO_INVALID"
        assert error.retryable is False
    else:  # pragma: no cover
        raise AssertionError("expected AudioValidationError")


def test_blocking_inference_does_not_block_health_endpoint(
    settings: Settings, tmp_path: Path
) -> None:
    started = threading.Event()
    release = threading.Event()
    engine = StubEngine(on_start=started, release=release)

    async def scenario() -> None:
        service = SpeechService(
            make_model_dir(tmp_path),
            engine_factory=lambda _device: engine,
            device_probe=lambda: False,
        )
        upgrade_database(settings.database_url)
        app = create_app(settings, speech_service=service)
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", timeout=2.0
            ) as client:
                post_task = asyncio.create_task(
                    client.post(
                        "/api/audio/transcriptions",
                        files={"file": ("clip.wav", FIXTURE_BYTES, "audio/wav")},
                    )
                )
                deadline = time.monotonic() + 2.0
                while not started.is_set() and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                assert started.is_set(), "engine did not start in worker thread"
                assert not post_task.done()
                ticks = 0
                for _ in range(5):
                    await asyncio.sleep(0.01)
                    ticks += 1
                assert ticks == 5
                health = await asyncio.wait_for(client.get("/api/health"), timeout=0.5)
                assert health.status_code == 200
                assert not post_task.done()
                release.set()
                response = await asyncio.wait_for(post_task, timeout=1.0)
                assert response.status_code == 200, response.text
                assert response.json()["text"] == "两个人从武汉去上海，坐高铁二等座。"
                assert engine.calls == 1
        finally:
            release.set()
            app.state.database.dispose()

    asyncio.run(scenario())


def test_concurrency_is_bounded(tmp_path: Path) -> None:
    lock = threading.Lock()
    state = {"active": 0, "max_active": 0, "calls": 0}

    class CountingEngine:
        def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript:
            with lock:
                state["active"] += 1
                state["calls"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            time.sleep(0.05)
            with lock:
                state["active"] -= 1
            return EngineTranscript(text="并发", language="zh", duration_seconds=1.0)

    async def scenario() -> None:
        service = SpeechService(
            make_model_dir(tmp_path),
            engine_factory=lambda _device: CountingEngine(),
            device_probe=lambda: False,
            max_concurrency=2,
        )
        results = await asyncio.gather(
            *[
                service.transcribe(FIXTURE_BYTES, content_type="audio/wav")
                for _ in range(5)
            ]
        )
        assert [result.text for result in results] == ["并发"] * 5

    asyncio.run(scenario())
    assert state["calls"] == 5
    assert state["max_active"] == 2


def test_cancel_releases_semaphore_and_does_not_write_audio_to_disk(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    engine = StubEngine(on_start=started, release=release)

    async def scenario() -> None:
        model_dir = make_model_dir(tmp_path)
        service = SpeechService(
            model_dir,
            engine_factory=lambda _device: engine,
            device_probe=lambda: False,
        )
        before = {
            path.relative_to(tmp_path)
            for path in tmp_path.rglob("*")
            if path.is_file()
        }
        task = asyncio.create_task(
            service.transcribe(FIXTURE_BYTES, content_type="audio/wav")
        )
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.005)
        assert started.is_set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:  # pragma: no cover
            raise AssertionError("expected cancellation")
        release.set()
        result = await service.transcribe(FIXTURE_BYTES, content_type="audio/wav")
        assert result.text == "两个人从武汉去上海，坐高铁二等座。"
        after = {
            path.relative_to(tmp_path)
            for path in tmp_path.rglob("*")
            if path.is_file()
        }
        assert after == before

    asyncio.run(scenario())


def test_successful_transcription_logs_do_not_contain_audio_or_paths(
    tmp_path: Path,
) -> None:
    service = SpeechService(
        make_model_dir(tmp_path),
        engine_factory=lambda _device: StubEngine(),
        device_probe=lambda: False,
    )
    with capture_railmind_logs() as logs:
        result = run_transcribe(service)

    assert result.text
    joined = "\n".join(logs)
    assert "语音转写完成" in joined
    assert "device=cpu" in joined
    assert "degraded=True" in joined
    assert str(tmp_path) not in joined
    assert "speech-model" not in joined
    assert "RIFF" not in joined
    assert "Traceback" not in joined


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
