from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from test_speech_runtime import FIXTURE_BYTES, make_model_dir

from app.speech.models import EngineTranscript
from app.speech.service import SpeechService


def test_cancelled_worker_failure_releases_slot_once_and_next_request_runs(
    tmp_path: Path,
) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = 0

    class FailAfterCancelEngine:
        def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                if not release.wait(timeout=3.0):
                    raise TimeoutError("test release gate timed out")
                raise RuntimeError("late failure after caller cancelled")
            return EngineTranscript(text="恢复后成功", language="zh", duration_seconds=1.0)

    async def scenario() -> None:
        service = SpeechService(
            make_model_dir(tmp_path),
            engine_factory=lambda _device: FailAfterCancelEngine(),
            device_probe=lambda: False,
        )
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
            await asyncio.wait_for(task, timeout=1.0)
        except asyncio.CancelledError:
            pass
        else:  # pragma: no cover
            raise AssertionError("expected cancellation")
        second = asyncio.create_task(
            service.transcribe(FIXTURE_BYTES, content_type="audio/wav")
        )
        await asyncio.sleep(0.03)
        assert calls == 1
        release.set()
        result = await asyncio.wait_for(second, timeout=2.0)
        assert result.text == "恢复后成功"
        assert calls == 2

    asyncio.run(scenario())
