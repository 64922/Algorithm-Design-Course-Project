from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from app.speech.models import DeviceName, EngineTranscript


class TranscriptionEngine(Protocol):
    def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript: ...


EngineFactory = Callable[[DeviceName], TranscriptionEngine]
DeviceProbe = Callable[[], bool]
