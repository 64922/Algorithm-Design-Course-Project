from __future__ import annotations

import io

from app.speech.errors import AudioValidationError
from app.speech.models import ValidatedAudio

MAX_AUDIO_BYTES = 25 * 1024 * 1024
ALLOWED_AUDIO_MIME_TYPES = frozenset(
    {
        "audio/wav",
        "audio/x-wav",
        "audio/webm",
        "audio/ogg",
        "audio/mpeg",
        "audio/mp4",
        "audio/flac",
    }
)


def normalize_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def validate_audio(
    data: bytes,
    *,
    content_type: str | None,
    max_bytes: int = MAX_AUDIO_BYTES,
) -> ValidatedAudio:
    if not data:
        raise AudioValidationError("AUDIO_EMPTY", "音频内容为空，请重新录音后再试")
    if len(data) > max_bytes:
        raise AudioValidationError(
            "AUDIO_TOO_LARGE", "音频文件不能超过 25MB，请缩短录音后再试"
        )
    mime = normalize_content_type(content_type)
    if mime not in ALLOWED_AUDIO_MIME_TYPES:
        raise AudioValidationError(
            "AUDIO_TYPE_UNSUPPORTED",
            "不支持的音频格式，请使用 WAV、WebM、OGG、MP3、MP4 或 FLAC 格式的录音",
        )
    _probe_audio(data)
    return ValidatedAudio(content_type=mime, size_bytes=len(data))


def _probe_audio(data: bytes) -> None:
    try:
        import av

        with av.open(io.BytesIO(data), mode="r") as container:
            streams = container.streams.audio
            if not streams:
                raise ValueError("missing audio stream")
            frame = next(container.decode(streams[0]), None)
            if frame is None:
                raise ValueError("no decodable audio frame")
    except AudioValidationError:
        raise
    except Exception as error:
        raise AudioValidationError(
            "AUDIO_INVALID", "音频内容无效或已损坏，请重新录制后再试"
        ) from error
