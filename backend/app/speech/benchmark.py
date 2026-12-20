"""本地语音转写实测入口：对固定音频运行真实 SpeechService 并输出 JSON 指标。"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

from app.core.config import DEFAULT_SPEECH_MODEL_DIR
from app.speech.service import SpeechService


def _gpu_used_mb() -> float | None:
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        free, total = torch.cuda.mem_get_info()
        return round((total - free) / (1024 * 1024), 1)
    except Exception:
        return None


class _GpuSampler:
    def __init__(self) -> None:
        self.baseline = _gpu_used_mb()
        self.peak = self.baseline
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.baseline is None:
            return

        def loop() -> None:
            while not self._stop.is_set():
                current = _gpu_used_mb()
                if current is not None and (self.peak is None or current > self.peak):
                    self.peak = current
                self._stop.wait(0.02)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def _service_for_device(
    model_dir: Path, device: str, language: str
) -> SpeechService:
    if device == "cpu":
        return SpeechService(model_dir, prefer_gpu=False, language=language)
    if device == "cuda":
        return SpeechService(model_dir, device_probe=lambda: True, language=language)
    return SpeechService(model_dir, language=language)


async def _measure(
    service: SpeechService, audio: bytes, content_type: str, runs: int
) -> list[dict[str, Any]]:
    measurements: list[dict[str, Any]] = []
    for index in range(1, runs + 1):
        started = time.perf_counter()
        result = await service.transcribe(audio, content_type=content_type)
        elapsed = time.perf_counter() - started
        measurements.append(
            {
                "run": index,
                "elapsed_seconds": round(elapsed, 3),
                "text": result.text,
                "language": result.language,
                "duration_seconds": result.duration_seconds,
                "model": result.model,
                "device": result.device,
                "degraded": result.degraded,
                "degraded_reason": result.degraded_reason,
            }
        )
    return measurements


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RailMind 本地语音转写实测")
    parser.add_argument("--audio", type=Path, required=True, help="待转写音频文件")
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=DEFAULT_SPEECH_MODEL_DIR,
        help="本地 faster-whisper 模型目录",
    )
    parser.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="目标设备；auto 优先 GPU 并在失败时降级 CPU",
    )
    parser.add_argument("--language", default="zh", help="转写语言提示")
    parser.add_argument("--runs", type=int, default=2, help="转写次数（首次含模型加载）")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs 必须大于 0")

    audio_path: Path = args.audio
    audio = audio_path.read_bytes()
    content_type = "audio/wav" if audio_path.suffix.lower() == ".wav" else "audio/webm"
    sampler = _GpuSampler()
    sampler.start()
    try:
        service = _service_for_device(args.model_dir, args.device, args.language)
        measurements = asyncio.run(_measure(service, audio, content_type, args.runs))
    finally:
        sampler.stop()
    after = _gpu_used_mb()
    payload: dict[str, Any] = {
        "audio": audio_path.name,
        "audio_bytes": len(audio),
        "content_type": content_type,
        "model_dir_files": sorted(
            [path.name for path in args.model_dir.iterdir() if path.is_file()]
            if args.model_dir.is_dir()
            else []
        ),
        "requested_device": args.device,
        "measurements": measurements,
        "gpu_memory_used_mb": {
            "baseline": sampler.baseline,
            "peak": sampler.peak,
            "after": after,
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
