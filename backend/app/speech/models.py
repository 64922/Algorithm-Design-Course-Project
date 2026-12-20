from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DeviceName = Literal["cuda", "cpu"]


@dataclass(frozen=True)
class DeviceSelection:
    device: DeviceName
    degraded: bool
    degraded_reason: str | None


@dataclass(frozen=True)
class ValidatedAudio:
    content_type: str
    size_bytes: int


@dataclass(frozen=True)
class EngineTranscript:
    text: str
    language: str | None
    duration_seconds: float | None


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str | None
    duration_seconds: float | None
    model: str | None
    device: DeviceName | None
    degraded: bool
    degraded_reason: str | None
