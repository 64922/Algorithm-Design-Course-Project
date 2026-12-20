from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.speech.models import TranscriptionResult


class TranscriptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: str
    language: str | None
    duration_seconds: float | None
    model: str | None
    device: Literal["cuda", "cpu"] | None
    degraded: bool
    degraded_reason: str | None

    @classmethod
    def from_result(cls, result: TranscriptionResult) -> TranscriptionResponse:
        return cls(
            text=result.text,
            language=result.language,
            duration_seconds=result.duration_seconds,
            model=result.model,
            device=result.device,
            degraded=result.degraded,
            degraded_reason=result.degraded_reason,
        )
