from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

from app.core.config import Settings
from app.speech.device import cuda_available, initial_device_selection
from app.speech.engine import default_engine_factory
from app.speech.errors import (
    AudioValidationError,
    SpeechError,
    SpeechModelMissingError,
    SpeechModelUnavailableError,
    SpeechTranscriptionError,
)
from app.speech.models import (
    DeviceName,
    TranscriptionResult,
    ValidatedAudio,
)
from app.speech.protocol import DeviceProbe, EngineFactory, TranscriptionEngine
from app.speech.validation import MAX_AUDIO_BYTES, validate_audio

logger = logging.getLogger("railmind")

REQUIRED_MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")
DEFAULT_MODEL_NAME = "faster-whisper-small"
DEFAULT_LANGUAGE = "zh"


class SpeechService:
    """本地语音转写服务：懒加载模型、有界并发、阻塞推理移出事件循环。"""

    def __init__(
        self,
        model_dir: Path,
        *,
        engine_factory: EngineFactory | None = None,
        device_probe: DeviceProbe | None = None,
        prefer_gpu: bool = True,
        max_concurrency: int = 1,
        max_audio_bytes: int = MAX_AUDIO_BYTES,
        language: str = DEFAULT_LANGUAGE,
        model_name: str = DEFAULT_MODEL_NAME,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("语音转写并发上限必须大于 0")
        if max_audio_bytes < 1:
            raise ValueError("音频大小上限必须大于 0")
        self._model_dir = Path(model_dir)
        self._engine_factory = engine_factory or default_engine_factory(self._model_dir)
        self._device_probe: DeviceProbe = device_probe or cuda_available
        self._prefer_gpu = prefer_gpu
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._max_audio_bytes = max_audio_bytes
        self._language = language
        self._model_name = model_name
        self._load_lock = threading.RLock()
        self._engine: TranscriptionEngine | None = None
        self._device: DeviceName | None = None
        self._degraded = False
        self._degraded_reason: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> SpeechService:
        return cls(settings.speech_model_dir)

    @property
    def max_audio_bytes(self) -> int:
        return self._max_audio_bytes

    async def transcribe(self, audio: bytes, *, content_type: str | None) -> TranscriptionResult:
        validated = await asyncio.to_thread(
            validate_audio,
            audio,
            content_type=content_type,
            max_bytes=self._max_audio_bytes,
        )
        await self._semaphore.acquire()
        try:
            worker = asyncio.ensure_future(
                asyncio.to_thread(self._transcribe_sync, audio, validated)
            )
        except BaseException:
            self._semaphore.release()
            raise

        def _release_when_done(future: asyncio.Future[TranscriptionResult]) -> None:
            if not future.cancelled():
                _ = future.exception()
            self._semaphore.release()

        # 槽位必须等底层线程真正结束才释放；调用方取消时仍立即返回。
        worker.add_done_callback(_release_when_done)
        return await asyncio.shield(worker)

    def _transcribe_sync(self, audio: bytes, validated: ValidatedAudio) -> TranscriptionResult:
        self._ensure_model_files()
        engine, device, degraded, reason = self._ensure_engine()
        started = time.perf_counter()
        try:
            transcript = engine.transcribe(audio, language=self._language)
        except SpeechError:
            raise
        except Exception as error:
            if device == "cuda":
                logger.warning(
                    "GPU 语音推理失败，尝试降级 CPU error=%s", type(error).__name__
                )
                engine, device, degraded, reason = self._fallback_to_cpu(
                    "GPU 推理失败或显存不足，当前已降级到 CPU 转写"
                )
                try:
                    transcript = engine.transcribe(audio, language=self._language)
                except SpeechError:
                    raise
                except Exception as fallback_error:
                    logger.warning(
                        "语音转写失败 error=%s", type(fallback_error).__name__
                    )
                    raise self._map_transcription_error(fallback_error) from None
            else:
                logger.warning("语音转写失败 error=%s", type(error).__name__)
                raise self._map_transcription_error(error) from None
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = transcript.text.strip()
        logger.info(
            "语音转写完成 device=%s degraded=%s chars=%d bytes=%d duration_ms=%.1f",
            device,
            degraded,
            len(text),
            validated.size_bytes,
            elapsed_ms,
        )
        return TranscriptionResult(
            text=text,
            language=transcript.language,
            duration_seconds=transcript.duration_seconds,
            model=self._model_name,
            device=device,
            degraded=degraded,
            degraded_reason=reason,
        )

    def _ensure_model_files(self) -> None:
        if not self._model_dir.is_dir():
            raise SpeechModelMissingError()
        for name in REQUIRED_MODEL_FILES:
            if not (self._model_dir / name).is_file():
                raise SpeechModelMissingError()

    def _ensure_engine(self) -> tuple[TranscriptionEngine, DeviceName, bool, str | None]:
        with self._load_lock:
            if self._engine is not None and self._device is not None:
                return self._engine, self._device, self._degraded, self._degraded_reason
            selection = initial_device_selection(
                prefer_gpu=self._prefer_gpu,
                probe=self._device_probe,
            )
            if selection.device == "cuda":
                try:
                    engine = self._engine_factory("cuda")
                except SpeechError:
                    raise
                except Exception as error:
                    logger.warning(
                        "GPU 语音模型加载失败，尝试降级 CPU error=%s",
                        type(error).__name__,
                    )
                    return self._fallback_to_cpu(
                        "GPU 模型加载失败，当前已降级到 CPU 转写"
                    )
            else:
                try:
                    engine = self._engine_factory("cpu")
                except SpeechError:
                    raise
                except Exception as error:
                    logger.warning(
                        "语音模型加载失败 device=cpu error=%s", type(error).__name__
                    )
                    raise SpeechModelUnavailableError() from None
            self._engine = engine
            self._device = selection.device
            self._degraded = selection.degraded
            self._degraded_reason = selection.degraded_reason
            return engine, selection.device, selection.degraded, selection.degraded_reason

    def _fallback_to_cpu(
        self, reason: str
    ) -> tuple[TranscriptionEngine, DeviceName, bool, str | None]:
        with self._load_lock:
            if self._engine is not None and self._device == "cpu":
                return self._engine, "cpu", True, self._degraded_reason or reason
            try:
                cpu_engine = self._engine_factory("cpu")
            except SpeechError:
                raise
            except Exception as error:
                logger.warning(
                    "CPU 语音模型加载失败 error=%s", type(error).__name__
                )
                raise SpeechModelUnavailableError() from None
            self._engine = cpu_engine
            self._device = "cpu"
            self._degraded = True
            self._degraded_reason = reason
            return cpu_engine, "cpu", True, reason

    @staticmethod
    def _map_transcription_error(error: Exception) -> SpeechError:
        module = type(error).__module__
        name = type(error).__name__
        if module.startswith("av") or name in {"InvalidDataError", "DecoderError"}:
            return AudioValidationError(
                "AUDIO_INVALID", "音频内容无效或已损坏，请重新录制后再试"
            )
        return SpeechTranscriptionError()
