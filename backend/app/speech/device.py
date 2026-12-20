from __future__ import annotations

from app.speech.models import DeviceSelection


def cuda_available() -> bool:
    """检测本机是否存在可用的 CUDA 设备；不加载模型、不发起网络请求。"""
    try:
        import ctranslate2  # type: ignore[import-untyped]

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def initial_device_selection(*, prefer_gpu: bool, probe: object) -> DeviceSelection:
    if not prefer_gpu:
        return DeviceSelection(device="cpu", degraded=False, degraded_reason=None)
    available = bool(probe()) if callable(probe) else False
    if not available:
        return DeviceSelection(
            device="cpu",
            degraded=True,
            degraded_reason="未检测到可用的 CUDA GPU，当前已降级到 CPU 转写",
        )
    return DeviceSelection(device="cuda", degraded=False, degraded_reason=None)
