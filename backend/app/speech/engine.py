from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from app.speech.models import DeviceName, EngineTranscript
from app.speech.protocol import EngineFactory, TranscriptionEngine

COMPUTE_TYPES: dict[DeviceName, str] = {"cuda": "float16", "cpu": "int8"}


class FasterWhisperEngine:
    """faster-whisper 本地推理适配器；只从本地模型目录加载，不联网。"""

    def __init__(self, model_dir: Path, *, device: DeviceName) -> None:
        from faster_whisper import WhisperModel  # type: ignore[import-untyped]

        self._model: Any = WhisperModel(
            str(model_dir),
            device=device,
            compute_type=COMPUTE_TYPES[device],
            local_files_only=True,
        )

    def transcribe(self, audio: bytes, *, language: str) -> EngineTranscript:
        segments, info = self._model.transcribe(
            io.BytesIO(audio),
            language=language,
            beam_size=5,
            vad_filter=False,
        )
        text = "".join(str(segment.text) for segment in segments).strip()
        raw_language = getattr(info, "language", None)
        raw_duration = getattr(info, "duration", None)
        language_value = (
            raw_language
            if isinstance(raw_language, str) and raw_language
            else None
        )
        if isinstance(raw_duration, bool) or not isinstance(raw_duration, (int, float)):
            duration_value: float | None = None
        else:
            duration_value = float(raw_duration)
        return EngineTranscript(
            text=text,
            language=language_value,
            duration_seconds=duration_value,
        )


def default_engine_factory(model_dir: Path) -> EngineFactory:
    def factory(device: DeviceName) -> TranscriptionEngine:
        return FasterWhisperEngine(model_dir, device=device)

    return factory
